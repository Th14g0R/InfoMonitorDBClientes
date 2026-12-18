"""Painel de Agentes do call center (NPX/Beatrix).

Consulta pública somente leitura em /agentes; quem tem a permissão ``perm_agentes``
(ou é Master) organiza o layout e executa ações: tirar pausa, colocar em pausa,
transferir de fila, mudar prioridade, remover de fila e deslogar.

A API da NPX responde uma consulta por vez (~0,4 s cada), então a coleta roda
continuamente numa thread e as páginas leem sempre o último retrato em memória.
As ações administrativas operam via sessão web Devise (ClientePainelNpx), mantida
estritamente em memória com re-autenticação automática e proteção contra vazamento
de credenciais.
"""
import json
import logging
import math
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta
from html.parser import HTMLParser
from http import cookiejar
from urllib import error as urlerror
from urllib import parse as urlparse
from urllib import request as urlrequest
from zoneinfo import ZoneInfo

from flask import jsonify, render_template, request, session

from pbx_monitor import (
    ColetorPbx, FILA_PBX_SEM_FILA, NOME_PBX_SEM_FILA,
    atualizar_inicio_ociosidade, elegivel_alerta_ociosidade_npx,
)
from seguranca import registrar_acao_admin

LOGGER = logging.getLogger(__name__)
FUSO = ZoneInfo('America/Fortaleza')
PERMISSAO = 'perm_agentes'
RE_CODIGO = re.compile(r'^\d{1,12}$')
RE_FILA = re.compile(r'^[A-Za-z0-9_\-]{1,64}$')
NOMES_PADRAO = {
    'InfoBrasil_Suporte': 'Suporte',
    'InfoBrasil_Comercial': 'Comercial',
    'Infobrasil_finan': 'Financeiro',
    'InfoBrasil_SPED_Fiscal': 'SPED Fiscal',
    'InfoBrasil_Ponto': 'Ponto',
    'InfoBrasil_Transbordo': 'Transbordo',
}
COLUNAS_ORDEM = {'name', 'status', 'tempo', 'penalty', 'situacao'}
INTERVALO_COLETA = 1.5      # pausa entre coletas (s)
VALIDADE_ALERTA_NPX = 45.0  # o ciclo consulta o status de vários agentes
INTERVALO_FILA_NPX = 10.0
VALIDADE_FILA_NPX = 30.0
VALIDADE_HOJE = 15          # relatórios do dia (s)
VALIDADE_HISTORICO = 60     # sessões abertas de dias anteriores (s)
VALIDADE_HISTORICO_LIMITES = 60.0  # cache de limites de pausa históricos (s)


def _normalizar_max_minutes(valor):
    """Normaliza max_minutes para número finito >= 0 (int se inteiro, float se fracionário) ou None."""
    if valor is None or isinstance(valor, bool):
        return None
    try:
        n = float(valor)
        if not math.isfinite(n) or n < 0:
            return None
        return int(n) if n.is_integer() else n
    except (ValueError, TypeError, OverflowError):
        return None


def _lista_env(nome):
    """Lê ``FILA=valor;FILA2=valor`` (aceita também vírgula) de uma variável do .env."""
    itens = {}
    for parte in re.split(r'[;,]', os.getenv(nome, '')):
        if '=' in parte:
            chave, valor = parte.split('=', 1)
            if chave.strip() and valor.strip():
                itens[chave.strip()] = valor.strip()
    return itens


def nomes_filas():
    return {**NOMES_PADRAO, **_lista_env('NPX_FILAS_NOMES')}


def _validar_fila(fila, coletor=None):
    f = str(fila or '').strip()
    if not f or not RE_FILA.match(f) or f == FILA_PBX_SEM_FILA:
        raise ValueError('Fila inválida.')
    validas = set(nomes_filas().keys())
    validas.discard(FILA_PBX_SEM_FILA)
    if coletor and coletor.retrato:
        validas.update(a.get('queue') for a in coletor.retrato if a.get('queue') and a.get('queue') != FILA_PBX_SEM_FILA)
    if f not in validas:
        raise ValueError(f'Fila "{f}" não reconhecida.')
    return f


def _iso_para_datetime(valor):
    try:
        return datetime.fromisoformat(str(valor))
    except (TypeError, ValueError):
        return None


class ClienteNpx:
    """Cliente para a API Beatrix (pabx, relatórios e deslogar)."""
    def __init__(self, base=None, token=None, timeout=15):
        self.base = (base or os.getenv('NPX_API_URL') or 'https://app.npxtech.com.br/api').rstrip('/')
        self.token = token if token is not None else os.getenv('NPX_API_TOKEN', '').strip()
        self.timeout = timeout

    @property
    def configurado(self):
        return bool(self.token)

    def _req(self, metodo, caminho, corpo=None):
        dados = None if corpo is None else json.dumps(corpo).encode()
        req = urlrequest.Request(self.base + caminho, data=dados, method=metodo, headers={
            'Access-token': self.token, 'Content-Type': 'application/json', 'Accept': 'application/json'})
        try:
            partes = urlparse.urlsplit(self.base)
            origem = f'{partes.scheme}://{partes.netloc}'
            opener = urlrequest.build_opener(SameOriginRedirectHandler(origem))
            with opener.open(req, timeout=self.timeout) as resp:
                return resp.status, resp.read().decode('utf-8', 'replace')
        except urlerror.HTTPError as erro:
            return erro.code, erro.read().decode('utf-8', 'replace')

    def get(self, caminho):
        status, texto = self._req('GET', caminho)
        if status >= 400:
            raise RuntimeError(f'NPX respondeu HTTP {status}')
        return json.loads(texto)

    def post(self, caminho, corpo=None):
        """A NPX responde HTTP 200 mesmo com erro: sucesso = status 1 e sem campo ``error``."""
        try:
            status, texto = self._req('POST', caminho, corpo or {})
        except Exception as erro:
            LOGGER.warning('Falha de rede no POST da API NPX (%s): %s', caminho, type(erro).__name__)
            return {'ok': False, 'http': 502, 'mensagem': 'Falha na comunicação com a API NPX.'}

        try:
            obj = json.loads(texto)
        except (ValueError, TypeError):
            obj = None

        ok = 200 <= status < 300
        if ok and isinstance(obj, dict):
            if obj.get('error'):
                ok = False
            elif 'status' in obj and str(obj['status']) != '1':
                ok = False

        raw_msg = (obj.get('message') or obj.get('error')) if isinstance(obj, dict) else None
        if isinstance(raw_msg, str):
            s = re.sub(r'<[^>]+>', ' ', raw_msg)
            s = re.sub(r'\s+', ' ', s).strip()
            if self.token and len(self.token) >= 8:
                s = s.replace(self.token, '***')
            s = re.sub(r'(?i)(?:bearer\s+|token[:=]\s*)[A-Za-z0-9_\-\.]{8,}', 'token: ***', s)
            mensagem = s[:200]
        else:
            mensagem = 'Ação realizada com sucesso.' if ok else 'Falha na operação na API NPX.'

        http_retorno = status if ok else (502 if status in (401, 403) else (status if status >= 400 else 502))
        return {'ok': ok, 'http': http_retorno, 'mensagem': mensagem}

    def obter_wait_calls(self, queue):
        """Consulta chamadas em espera na API (/rates/wait_calls.json)."""
        if not self.configurado:
            return None
        try:
            res = self.get(f'/rates/wait_calls.json?queue={urlparse.quote(str(queue))}&queue_type=LOG')
            if isinstance(res, dict):
                return res.get('wait_calls')
            if isinstance(res, list):
                return res
        except Exception:
            return None
        return None


class CSRFParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.token = None

    def handle_starttag(self, tag, attrs):
        if self.token:
            return
        d = dict(attrs)
        if tag == 'input' and d.get('name') == 'authenticity_token':
            self.token = d.get('value')
        elif tag == 'meta' and d.get('name') == 'csrf-token':
            self.token = d.get('content')


class SameOriginRedirectHandler(urlrequest.HTTPRedirectHandler):
    """Permite redirecionamentos apenas dentro da mesma origem HTTPS configurada."""
    def __init__(self, allowed_origin):
        super().__init__()
        self.allowed_origin = allowed_origin.rstrip('/')

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urlparse.urljoin(req.full_url, newurl)
        p = urlparse.urlparse(target)
        origin = f'{p.scheme}://{p.netloc}'
        if origin != self.allowed_origin or p.username or p.password or p.scheme != 'https':
            raise urlerror.HTTPError(req.full_url, 403, 'Redirecionamento fora da origem HTTPS bloqueado.', headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, target)


class CredenciaisPainelRecusadas(RuntimeError):
    pass


class ClientePainelNpx:
    """Cliente para automação de ações operacionais no painel web da NPX (Rails/Devise).

    Mantém sessão e cookies exclusivamente em memória (CookieJar).
    Nunca persiste credenciais nem repassa segredos em logs ou respostas.
    """
    ACOES = {
        'update_penalty': '/rates/update_penalty',
        'move_agent': '/rates/move_agent',
        'invert_pause_status': '/rates/invert_pause_status',
        'remove_agent': '/rates/remove_agent',
    }
    USER_AGENT = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
    COOLDOWN_LOGIN = 60.0

    def __init__(self, base=None, email=None, senha=None, timeout=15):
        self.base = (base or os.getenv('NPX_PAINEL_URL') or 'https://app.npx.com.br').rstrip('/')
        self.email = email if email is not None else os.getenv('NPX_PAINEL_EMAIL', '').strip()
        self.senha = senha if senha is not None else os.getenv('NPX_PAINEL_SENHA', '').strip()
        self.timeout = timeout
        self._clock = time.monotonic
        self._login_falha_em = -999.0
        self._trava = threading.RLock()
        self._jar = cookiejar.CookieJar()
        self._opener = None
        self._autenticado = False
        self._token_csrf = None
        self.cliente_api = None

    def _validar_base_url(self):
        if not self.base:
            return False
        p = urlparse.urlparse(self.base)
        if p.scheme != 'https' or not p.netloc:
            return False
        if p.username or p.password or p.query or p.fragment:
            return False
        return True

    @property
    def configurado(self):
        return bool(self._validar_base_url() and self.email and self.senha)

    def _em_cooldown(self):
        return (self._clock() - self._login_falha_em) < self.COOLDOWN_LOGIN

    def _obter_origem(self):
        p = urlparse.urlparse(self.base)
        return f'{p.scheme}://{p.netloc}'

    def _criar_opener(self):
        origem = self._obter_origem()
        redirect_handler = SameOriginRedirectHandler(origem)
        cookie_processor = urlrequest.HTTPCookieProcessor(self._jar)
        return urlrequest.build_opener(cookie_processor, redirect_handler)

    def _sanitizar_mensagem(self, texto):
        if not isinstance(texto, str):
            return None
        s = re.sub(r'<[^>]+>', ' ', texto)
        s = re.sub(r'\s+', ' ', s).strip()
        if not s:
            return ''

        segredos = set()
        if self.senha and len(self.senha) >= 3:
            segredos.add(self.senha)
        if self.email and len(self.email) >= 3:
            segredos.add(self.email)
        token_api = self.cliente_api.token if self.cliente_api else os.getenv('NPX_API_TOKEN', '').strip()
        if token_api and len(token_api) >= 8:
            segredos.add(token_api)
        if self._token_csrf and len(self._token_csrf) >= 8:
            segredos.add(self._token_csrf)
        # Valores de CookieJar: somente cookies com len >= 8 para não corromper texto legítimo
        for c in self._jar:
            if c.value and len(c.value) >= 8:
                segredos.add(c.value)

        for segredo in sorted(segredos, key=len, reverse=True):
            s = s.replace(segredo, '***')

        s = re.sub(r'(?i)(?:bearer\s+|token[:=]\s*)[A-Za-z0-9_\-\.]{8,}', 'token: ***', s)
        s = re.sub(r'(?i)(?:cookie[:=]\s*)[^;\s]{8,}', 'cookie: ***', s)
        s = re.sub(r'([?&](?:authenticity_token|password|senha|token)=)[^&]+', r'\1***', s, flags=re.IGNORECASE)
        s = re.sub(r'(?:_session|_callcenter_session|remember_user_token)=[^;\s]+', '***', s, flags=re.IGNORECASE)

        s = re.sub(r'\s+', ' ', s).strip()
        return s[:200]

    def autenticar(self, forcar=False):
        if not self.configurado:
            raise RuntimeError('Credenciais do painel NPX não configuradas ou URL inválida.')
        with self._trava:
            if self._autenticado and not forcar:
                return True
            if self._em_cooldown():
                raise RuntimeError('Login no painel NPX temporariamente bloqueado após falha recente.')

            self._autenticado = False
            self._jar.clear()
            self._opener = self._criar_opener()
            self._token_csrf = None
            login_url = self.base + '/users/sign_in'

            # 1. GET para extrair authenticity_token
            req_get = urlrequest.Request(login_url, headers={
                'User-Agent': self.USER_AGENT,
                'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
            })
            try:
                with self._opener.open(req_get, timeout=self.timeout) as resp:
                    corpo_html = resp.read().decode('utf-8', 'replace')
            except Exception as erro:
                self._login_falha_em = self._clock()
                LOGGER.warning('Falha de conexão com login do painel NPX: %s', type(erro).__name__)
                raise RuntimeError('Falha de conexão com a página de login do painel NPX.')

            parser = CSRFParser()
            parser.feed(corpo_html)
            token = parser.token
            if not token:
                self._login_falha_em = self._clock()
                LOGGER.warning('Token CSRF não localizado na página de login do painel NPX.')
                raise RuntimeError('Token de autenticidade não encontrado no login do painel NPX.')
            self._token_csrf = token

            # 2. POST de login
            dados_post = urlparse.urlencode({
                'authenticity_token': token,
                'user[email]': self.email,
                'user[password]': self.senha,
                'commit': 'Entrar',
            }).encode('utf-8')

            req_post = urlrequest.Request(login_url, data=dados_post, headers={
                'User-Agent': self.USER_AGENT,
                'Content-Type': 'application/x-www-form-urlencoded',
                'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
            })
            try:
                with self._opener.open(req_post, timeout=self.timeout) as resp:
                    final_url = resp.geturl()
                    final_body = resp.read().decode('utf-8', 'replace')
            except urlerror.HTTPError as erro:
                self._login_falha_em = self._clock()
                LOGGER.warning('HTTP %s no login do painel NPX: %s', erro.code, type(erro).__name__)
                if erro.code == 422:
                    raise CredenciaisPainelRecusadas('Login recusado pela NPX. Confira o e-mail e a senha em Integrações.') from None
                raise RuntimeError('Credenciais inválidas ou erro no login do painel NPX.')
            except Exception as erro:
                self._login_falha_em = self._clock()
                LOGGER.warning('Falha na comunicação de autenticação com o painel NPX: %s', type(erro).__name__)
                raise RuntimeError('Falha na comunicação de autenticação com o painel NPX.')

            if '/users/sign_in' in final_url or 'new_user' in final_body:
                self._login_falha_em = self._clock()
                self._jar.clear()
                self._token_csrf = None
                LOGGER.warning('Credenciais do painel NPX inválidas ou sessão não confirmada.')
                raise RuntimeError('Credenciais do painel NPX inválidas ou sessão não confirmada.')

            self._autenticado = True
            LOGGER.info('Sessão do painel NPX autenticada com sucesso.')
            return True

    def _requisicao_acao(self, endpoint, query_params):
        if not self._autenticado or not self._opener:
            self.autenticar()
        qs = urlparse.urlencode(query_params)
        url = f'{self.base}{endpoint}?{qs}'
        req = urlrequest.Request(url, headers={
            'User-Agent': self.USER_AGENT,
            'Accept': 'application/json, text/javascript, */*; q=0.01',
            'X-Requested-With': 'XMLHttpRequest',
        })
        try:
            with self._opener.open(req, timeout=self.timeout) as resp:
                status = resp.status
                texto = resp.read().decode('utf-8', 'replace')
                url_final = resp.geturl()
        except urlerror.HTTPError as erro:
            status = erro.code
            texto = erro.read().decode('utf-8', 'replace')
            url_final = erro.url
            try:
                erro.close()
            except Exception:
                pass
        return status, texto, url_final

    def executar(self, acao, parametros):
        if not self.configurado:
            return {'ok': False, 'http': 503, 'mensagem': 'Painel NPX não configurado no servidor.'}
        if acao not in self.ACOES:
            return {'ok': False, 'http': 400, 'mensagem': f'Ação "{acao}" inválida.'}

        # Validação estrita de parâmetros ANTES de qualquer requisição
        params_envio = {}
        codigo = _codigo(parametros.get('code'))
        params_envio['code'] = codigo

        if acao == 'update_penalty':
            pen = parametros.get('penalty')
            if isinstance(pen, bool) or not isinstance(pen, int) or not (1 <= pen <= 10):
                raise ValueError('O valor da prioridade deve ser um número inteiro entre 1 e 10.')
            queue = str(parametros.get('queue') or '').strip()
            if not RE_FILA.match(queue):
                raise ValueError('Fila inválida.')
            params_envio['penalty'] = str(pen)
            params_envio['queue'] = queue

        elif acao == 'move_agent':
            queue = str(parametros.get('queue') or '').strip()
            if not RE_FILA.match(queue):
                raise ValueError('Fila inválida.')
            params_envio['queue'] = queue

        elif acao == 'invert_pause_status':
            pause_raw = parametros.get('pause')
            if pause_raw in ('0', 0) and not isinstance(pause_raw, bool):
                params_envio['pause'] = '0'
            elif pause_raw in ('1', 1) and not isinstance(pause_raw, bool):
                params_envio['pause'] = '1'
            else:
                raise ValueError('Status de pausa inválido (esperado 0 ou 1).')

        elif acao == 'remove_agent':
            queue = str(parametros.get('queue') or '').strip()
            if queue and not RE_FILA.match(queue):
                raise ValueError('Fila inválida.')
            # A spec externa do NPX rates/remove_agent usa SOMENTE code na query string

        endpoint = self.ACOES[acao]

        with self._trava:
            if self._em_cooldown():
                return {'ok': False, 'http': 502,
                        'mensagem': 'Comunicação com o painel NPX temporariamente suspensa após falha recente de autenticação.'}

            try:
                status, texto, url_final = self._requisicao_acao(endpoint, params_envio)
            except CredenciaisPainelRecusadas as erro:
                return {'ok': False, 'http': 502, 'mensagem': str(erro)}
            except Exception as erro:
                LOGGER.warning('Falha de rede na ação %s do painel NPX: %s', acao, type(erro).__name__)
                return {'ok': False, 'http': 502, 'mensagem': 'Falha na comunicação com o painel NPX.'}

            def eh_sessao_expirada(st, corpo, u):
                if st in (401, 403):
                    return True
                if '/users/sign_in' in (u or ''):
                    return True
                if 'new_user' in corpo or 'users/sign_in' in corpo:
                    return True
                try:
                    json.loads(corpo)
                    return False
                except (ValueError, TypeError):
                    return True

            if eh_sessao_expirada(status, texto, url_final):
                LOGGER.info('Sessão expirada ou resposta não-JSON em %s. Re-autenticando e repetindo 1 vez...', acao)
                try:
                    self.autenticar(forcar=True)
                    status, texto, url_final = self._requisicao_acao(endpoint, params_envio)
                except CredenciaisPainelRecusadas as erro:
                    return {'ok': False, 'http': 502, 'mensagem': str(erro)}
                except Exception:
                    LOGGER.warning('Falha na re-autenticação do painel NPX.')
                    return {'ok': False, 'http': 502,
                            'mensagem': 'Sessão do painel NPX expirada e não foi possível re-autenticar.'}

            # Avaliação do resultado após retry (ou primeira execução válida)
            try:
                obj = json.loads(texto)
            except (ValueError, TypeError):
                return {'ok': False, 'http': 502, 'mensagem': 'Resposta inválida do painel NPX.'}

            ok = (200 <= status < 300)
            if isinstance(obj, dict):
                if obj.get('error'):
                    ok = False
                elif 'status' in obj and str(obj['status']) not in ('1', 'true', 'ok'):
                    ok = False
                raw_msg = obj.get('message') or obj.get('error') or obj.get('msg')
            else:
                raw_msg = None

            msg_sanitizada = self._sanitizar_mensagem(raw_msg)
            if msg_sanitizada:
                msg_final = msg_sanitizada
            else:
                msg_final = 'Ação realizada com sucesso.' if ok else 'Falha na operação no painel NPX.'

            http_retorno = status if ok else (502 if status in (401, 403) else (status if status >= 400 else 502))
            return {'ok': ok, 'http': http_retorno, 'mensagem': msg_final}

    def obter_wait_calls(self, queue):
        """Consulta chamadas em espera para uma fila (/rates/wait_calls.json)."""
        if not self.configurado:
            return None
        with self._trava:
            if self._em_cooldown():
                return None
            try:
                status, texto, url_final = self._requisicao_acao('/rates/wait_calls.json', {
                    'queue': str(queue),
                    'queue_type': 'LOG',
                })
            except Exception as erro:
                LOGGER.warning('Falha de rede ao consultar wait_calls no painel NPX para fila %s: %s', queue, type(erro).__name__)
                return None

            def eh_sessao_expirada(st, corpo, u):
                if st in (401, 403):
                    return True
                if '/users/sign_in' in (u or ''):
                    return True
                if 'new_user' in corpo or 'users/sign_in' in corpo:
                    return True
                try:
                    json.loads(corpo)
                    return False
                except (ValueError, TypeError):
                    return True

            if eh_sessao_expirada(status, texto, url_final):
                try:
                    self.autenticar(forcar=True)
                    status, texto, _ = self._requisicao_acao('/rates/wait_calls.json', {
                        'queue': str(queue),
                        'queue_type': 'LOG',
                    })
                except Exception:
                    return None

            try:
                if not 200 <= status < 300:
                    return None
                obj = json.loads(texto)
                if isinstance(obj, dict):
                    return obj.get('wait_calls')
                if isinstance(obj, list):
                    return obj
            except Exception:
                return None
            return None


