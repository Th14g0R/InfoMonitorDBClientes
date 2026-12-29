"""Configuração das integrações externas (painel NPX, API NPX e central PBX).

Contrato:
- configurar_integracoes(bp, conectar) é chamada depois de configurar_agentes.
- GET  /admin/integracoes          -> render_template('integracoes.html', estados=...)
- POST /admin/integracoes/<tipo>   -> form: acao (testar|salvar|reconectar), usuario, segredo, chave
                                      resposta JSON {ok, mensagem}
- Tipos: painel (usuario=e-mail, segredo=senha), npx (segredo=token), pbx (segredo=token, chave=key).
- Só o Master ativo, confirmado no banco a cada requisição. O CSRF é o global do app.
- No Windows, o DPAPI protege cada registro na máquina do serviço.
- O ambiente só fornece valores iniciais quando ainda não há registro.
- Para aplicar um cliente novo, chama bp.aplicar_integracao(tipo, cliente), se existir.
- Segredos nunca voltam ao navegador, à auditoria ou aos logs.
"""

import base64
import json
import logging
import os
import threading
from contextlib import closing
from datetime import datetime
from pathlib import Path
from time import monotonic
from urllib.parse import urlsplit

from flask import abort, jsonify, render_template, request, session

from seguranca import registrar_acao_admin

LOGGER = logging.getLogger(__name__)

TIPOS = ('painel', 'npx', 'pbx')
ACOES = ('testar', 'salvar', 'reconectar')
TAM_MAX = 512
INTERVALO_CARGA = 2.0  # segundos entre consultas de versão por processo
INTERVALO_TESTE = 3.0  # segundos entre testes/reconexões do mesmo tipo

# Variáveis do .env usadas como fallback, por tipo e campo.
ENV_CAMPOS = {
    'painel': {'usuario': 'NPX_PAINEL_EMAIL', 'segredo': 'NPX_PAINEL_SENHA'},
    'npx': {'segredo': 'NPX_API_TOKEN'},
    'pbx': {'segredo': 'PBX_API_TOKEN', 'chave': 'PBX_API_KEY'},
}
URLS = {
    'painel': ('NPX_PAINEL_URL', 'https://app.npx.com.br'),
    'npx': ('NPX_API_URL', 'https://app.npxtech.com.br/api'),
    'pbx': ('PBX_BASE_URL', ''),
}
CAMPOS_OBRIGATORIOS = {
    'painel': ('usuario', 'segredo'),
    'npx': ('segredo',),
    'pbx': ('segredo', 'chave'),
}

SQL_TABELA = """
CREATE TABLE IF NOT EXISTS integracoes_credenciais (
    tipo TEXT PRIMARY KEY,
    dados_cifrados TEXT NOT NULL,
    atualizado_em TEXT NOT NULL,
    atualizado_por TEXT,
    ultima TEXT
)
"""