def direcao_chamada_npx(status, chamada, codigo):
    direcao = str(chamada.get('direction') or status.get('call_direction') or '').strip().lower()
    if direcao in ('outbound', 'outgoing'):
        return 'outbound'
    if direcao in ('inbound', 'incoming'):
        return 'inbound'
    src, dst = (str(status.get(campo) or '').strip() for campo in ('src', 'dst'))
    ramais = {codigo, str(status.get('extension') or '').strip()} - {''}
    if src in ramais and dst not in ramais:
        return 'outbound'
    if dst in ramais and src not in ramais:
        return 'inbound'
    if re.fullmatch(r'\d{1,7}', src) and len(re.sub(r'\D', '', dst)) >= 8:
        return 'outbound'
    if re.fullmatch(r'\d{1,7}', dst) and len(re.sub(r'\D', '', src)) >= 8:
        return 'inbound'
    # A NPX pode omitir o destino, mas registrar a entrada pela fila no histórico da chamada ativa.
    linkedid = str(chamada.get('linkedid') or '').strip()
    if src and not dst and linkedid:
        filas = nomes_filas()
        if any(
            isinstance(registro, dict) and str(registro.get('linkedid') or '').strip() == linkedid
            and str(registro.get('queue') or '') in filas
            for registro in status.get('last_calls') or ()
        ):
            return 'inbound'
    return None


def enriquecer_chamadas_internas(todos_agentes):
    """Identifica chamadas entre ramais através de matching exato de alias (code, extension, pbxExtension)."""
    alias_map = {}
    for a in todos_agentes:
        nome = a.get('name')
        ramal_canonico = a.get('pbxExtension') or a.get('extension') or a.get('code')
        for campo in ('code', 'extension', 'pbxExtension'):
            v = str(a.get(campo) or '').strip()
            if v and v not in alias_map:
                alias_map[v] = (nome, ramal_canonico)

    for a in todos_agentes:
        a['isInternal'] = False
        a['otherName'] = None
        a['otherExtension'] = None

        me = {str(a.get(k) or '').strip() for k in ('code', 'extension', 'pbxExtension')} - {''}
        outro = None

        if a.get('line') == 'pbx':
            num = str(a.get('pbxNumber') or '').strip()
            if num and num != 'Ligação Ativa' and num not in me:
                outro = num
        else:
            src = str(a.get('callSrc') or '').strip()
            dst = str(a.get('callDst') or '').strip()
            dir_npx = a.get('callDirection')
            # NPX deriva direção de src/dst quando comprovada
            if not dir_npx:
                if src in me and dst and dst not in me:
                    dir_npx = 'outbound'
                    a['callDirection'] = 'outbound'
                elif dst in me and src and src not in me:
                    dir_npx = 'inbound'
                    a['callDirection'] = 'inbound'

            if dir_npx == 'outbound':
                outro = dst if dst and dst not in me else (src if src and src not in me else None)
            elif dir_npx == 'inbound':
                outro = src if src and src not in me else (dst if dst and dst not in me else None)
            elif src in me and dst and dst not in me:
                outro = dst
            elif dst in me and src and src not in me:
                outro = src
            else:
                outro = dst if dst and dst not in me else (src if src and src not in me else None)

        if outro:
            if outro in alias_map:
                nome_alvo, ramal_alvo = alias_map[outro]
                a['isInternal'] = True
                a['otherName'] = nome_alvo
                a['otherExtension'] = ramal_alvo or outro
            elif re.fullmatch(r'\d{1,5}', outro):
                a['isInternal'] = True
                a['otherName'] = None
                a['otherExtension'] = outro