class ChaveIndisponivel(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# Criptografia
# ---------------------------------------------------------------------------

def _fernet(*, legado=False):
    from cryptography.fernet import Fernet

    caminho = os.getenv('INTEGRACOES_KEY_PATH', '').strip() if legado else ''
    if caminho:
        arquivo = Path(caminho).resolve()
        raiz = Path(__file__).resolve().parent
        try:
            arquivo.relative_to(raiz)
            raise ChaveIndisponivel('A chave das integrações não pode ficar dentro da pasta do sistema.')
        except ValueError:
            pass
        if not arquivo.is_file() or arquivo.stat().st_size > 1024:
            raise ChaveIndisponivel('Arquivo de chave das integrações inacessível ou inválido.')
        chave = arquivo.read_text(encoding='utf-8').strip()
    else:
        chave = os.environ.get('INTEGRACOES_FERNET_KEY', '').strip()
    if not chave:
        raise ChaveIndisponivel('Proteção das integrações indisponível nesta máquina.')
    try:
        return Fernet(chave.encode('ascii'))
    except Exception:
        raise ChaveIndisponivel('Chave das integrações inválida.') from None


def _dpapi(conteudo, proteger):
    """DPAPI em escopo de máquina, sem interface interativa para o serviço."""
    import ctypes as ct
    from ctypes import wintypes as wt

    class Blob(ct.Structure):
        _fields_ = [('tamanho', wt.DWORD), ('dados', ct.c_void_p)]

    def blob(valor):
        return Blob(len(valor), ct.cast(ct.create_string_buffer(valor), ct.c_void_p))

    entrada = blob(conteudo)
    entropia = blob(b'InfoMonitorDBClientes/telefonia/v1')
    saida = Blob()
    crypt = ct.WinDLL('crypt32')
    funcao = crypt.CryptProtectData if proteger else crypt.CryptUnprotectData
    ptr = ct.POINTER(Blob)
    funcao.argtypes = [ptr, ct.c_void_p, ptr, ct.c_void_p, ct.c_void_p, wt.DWORD, ptr]
    funcao.restype = wt.BOOL
    liberar = ct.WinDLL('kernel32').LocalFree
    liberar.argtypes = [ct.c_void_p]
    liberar.restype = ct.c_void_p
    ui_forbidden, local_machine = 1, 4
    flags = ui_forbidden | (local_machine if proteger else 0)
    if not funcao(ct.byref(entrada), None, ct.byref(entropia), None, None, flags, ct.byref(saida)):
        raise ChaveIndisponivel('O Windows não conseguiu proteger ou ler a credencial nesta máquina.')
    try:
        return ct.string_at(saida.dados, saida.tamanho)
    finally:
        ct.memset(saida.dados, 0, saida.tamanho)
        liberar(saida.dados)


def _cifrar(tipo, dados):
    corpo = json.dumps({'tipo': tipo, 'dados': dados}, separators=(',', ':')).encode()
    if os.name == 'nt':
        return 'dpapi:v1:' + base64.b64encode(_dpapi(corpo, True)).decode('ascii')
    return _fernet().encrypt(corpo).decode('ascii')


def _decifrar(tipo, texto):
    try:
        if texto.startswith('dpapi:v1:'):
            corpo = _dpapi(base64.b64decode(texto[9:], validate=True), False)
        else:
            corpo = _fernet(legado=True).decrypt(texto.encode('ascii'))
        obj = json.loads(corpo)
    except Exception:
        raise ChaveIndisponivel('Credencial ilegível nesta máquina. Cadastre os dados novamente.') from None
    # O tipo dentro do conteúdo cifrado impede trocar linhas entre tipos no banco.
    if not isinstance(obj, dict) or obj.get('tipo') != tipo or not isinstance(obj.get('dados'), dict):
        raise ChaveIndisponivel('Credencial salva com conteúdo inválido.')
    return {k: str(v) for k, v in obj['dados'].items() if isinstance(v, str)}


# ---------------------------------------------------------------------------
# Clientes
# ---------------------------------------------------------------------------

def url_valida(url):
    try:
        partes = urlsplit(url)
        return bool(partes.scheme == 'https' and partes.hostname and partes.port != 0
                    and partes.username is None and not any(c in url for c in '?#\\')
                    and not any(c.isspace() or ord(c) < 32 for c in url))
    except ValueError:
        return False


def url_inicial(tipo):
    nome, padrao = URLS[tipo]
    url = (os.getenv(nome, '').strip() or padrao).rstrip('/')
    return url if url_valida(url) else ''


def criar_cliente(tipo, dados):
    url = dados.get('url', '')
    if not url and tipo != 'pbx':
        dados = {}
    if tipo == 'painel':
        from agentes_npx import ClientePainelNpx
        return ClientePainelNpx(base=url, email=dados.get('usuario', ''), senha=dados.get('segredo', ''))
    if tipo == 'npx':
        from agentes_npx import ClienteNpx
        return ClienteNpx(base=url, token=dados.get('segredo', ''))
    if tipo == 'pbx':
        from pbx_monitor import ClientePbx
        return ClientePbx(base_url=url, token=dados.get('segredo', ''), key=dados.get('chave', ''))
    raise ValueError(tipo)


def testar_cliente(tipo, cliente):
    """Faz uma chamada leve de leitura. Levanta RuntimeError com mensagem segura em caso de falha."""
    if not cliente.configurado:
        raise RuntimeError('Integração incompleta ou com URL inválida.')
    if tipo == 'painel':
        cliente.autenticar(forcar=True)
    elif tipo == 'npx':
        resposta = cliente.get('/call_center_reports/report_pause_details?per_page=1')
        if (not isinstance(resposta, dict) or resposta.get('error')
                or not isinstance(resposta.get('report_data'), list)):
            raise RuntimeError('A API NPX não retornou o relatório esperado. Confira o token e as permissões.')
    elif tipo == 'pbx':
        cliente.listar_dispositivos()


def _mensagem_segura(erro, dados):
    if isinstance(erro, RuntimeError):
        texto = str(erro)
        for valor in sorted((v for v in dados.values() if v), key=len, reverse=True):
            texto = texto.replace(valor, '***')
        return texto[:200] or 'Falha ao validar a integração.'
    return 'Falha de comunicação ao validar a integração.'


# ---------------------------------------------------------------------------
# Rotas
# ---------------------------------------------------------------------------

def configurar_integracoes(bp, conectar):
    trava_carga = threading.Lock()
    versoes = {}
    proxima_carga = 0.0
    ultimo_teste = {}
    trava_teste = threading.Lock()
    operacoes = {tipo: threading.Lock() for tipo in TIPOS}

    def garantir_tabela(conn):
        conn.execute(SQL_TABELA)

    def usuario_autorizado():
        uid = session.get('user_id')
        if not session.get('logged_in') or not uid:
            return None
        try:
            with closing(conectar()) as conn:
                linha = conn.execute(
                    'SELECT * FROM usuarios WHERE id = ?', (uid,)).fetchone()
        except Exception:
            LOGGER.warning('Falha ao confirmar o acesso às integrações.')
            return None
        permitido = linha and (linha['eh_master'] or
                               ('perm_integracoes' in linha.keys() and linha['perm_integracoes']))
        if not permitido or not linha['ativo']:
            return None
        return linha

    def ler_salvo(tipo):
        """Retorna (linha, dados|None, erro|None)."""
        with closing(conectar()) as conn:
            garantir_tabela(conn)
            linha = conn.execute(
                'SELECT tipo, dados_cifrados, atualizado_em, atualizado_por, ultima '
                'FROM integracoes_credenciais WHERE tipo = ?', (tipo,)).fetchone()
        if not linha:
            return None, None, None
        try:
            return linha, _decifrar(tipo, linha['dados_cifrados']), None
        except ChaveIndisponivel as erro:
            return linha, None, str(erro)

    def completo(tipo, dados):
        return url_valida(dados.get('url', '')) and all(dados.get(c) for c in CAMPOS_OBRIGATORIOS[tipo])

    def efetivos(tipo):
        try:
            linha, salvo, erro = ler_salvo(tipo)
        except Exception:
            return {}, 'erro', 'Falha ao ler o banco.'
        if linha is not None:
            if erro:
                return {}, 'erro', erro
            # Registros Fernet antigos não incluíam o endereço.
            if 'url' not in salvo:
                salvo['url'] = url_inicial(tipo)
            if not completo(tipo, salvo):
                return {}, 'erro', 'Configuração incompleta. Cadastre os dados novamente.'
            return salvo, 'banco', linha['ultima'] or f"Salvo em {linha['atualizado_em']}"
        dados = {campo: os.getenv(var, '').strip() for campo, var in ENV_CAMPOS[tipo].items()}
        dados['url'] = url_inicial(tipo)
        return dados, 'env' if completo(tipo, dados) else 'nenhuma', ''

    def estado(tipo):
        dados, origem, ultima = efetivos(tipo)
        return {'configurado': origem in ('banco', 'env'), 'ultima': ultima,
                'origem': origem, 'url': dados.get('url', '')}

    def gravar(tipo, dados, autor, ultima):
        cifrado = _cifrar(tipo, dados)
        agora = datetime.now().isoformat(timespec='microseconds')
        with closing(conectar()) as conn:
            garantir_tabela(conn)
            conn.execute('BEGIN IMMEDIATE')
            try:
                conn.execute(
                    'INSERT INTO integracoes_credenciais (tipo, dados_cifrados, atualizado_em, atualizado_por, ultima) '
                    'VALUES (?, ?, ?, ?, ?) ON CONFLICT(tipo) DO UPDATE SET dados_cifrados = excluded.dados_cifrados, '
                    'atualizado_em = excluded.atualizado_em, atualizado_por = excluded.atualizado_por, '
                    'ultima = excluded.ultima',
                    (tipo, cifrado, agora, autor, ultima))
                conn.commit()
                return agora
            except Exception:
                conn.rollback()
                raise

    def anotar(tipo, ultima):
        try:
            with closing(conectar()) as conn:
                garantir_tabela(conn)
                conn.execute('UPDATE integracoes_credenciais SET ultima = ? WHERE tipo = ?', (ultima, tipo))
                conn.commit()
        except Exception:
            LOGGER.warning('Falha ao registrar o último resultado da integração %s.', tipo)

    def aplicar(tipo, cliente):
        aplicador = getattr(bp, 'aplicar_integracao', None)
        if not callable(aplicador):
            return False
        aplicador(tipo, cliente)
        return True

    def ler_formulario(tipo):
        dados = {}
        for campo in (*CAMPOS_OBRIGATORIOS[tipo], 'url'):
            valor = (request.form.get(campo) or '').strip()
            if len(valor) > TAM_MAX or any(ord(ch) < 32 or ord(ch) == 127 for ch in valor):
                raise ValueError(f'Campo {campo} inválido.')
            if campo in ('segredo', 'chave') and any(ch.isspace() for ch in valor) and tipo != 'painel':
                raise ValueError('Token e chave não podem conter espaços.')
            dados[campo] = valor
        if dados['url'] and not url_valida(dados['url']):
            raise ValueError('Use uma URL HTTPS válida, sem usuário, senha, consulta ou fragmento.')
        dados['url'] = dados['url'].rstrip('/')
        if tipo == 'painel' and dados.get('usuario') and ('@' not in dados['usuario'] or ' ' in dados['usuario']):
            raise ValueError('Informe um e-mail válido para o painel.')
        return dados

    def mesclar(tipo, novos):
        """Campos em branco mantêm o valor em uso (os segredos nunca são reexibidos)."""
        atuais, origem, _ = efetivos(tipo)
        url = novos['url'] or atuais.get('url', '')
        if url != atuais.get('url') or origem not in ('env', 'banco'):
            return dict(novos, url=url)
        return {campo: valor or atuais[campo] for campo, valor in novos.items()}

    def limitar(tipo):
        with trava_teste:
            agora = monotonic()
            if agora - ultimo_teste.get(tipo, -999.0) < INTERVALO_TESTE:
                return False
            ultimo_teste[tipo] = agora
            return True

    def carregar_salvos():
        nonlocal proxima_carga
        with trava_carga:
            if monotonic() < proxima_carga:
                return
            try:
                with closing(conectar()) as conn:
                    if not versoes:
                        garantir_tabela(conn)
                    atuais = {r['tipo']: r['atualizado_em'] for r in conn.execute(
                        'SELECT tipo, atualizado_em FROM integracoes_credenciais')}
            except Exception:
                proxima_carga = monotonic() + INTERVALO_CARGA
                LOGGER.warning('Falha ao consultar versões das integrações.')
                if not versoes:
                    for tipo in TIPOS:
                        aplicar(tipo, criar_cliente(tipo, {}))
                return
            for tipo in TIPOS:
                versao = atuais.get(tipo)
                if tipo in versoes and versoes[tipo] == versao:
                    continue
                # Salvar e reconectar já detêm a trava do tipo durante a validação.
                if not operacoes[tipo].acquire(blocking=False):
                    continue
                try:
                    dados, origem, _ = efetivos(tipo)
                    if origem == 'erro':
                        LOGGER.warning('Integração %s ilegível. Reconfigure no painel.', tipo)
                    if aplicar(tipo, criar_cliente(tipo, dados)) and origem != 'erro':
                        versoes[tipo] = versao
                except Exception as erro:
                    LOGGER.warning('Falha ao carregar a integração %s: %s', tipo, type(erro).__name__)
                finally:
                    operacoes[tipo].release()
            proxima_carga = monotonic() + INTERVALO_CARGA

    @bp.before_app_request
    def _carregar_integracoes_salvas():
        if monotonic() >= proxima_carga:
            carregar_salvos()

    def pagina_integracoes():
        if not usuario_autorizado():
            abort(403)
        return render_template('integracoes.html', estados={t: estado(t) for t in TIPOS})

    def acao_integracao(tipo):
        autorizado = usuario_autorizado()
        if not autorizado:
            return jsonify(ok=False, mensagem='Você não tem permissão para alterar integrações.'), 403
        if tipo not in TIPOS:
            return jsonify(ok=False, mensagem='Integração desconhecida.'), 404
        acao = (request.form.get('acao') or '').strip()
        if acao not in ACOES:
            return jsonify(ok=False, mensagem='Ação inválida.'), 400
        if not operacoes[tipo].acquire(blocking=False):
            return jsonify(ok=False, mensagem='Já há uma validação em andamento.'), 409
        try:
            return executar(tipo, acao, autorizado['nome'] or str(autorizado['id']))
        finally:
            operacoes[tipo].release()

    def executar(tipo, acao, autor):

        if acao == 'reconectar':
            dados, origem, _ = efetivos(tipo)
        else:
            try:
                novos = ler_formulario(tipo)
            except ValueError as erro:
                return jsonify(ok=False, mensagem=str(erro)), 400
            dados, origem = mesclar(tipo, novos), 'formulario'
        if not completo(tipo, dados):
            nomes = {'url': 'URL HTTPS', 'usuario': 'e-mail', 'segredo': 'senha' if tipo == 'painel' else 'token',
                     'chave': 'chave da API'}
            faltam = [nomes[c] for c in ('url', *CAMPOS_OBRIGATORIOS[tipo]) if not dados.get(c)]
            return jsonify(ok=False, mensagem='Preencha: ' + ', '.join(faltam) + '.'), 400
        if not limitar(tipo):
            return jsonify(ok=False, mensagem='Aguarde alguns segundos antes de tentar de novo.'), 429

        agora = datetime.now().strftime('%d/%m/%Y %H:%M')
        try:
            cliente = criar_cliente(tipo, dados)
            testar_cliente(tipo, cliente)
        except Exception as erro:
            mensagem = _mensagem_segura(erro, dados)
            registrar_acao_admin(f'integracao_{acao}', {'tipo': tipo, 'ok': False})
            if acao == 'reconectar':
                anotar(tipo, f'Falha em {agora}')
            return jsonify(ok=False, mensagem=mensagem), 400

        if acao == 'testar':
            registrar_acao_admin('integracao_testar', {'tipo': tipo, 'ok': True})
            return jsonify(ok=True, mensagem='Conexão validada. Nada foi salvo.')

        if acao == 'salvar':
            try:
                versao = gravar(tipo, dados, autor, f'Salvo em {agora} por {autor}')
            except ChaveIndisponivel as erro:
                registrar_acao_admin('integracao_salvar', {'tipo': tipo, 'ok': False, 'motivo': 'chave'})
                return jsonify(ok=False, mensagem=str(erro)), 500
            except Exception:
                LOGGER.exception('Falha ao salvar a integração %s.', tipo)
                registrar_acao_admin('integracao_salvar', {'tipo': tipo, 'ok': False})
                return jsonify(ok=False, mensagem='Falha ao salvar a integração.'), 500

        try:
            aplicado = aplicar(tipo, cliente)
            if aplicado and acao == 'salvar':
                versoes[tipo] = versao
        except Exception as erro:
            LOGGER.warning('Falha ao aplicar a integração %s: %s', tipo, type(erro).__name__)
            aplicado = False
        registrar_acao_admin(f'integracao_{acao}', {
            'tipo': tipo, 'ok': True, 'aplicado': aplicado, 'origem': origem})
        if acao == 'reconectar':
            anotar(tipo, f'Reconectado em {agora} por {autor}')
            mensagem = 'Integração reconectada.' if aplicado else 'Conexão validada, mas não foi possível aplicar agora.'
        else:
            mensagem = 'Integração salva e aplicada.' if aplicado else 'Integração salva. O sistema tentará aplicá-la no próximo acesso.'
        return jsonify(ok=aplicado, mensagem=mensagem, estado=estado(tipo))

    bp.add_url_rule('/admin/integracoes', 'integracoes', pagina_integracoes, methods=['GET'])
    bp.add_url_rule('/admin/integracoes/<tipo>', 'integracoes_acao', acao_integracao, methods=['POST'])
    bp.integracoes_estado = estado
    bp.integracoes_carregar = carregar_salvos