class ColetorAgentes:
    def __init__(self, cliente, cliente_painel=None):
        self.cliente = cliente
        self.cliente_painel = cliente_painel
        self._trava = threading.Lock()
        self._thread = None
        self._thread_fila = None
        self._parar = threading.Event()
        self._forcar = threading.Event()
        self._acordar = threading.Event()
        self.retrato = None          # lista de agentes
        self.waiting_calls = None
        self.waiting_calls_em = 0.0
        self._ocioso_desde = {}
        self.coletado_em = None
        self.erro = None
        self._historico, self._historico_em = [], 0.0
        self._hoje, self._pausas, self._hoje_em = [], [], 0.0
        self._limites_hist = {}
        self._limites_hist_em = -999.0
        self._limites_cache = {}

    # ---- ciclo de vida ----
    def garantir_rodando(self):
        if not self.cliente.configurado:
            return
        with self._trava:
            if self._thread and self._thread.is_alive():
                return
            self._parar.clear()
            self._thread = threading.Thread(target=self._laco, name='coletor-agentes-npx', daemon=True)
            self._thread.start()
            if self._thread_fila is None or not self._thread_fila.is_alive():
                self._thread_fila = threading.Thread(target=self._laco_fila, name='coletor-fila-npx', daemon=True)
                self._thread_fila.start()

    def parar(self):
        self._parar.set()
        self._acordar.set()

    def forcar_releitura(self):
        self._forcar.set()
        self._acordar.set()

    def _laco(self):
        while not self._parar.is_set():
            try:
                self.coletar()
            except Exception as erro:
                self.erro = 'Coleta de agentes indisponível no momento.'
                self._ocioso_desde = {}
                LOGGER.warning('Falha na coleta de agentes da NPX: %s', type(erro).__name__)
            self._acordar.wait(INTERVALO_COLETA)
            self._acordar.clear()

    def _laco_fila(self):
        while not self._parar.is_set():
            filas = set(nomes_filas())
            filas.update(a['queue'] for a in self.retrato or () if a.get('queue'))
            try:
                total = self._coletar_waiting_calls(filas)
            except Exception as erro:
                LOGGER.warning('Falha na coleta da fila NPX: %s', type(erro).__name__)
                total = None
            with self._trava:
                self.waiting_calls = total
                self.waiting_calls_em = time.monotonic()
            self._parar.wait(INTERVALO_FILA_NPX)

    def chamadas_em_espera(self):
        with self._trava:
            if time.monotonic() - self.waiting_calls_em <= VALIDADE_FILA_NPX:
                return self.waiting_calls
        return None

    # ---- coleta ----
    def _relatorio(self, caminho):
        return list((self.cliente.get(caminho) or {}).get('report_data') or [])

    def _sessoes_abertas(self, agora):
        if self._forcar.is_set():
            self._forcar.clear()
            self._hoje_em = 0.0
        if time.monotonic() - self._historico_em >= VALIDADE_HISTORICO:
            # agente pode estar logado há dias: varre 30 dias numa única página
            de = (agora - timedelta(days=30)).strftime('%Y-%m-%d')
            ate = agora.strftime('%Y-%m-%d')
            self._historico = self._relatorio(
                f'/call_center_reports/report_register_points_details?date_started_at={de}&date_ended_at={ate}&per_page=1000')
            self._historico_em = time.monotonic()
        if time.monotonic() - self._hoje_em >= VALIDADE_HOJE:
            self._hoje = self._relatorio('/call_center_reports/report_register_points_details?per_page=1000')
            self._pausas = self._relatorio('/call_center_reports/report_pause_details?per_page=1000')
            self._hoje_em = time.monotonic()
        sessoes = {}
        for linha in self._historico + self._hoje:          # a de hoje prevalece para a mesma sessão
            sessoes[(str(linha.get('code')), linha.get('queue'), linha.get('logon_date'))] = linha
        ultima = {}
        for linha in sessoes.values():                      # vale a sessão mais recente de cada agente+fila
            chave = (str(linha.get('code')), linha.get('queue'))
            if chave not in ultima or str(linha.get('logon_date')) > str(ultima[chave].get('logon_date')):
                ultima[chave] = linha
        return sorted((l for l in ultima.values() if not l.get('logoff_date')), key=lambda l: str(l.get('logon_date')))

    def _atualizar_limites_pausa(self, agora):
        if time.monotonic() - self._limites_hist_em >= VALIDADE_HISTORICO_LIMITES:
            try:
                de = (agora - timedelta(days=30)).strftime('%Y-%m-%d')
                ate = agora.strftime('%Y-%m-%d')
                pausas_hist = self._relatorio(
                    f'/call_center_reports/report_pause_details?date_started_at={de}&date_ended_at={ate}&per_page=1000')
                hist = {}
                for p in sorted(pausas_hist, key=lambda x: str(x.get('pause_start') or '')):
                    t = p.get('pause')
                    if t and 'max_minutes' in p:
                        hist[str(t)] = _normalizar_max_minutes(p.get('max_minutes'))
                self._limites_hist = hist
            except Exception as erro:
                LOGGER.warning('Falha ao atualizar limites de pausa históricos: %s', type(erro).__name__)
            finally:
                self._limites_hist_em = time.monotonic()

        hoje = {}
        for p in sorted(self._pausas, key=lambda x: str(x.get('pause_start') or '')):
            t = p.get('pause')
            if t and 'max_minutes' in p:
                hoje[str(t)] = _normalizar_max_minutes(p.get('max_minutes'))

        limites = dict(self._limites_hist)
        limites.update(hoje)
        self._limites_cache = limites

    def _coletar_waiting_calls(self, filas):
        filas_limpas = [f for f in (filas or ()) if f and f != FILA_PBX_SEM_FILA]
        if not filas_limpas:
            return 0

        clientes_para_tentar = []
        if self.cliente_painel and getattr(self.cliente_painel, 'configurado', False):
            clientes_para_tentar.append(self.cliente_painel)
        if self.cliente and getattr(self.cliente, 'configurado', False):
            clientes_para_tentar.append(self.cliente)

        if not clientes_para_tentar:
            return None

        resultados = None
        for cli in clientes_para_tentar:
            def consultar_fila(f):
                try:
                    if hasattr(cli, 'obter_wait_calls') and callable(getattr(cli, 'obter_wait_calls')):
                        val = cli.obter_wait_calls(f)
                        if isinstance(val, (list, tuple)):
                            return f, list(val)
                        if isinstance(val, dict):
                            return f, val.get('wait_calls')
                    if hasattr(cli, 'get') and callable(getattr(cli, 'get')):
                        res = cli.get(f'/rates/wait_calls.json?queue={urlparse.quote(str(f))}&queue_type=LOG')
                        if isinstance(res, dict):
                            return f, res.get('wait_calls')
                        if isinstance(res, (list, tuple)):
                            return f, list(res)
                except Exception as err:
                    LOGGER.warning('Falha ao consultar wait_calls da fila %s: %s', f, type(err).__name__)
                return f, None

            with ThreadPoolExecutor(max_workers=min(8, max(1, len(filas_limpas)))) as pool:
                res_tentativa = list(pool.map(consultar_fila, filas_limpas))

            if all(isinstance(res, list) for _, res in res_tentativa):
                resultados = res_tentativa
                break

        if resultados is None:
            return None

        chamadas_unicas = set()
        total_sem_id = 0
        for _, lista in resultados:
            if not lista or not isinstance(lista, list):
                continue
            for c in lista:
                if not isinstance(c, dict):
                    continue
                lid = str(c.get('linkedid') or '').strip()
                if lid.upper() == 'CALLBACK':
                    continue
                if lid:
                    chamadas_unicas.add(lid)
                else:
                    total_sem_id += 1

        return len(chamadas_unicas) + total_sem_id

    def coletar(self):
        agora = datetime.now(FUSO)
        sessoes_ativas = self._sessoes_abertas(agora)
        sessoes_logon = {(str(l.get('code')), l.get('queue')) for l in sessoes_ativas if RE_CODIGO.match(str(l.get('code')))}
        codigos_logon = {str(l.get('code')) for l in sessoes_ativas if RE_CODIGO.match(str(l.get('code')))}

        agentes = {}
        for linha in sessoes_ativas:
            codigo = str(linha.get('code'))
            if not RE_CODIGO.match(codigo):
                continue
            item = agentes.setdefault(codigo, {'name': linha.get('agent_name'), 'filas': []})
            if linha.get('queue') and linha['queue'] not in item['filas']:
                item['filas'].append(linha['queue'])
        pausas_abertas = {}
        for pausa in self._pausas:
            if pausa.get('pause_finish'):
                continue
            codigo = str(pausa.get('code'))
            pausas_abertas[codigo] = pausa
            item = agentes.setdefault(codigo, {'name': pausa.get('agent_name'), 'filas': []})
            if pausa.get('queue') and pausa['queue'] not in item['filas']:
                item['filas'].append(pausa['queue'])

        self._atualizar_limites_pausa(agora)

        def status_de(codigo):
            try:
                return codigo, self.cliente.get(f'/pabx/{codigo}/agent_status')
            except Exception:
                return codigo, None

        with ThreadPoolExecutor(max_workers=8) as pool:
            estados = dict(pool.map(status_de, list(agentes)))

        lista = []
        for codigo, info in agentes.items():
            st = estados.get(codigo) or None
            aberta = pausas_abertas.get(codigo)
            em_pausa = str(st.get('paused')) == '1' if st else bool(aberta)
            inicio = tipo = minutos = max_minutos = None
            if em_pausa:
                if aberta:
                    inicio, tipo = aberta.get('pause_start'), aberta.get('pause')
                    dt = _iso_para_datetime(inicio)
                    minutos = round((agora - dt).total_seconds() / 60, 1) if dt else None
                    if 'max_minutes' in aberta:
                        max_minutos = _normalizar_max_minutes(aberta.get('max_minutes'))
                    else:
                        if tipo:
                            max_minutos = self._limites_cache.get(str(tipo))
                elif st:
                    tipo = st.get('pause_type') or st.get('pause')
                    minutos = round(float(st.get('duration') or 0) / 60, 1)
                    if tipo:
                        max_minutos = self._limites_cache.get(str(tipo))

            chamada = (st or {}).get('current_call') or {}
            direcao = direcao_chamada_npx(st or {}, chamada, codigo)
            for fila in info['filas'] or ['']:
                logado = (codigo, fila) in sessoes_logon or (codigo in codigos_logon and not fila)
                lista.append({
                    'code': codigo,
                    'name': (st or {}).get('name') or info['name'],
                    'queue': fila,
                    'extension': (st or {}).get('extension') or codigo,
                    'status': int(st['status']) if st and str(st.get('status', '')).lstrip('-').isdigit() else None,
                    'seconds': int(st.get('duration') or 0) if st else None,
                    'penalty': st.get('penalty') if st else None,
                    'paused': em_pausa,
                    'pauseType': tipo,
                    'pauseStart': inicio,
                    'pauseMinutes': minutos,
                    'pauseMaxMinutes': max_minutos,
                    'callSrc': (st or {}).get('src') or None,
                    'callDst': (st or {}).get('dst') or None,
                    'callClient': chamada.get('client_name') or None,
                    'callDirection': direcao,
                    'erro': None if st else 'status indisponível',
                    'npxLoggedIn': bool(logado),
                })
        fim_coleta = datetime.now(FUSO)
        elegiveis = {(a['code'], a['queue']) for a in lista if elegivel_alerta_ociosidade_npx(a)}
        self._ocioso_desde = atualizar_inicio_ociosidade(
            self._ocioso_desde, elegiveis, fim_coleta, self.coletado_em,
            inicio_coleta=agora, validade=VALIDADE_ALERTA_NPX,
        )
        for a in lista:
            inicio = self._ocioso_desde.get((a['code'], a['queue']))
            if inicio is not None:
                a['_npxIdleSince'] = inicio
        self.retrato, self.coletado_em, self.erro = lista, fim_coleta, None
        return lista

    def dados(self, espera=12):
        """Último retrato; na primeira chamada espera a coleta inicial terminar."""
        self.garantir_rodando()
        limite = time.monotonic() + espera
        while self.retrato is None and self.erro is None and time.monotonic() < limite and self.cliente.configurado:
            time.sleep(0.2)
        return self.retrato, self.coletado_em, self.erro


# ---- layout definido pelo administrador ----
LAYOUT_PADRAO = {'cols': 2, 'c1': ['InfoBrasil_Suporte'], 'c2': [], 'ord': {'col': 'status', 'dir': 1}}


def validar_layout(dados):
    if not isinstance(dados, dict):
        raise ValueError('Layout inválido.')
    try:
        cols = int(dados.get('cols', 1))
    except (ValueError, TypeError, OverflowError):
        raise ValueError('Número de colunas inválido.')
    if cols not in (1, 2):
        raise ValueError('Número de colunas inválido.')
    colunas = {}
    for chave in ('c1', 'c2'):
        valor = dados.get(chave) or []
        if not isinstance(valor, list) or len(valor) > 50 or not all(isinstance(v, str) and RE_FILA.match(v) for v in valor):
            raise ValueError('Lista de filas inválida.')
        colunas[chave] = list(dict.fromkeys(valor))
    colunas['c2'] = [v for v in colunas['c2'] if v not in colunas['c1']]
    ord_ = dados.get('ord')
    if ord_ is None:
        ord_ = {}
    elif not isinstance(ord_, dict):
        raise ValueError('Ordenação inválida.')
    col = ord_.get('col', 'status')
    try:
        direcao = int(ord_.get('dir', 1))
    except (ValueError, TypeError, OverflowError):
        raise ValueError('Ordenação inválida.')
    if col not in COLUNAS_ORDEM or direcao not in (1, -1):
        raise ValueError('Ordenação inválida.')
    # Campo antigo 'limite' é aceito e ignorado silenciosamente
    return {'cols': cols, **colunas, 'ord': {'col': col, 'dir': direcao}}


class LayoutAgentes:
    def __init__(self, conectar):
        self.conectar = conectar
        with closing(conectar()) as conn, conn:
            conn.execute('''CREATE TABLE IF NOT EXISTS agentes_layout (
                id INTEGER PRIMARY KEY CHECK(id=1), dados TEXT NOT NULL,
                atualizado_em TEXT, atualizado_por TEXT)''')

    def obter(self):
        with closing(self.conectar()) as conn:
            linha = conn.execute('SELECT dados FROM agentes_layout WHERE id=1').fetchone()
        if not linha:
            return dict(LAYOUT_PADRAO)
        try:
            return validar_layout(json.loads(linha['dados']))
        except (ValueError, TypeError):
            return dict(LAYOUT_PADRAO)

    def salvar(self, dados, usuario):
        layout = validar_layout(dados)
        with closing(self.conectar()) as conn, conn:
            conn.execute('''INSERT INTO agentes_layout(id, dados, atualizado_em, atualizado_por) VALUES(1, ?, ?, ?)
                            ON CONFLICT(id) DO UPDATE SET dados=excluded.dados, atualizado_em=excluded.atualizado_em,
                            atualizado_por=excluded.atualizado_por''',
                         (json.dumps(layout), datetime.now(FUSO).isoformat(), usuario))
        return layout


# ---- ações ----
def _codigo(valor):
    codigo = str(valor or '').strip()
    if not RE_CODIGO.match(codigo):
        raise ValueError('Código de agente inválido.')
    return codigo


def transferir(cliente_painel, dados, coletor=None):
    codigo = _codigo(dados.get('code'))
    para = _validar_fila(dados.get('para'), coletor)
    if not cliente_painel or not cliente_painel.configurado:
        return {'ok': False, 'http': 503, 'mensagem': 'Painel NPX não configurado no servidor.'}
    return cliente_painel.executar('move_agent', {'code': codigo, 'queue': para})


def alterar_prioridade(cliente_painel, dados, coletor=None):
    codigo = _codigo(dados.get('code'))
    fila = _validar_fila(dados.get('fila'), coletor)
    raw_pen = dados.get('penalty')
    if isinstance(raw_pen, bool) or not isinstance(raw_pen, int) or not (1 <= raw_pen <= 10):
        raise ValueError('O valor da prioridade deve ser um número inteiro entre 1 e 10.')
    if not cliente_painel or not cliente_painel.configurado:
        return {'ok': False, 'http': 503, 'mensagem': 'Painel NPX não configurado no servidor.'}
    return cliente_painel.executar('update_penalty', {'code': codigo, 'queue': fila, 'penalty': raw_pen})


AVISO_NPX = 'A integração com a NPX não está configurada. O Master pode configurá-la em Meu perfil → Integrações de telefonia.'


def configurar_agentes(bp, conectar, tem_permissao, cliente=None, cliente_painel=None, coletor_pbx=None):
    cliente = cliente or ClienteNpx()
    cliente_painel = cliente_painel or ClientePainelNpx()
    coletor = ColetorAgentes(cliente, cliente_painel=cliente_painel)
    coletor_pbx = coletor_pbx or ColetorPbx()
    layout = LayoutAgentes(conectar)
    bp.coletor_agentes = coletor
    bp.coletor_pbx = coletor_pbx
    bp.cliente_npx = cliente
    bp.cliente_painel_npx = cliente_painel
    cliente_painel.cliente_api = cliente

    def aplicar_integracao(tipo, novo):
        nonlocal cliente, cliente_painel, coletor_pbx, coletor
        if tipo == 'painel':
            novo.cliente_api = cliente
            cliente_painel = coletor.cliente_painel = bp.cliente_painel_npx = novo
        elif tipo == 'npx':
            # Não reutilize retratos ou relatórios de outra central.
            anterior = coletor
            cliente = bp.cliente_npx = novo
            cliente_painel.cliente_api = novo
            coletor = bp.coletor_agentes = ColetorAgentes(novo, cliente_painel=cliente_painel)
            anterior.parar()
        elif tipo == 'pbx':
            anterior = coletor_pbx
            coletor_pbx = bp.coletor_pbx = ColetorPbx(cliente=novo)
            anterior.parar()
        else:
            raise ValueError('Integração desconhecida')

    bp.aplicar_integracao = aplicar_integracao

    def pode():
        return bool(tem_permissao(PERMISSAO))

    def negar():
        return jsonify(ok=False, mensagem='Sem permissão para gerenciar agentes.'), 403

    def usuario():
        return session.get('user_nome') or str(session.get('user_id') or '?')

    def responder_acao(acao, codigo, resultado):
        ok = bool(resultado.get('ok'))
        registrar_acao_admin(f'agentes_{acao}', {'agente': codigo, 'ok': ok})
        coletor.forcar_releitura()
        status_http = resultado.get('http', 200)
        if not ok:
            if status_http in (401, 403):
                status_http = 502
            elif status_http == 503:
                status_http = 503
            elif status_http < 400:
                status_http = 502
        else:
            status_http = 200
        return jsonify(ok=ok, mensagem=resultado.get('mensagem')), status_http

    def recusar_se_line_pbx(codigo, fila=None):
        if not codigo:
            return None
        cod_str = str(codigo)
        if cod_str.startswith('pbx-'):
            return jsonify(ok=False, mensagem='Ação indisponível para agentes operando exclusivamente via PBX.'), 400
        if coletor:
            if coletor.erro or coletor.retrato is None:
                return jsonify(ok=False, mensagem='Dados da NPX indisponíveis no momento.'), 503
            agentes_com_cod = [a for a in coletor.retrato if str(a.get('code')) == cod_str]
            if not agentes_com_cod:
                return jsonify(ok=False, mensagem='Ação indisponível para agentes operando via PBX ou offline na NPX.'), 400
            if fila is not None:
                fila_str = str(fila)
                agentes_fila = [a for a in agentes_com_cod if str(a.get('queue')) == fila_str]
                if not any(a.get('npxLoggedIn') is True for a in agentes_fila):
                    return jsonify(ok=False, mensagem='Ação indisponível para agentes operando via PBX ou offline na NPX.'), 400
            else:
                if not any(a.get('npxLoggedIn') is True for a in agentes_com_cod):
                    return jsonify(ok=False, mensagem='Ação indisponível para agentes operando via PBX ou offline na NPX.'), 400
        return None

    def _responder_dados(todos_agentes, em, erro_npx, status_pbx, waiting_calls=None):
        agora = datetime.now(FUSO)
        dados_frescos = (em is not None and not erro_npx and status_pbx.get('available')
                         and 0 <= (agora - em).total_seconds() <= VALIDADE_ALERTA_NPX)
        enriquecer_chamadas_internas(todos_agentes)
        for a in todos_agentes:
            a.pop('_npxIdleSince', None)
            a['pbxIdleAlert'] = bool(dados_frescos and a.get('pbxIdleAlert'))
        nomes = nomes_filas()
        chaves = list(dict.fromkeys(list(nomes) + [a['queue'] for a in todos_agentes if a.get('queue')]))
        pode_gerenciar = pode()
        if pode_gerenciar:
            agentes_retorno = todos_agentes
        else:
            campos_privados = {'callSrc', 'callDst', 'callClient', 'pbxNumber', 'otherExtension'}
            agentes_retorno = [{k: v for k, v in a.items() if k not in campos_privados} for a in todos_agentes]

        # A7: Nome da fila PBX_Sem_Fila só na serialização se presente nos agentes
        def _formatar_nome_fila(k):
            if k == FILA_PBX_SEM_FILA:
                return NOME_PBX_SEM_FILA
            return nomes.get(k, k.replace('_', ' '))

        resposta = jsonify(
            atualizado=em.isoformat() if em else datetime.now(FUSO).isoformat(),
            erroNpx=erro_npx,
            npxConfigurado=bool(cliente and cliente.configurado),
            layout=layout.obter(),
            podeGerenciar=pode_gerenciar,
            painelConfigurado=bool(cliente_painel and cliente_painel.configurado),
            pbxConnection=status_pbx,
            filas=[{'key': k, 'nome': _formatar_nome_fila(k)} for k in chaves],
            waitingCalls=waiting_calls,
            agentes=agentes_retorno)
        resposta.headers['Cache-Control'] = 'no-store'
        return resposta

    @bp.route('/agentes', endpoint='agentes')
    def pagina_agentes():
        pbx = coletor_pbx.cliente
        faltam = [nome for campo, nome in (('base_url', 'URL HTTPS'), ('token', 'token'), ('key', 'chave da API'))
                  if not getattr(pbx, campo, None)]
        return render_template('agentes.html', faltam_pbx=faltam, pode_gerenciar=pode(),
                               configurado=cliente.configurado, aviso_npx=AVISO_NPX,
                               layout_inicial=layout.obter())

    @bp.route('/agentes/dados', endpoint='agentes_dados')
    def dados_agentes():
        npx_configurado = bool(cliente and cliente.configurado)
        pbx_configurado = bool(coletor_pbx and coletor_pbx.cliente.configurado)

        # Sem ambas configuradas: mantém o 503 original
        if not npx_configurado and not pbx_configurado:
            return jsonify(erro=AVISO_NPX), 503

        # Inicia PBX antes e de forma independente de coletor.dados()
        status_pbx = {'configured': False, 'available': False, 'error': None}
        if pbx_configurado:
            coletor_pbx.garantir_rodando()
            status_pbx = coletor_pbx.obter_status_conexao()

        pbx_disponivel = bool(status_pbx.get('available'))

        # Se NPX não configurado mas PBX configurado: responde 200 com dados PBX
        if not npx_configurado:
            em = datetime.now(FUSO)
            erro_npx = AVISO_NPX
            todos_agentes = coletor_pbx.obter_agentes_pbx_only(set()) if pbx_disponivel else []
            return _responder_dados(todos_agentes, em, erro_npx, status_pbx, waiting_calls=None)

        # NPX configurado: obtém dados da NPX
        # Se PBX tem cache disponível, não bloqueia 12s se NPX ainda não tiver retrato
        espera_npx = 0 if pbx_disponivel else 12
        lista, em, erro = coletor.dados(espera=espera_npx)

        # Se NPX indisponível (lista is None):
        if lista is None:
            # NPX indisponível sem PBX disponível: mantém 502 original
            if not pbx_disponivel:
                return jsonify(erro=erro or 'Sem resposta da NPX.'), 502
            # PBX disponível: responde 200 com PBX-only registrados e erroNpx
            em = datetime.now(FUSO)
            erro_npx = erro or 'Sem resposta da NPX.'
            todos_agentes = coletor_pbx.obter_agentes_pbx_only(set())
            return _responder_dados(todos_agentes, em, erro_npx, status_pbx, waiting_calls=None)

        # NPX disponível e com dados:
        if erro:
            agentes_enriquecidos = [{**a, 'npxLoggedIn': False} for a in lista]
        else:
            agentes_enriquecidos = [dict(a) for a in lista]
        if pbx_disponivel:
            ramais_ambiguos = coletor_pbx.enriquecer_agentes(agentes_enriquecidos)
            ramais_casados = {a['pbxExtension'] for a in agentes_enriquecidos if a.get('pbxExtension')}
            codigos_existentes = {a['code'] for a in agentes_enriquecidos}
            pbx_only = coletor_pbx.obter_agentes_pbx_only(codigos_existentes, ramais_casados, ramais_ambiguos=ramais_ambiguos)
            todos_agentes = agentes_enriquecidos + pbx_only
        else:
            for a in agentes_enriquecidos:
                em_pausa = bool(a.get('paused'))
                st = a.get('status')
                a['line'] = 'npx' if (em_pausa or (st is not None and st != 0)) else 'off'
                a['pbxExtension'] = None
                a['pbxStatus'] = None
                a['pbxNumber'] = None
                a['pbxDirection'] = None
                a['pbxSeconds'] = None
            todos_agentes = agentes_enriquecidos

        if erro:
            for a in todos_agentes:
                a['npxLoggedIn'] = False

        waiting_calls = None if erro else coletor.chamadas_em_espera()
        return _responder_dados(todos_agentes, em, erro, status_pbx, waiting_calls=waiting_calls)

    @bp.route('/admin/agentes/layout', methods=['POST'], endpoint='agentes_layout')
    def salvar_layout():
        if not pode():
            return negar()
        try:
            novo = layout.salvar(request.get_json(silent=True), usuario())
        except (ValueError, TypeError, OverflowError) as erro:
            return jsonify(ok=False, mensagem=str(erro)), 400
        registrar_acao_admin('agentes_layout', {'cols': novo.get('cols')})
        return jsonify(ok=True, layout=novo)

    @bp.route('/admin/agentes/<codigo>/tirar-pausa', methods=['POST'], endpoint='agentes_tirar_pausa')
    def tirar_pausa(codigo):
        try:
            codigo = _codigo(codigo)
        except ValueError as erro:
            return jsonify(ok=False, mensagem=str(erro)), 400
        if not pode():
            return negar()
        recusa = recusar_se_line_pbx(codigo)
        if recusa:
            return recusa
        if cliente_painel and cliente_painel.configurado:
            res = cliente_painel.executar('invert_pause_status', {'code': codigo, 'pause': '0'})
        else:
            res = cliente.post(f'/v2/agents/{codigo}/unpause')
        return responder_acao('tirar_pausa', codigo, res)

    @bp.route('/admin/agentes/<codigo>/colocar-pausa', methods=['POST'], endpoint='agentes_colocar_pausa')
    def colocar_pausa(codigo):
        try:
            codigo = _codigo(codigo)
        except ValueError as erro:
            return jsonify(ok=False, mensagem=str(erro)), 400
        if not pode():
            return negar()
        recusa = recusar_se_line_pbx(codigo)
        if recusa:
            return recusa
        if not (cliente_painel and cliente_painel.configurado):
            return jsonify(ok=False, mensagem='Painel NPX não configurado no servidor.'), 503
        res = cliente_painel.executar('invert_pause_status', {'code': codigo, 'pause': '1'})
        return responder_acao('colocar_pausa', codigo, res)

    @bp.route('/admin/agentes/<codigo>/remover-fila', methods=['POST'], endpoint='agentes_remover_fila')
    def remover_fila(codigo):
        try:
            codigo = _codigo(codigo)
        except ValueError as erro:
            return jsonify(ok=False, mensagem=str(erro)), 400
        if not pode():
            return negar()
        dados = request.get_json(silent=True) or {}
        try:
            fila = _validar_fila(dados.get('fila'), coletor)
        except (ValueError, TypeError) as erro:
            return jsonify(ok=False, mensagem=str(erro)), 400
        recusa = recusar_se_line_pbx(codigo, fila=fila)
        if recusa:
            return recusa
        if not (cliente_painel and cliente_painel.configurado):
            return jsonify(ok=False, mensagem='Painel NPX não configurado no servidor.'), 503
        try:
            res = cliente_painel.executar('remove_agent', {'code': codigo, 'queue': fila})
        except (ValueError, TypeError, OverflowError) as erro:
            return jsonify(ok=False, mensagem=str(erro)), 400
        return responder_acao('remover_fila', codigo, res)

    @bp.route('/admin/agentes/<codigo>/deslogar', methods=['POST'], endpoint='agentes_deslogar')
    def deslogar(codigo):
        try:
            codigo = _codigo(codigo)
        except ValueError as erro:
            return jsonify(ok=False, mensagem=str(erro)), 400
        if not pode():
            return negar()
        recusa = recusar_se_line_pbx(codigo)
        if recusa:
            return recusa
        return responder_acao('deslogar', codigo, cliente.post(f'/callcenter/{codigo}/logoff'))

    @bp.route('/admin/agentes/transferir', methods=['POST'], endpoint='agentes_transferir')
    def rota_transferir():
        dados = request.get_json(silent=True) or {}
        try:
            codigo = _codigo(dados.get('code'))
        except (ValueError, TypeError) as erro:
            return jsonify(ok=False, mensagem=str(erro)), 400
        if not pode():
            return negar()
        recusa = recusar_se_line_pbx(codigo)
        if recusa:
            return recusa
        try:
            res = transferir(cliente_painel, dados, coletor)
            return responder_acao('transferir', codigo, res)
        except (ValueError, TypeError, OverflowError) as erro:
            return jsonify(ok=False, mensagem=str(erro)), 400

    @bp.route('/admin/agentes/prioridade', methods=['POST'], endpoint='agentes_prioridade')
    def rota_prioridade():
        dados = request.get_json(silent=True) or {}
        try:
            codigo = _codigo(dados.get('code'))
        except (ValueError, TypeError) as erro:
            return jsonify(ok=False, mensagem=str(erro)), 400
        if not pode():
            return negar()
        try:
            fila = _validar_fila(dados.get('fila'), coletor)
        except (ValueError, TypeError) as erro:
            return jsonify(ok=False, mensagem=str(erro)), 400
        recusa = recusar_se_line_pbx(codigo, fila=fila)
        if recusa:
            return recusa
        try:
            res = alterar_prioridade(cliente_painel, dados, coletor)
            return responder_acao('prioridade', codigo, res)
        except (ValueError, TypeError, OverflowError) as erro:
            return jsonify(ok=False, mensagem=str(erro)), 400

    return coletor
