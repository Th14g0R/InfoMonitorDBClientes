"""Consulta compartilhada da tabela pública de classificação tributária da SVRS."""
import json
import logging
import os
import re
import tempfile
import threading
import time
import ssl
from urllib.error import HTTPError, URLError
from datetime import date
from pathlib import Path
from urllib.request import urlopen

URL = 'https://dfe-portal.svrs.rs.gov.br/CFF/ClassificacaoTributaria'
LIMITE = 16 * 1024 * 1024
_trava = threading.Lock()
_falha_ate = 0
_motivo = ''
_memoria = {}


def motivo(erro):
    if isinstance(erro, HTTPError):
        return f'SVRS respondeu HTTP {erro.code}.'
    causa = erro.reason if isinstance(erro, URLError) else erro
    if isinstance(causa, ssl.SSLError):
        return 'Falha na conexão segura com a SVRS.'
    if isinstance(causa, TimeoutError):
        return 'Tempo de consulta à SVRS esgotado.'
    if isinstance(erro, (ValueError, KeyError, TypeError)):
        return 'Formato da tabela SVRS não reconhecido.'
    return 'Servidor sem comunicação com a SVRS.'



def baixar():
    with urlopen(URL, timeout=12) as resposta:
        corpo = resposta.read(LIMITE + 1)
    if len(corpo) > LIMITE:
        raise ValueError('Resposta excessiva')
    texto = corpo.decode('utf-8')
    inicio = re.search(r'\bvar\s+dadosOriginais\s*=\s*', texto)
    if not inicio:
        raise ValueError('Formato SVRS desconhecido')
    grupos, _ = json.JSONDecoder().raw_decode(texto, inicio.end())
    return converter(grupos)


def converter(grupos):
    linhas = {}
    for grupo in grupos:
        for item in grupo['ClassificacoesTributarias']:
            codigo = item['CodClassTrib']
            if (not re.fullmatch('[0-9]{6}', codigo) or codigo in linhas
                    or codigo[:3] != grupo['Cst'] or item['Cst'] != grupo['Cst']):
                raise ValueError('Código inconsistente')
            reducoes = [item[k] for k in ('PercRedIbs', 'PercRedCbs')]
            docs = [item[k] for k in ('IndNfe', 'IndNfce', 'IndNfse', 'IndCte')]
            if (not all(type(v) in (int, float) and 0 <= v <= 100 for v in reducoes)
                    or not all(isinstance(v, bool) for v in docs)):
                raise ValueError('Indicadores inválidos')
            link = item['TexUrlLegislacao'] or ''
            if not re.match(r'https://(?:www\.)?planalto\.gov\.br/', link):
                link = ''
            lei = re.search(r'/lcp(\d+)\.htm#art(\d+)', link, re.I)
            base = f'LC {lei[1]}, art. {lei[2]}' if lei else 'Consultar fonte'
            nome = item['NomeClassTrib']
            if not isinstance(nome, str) or not nome.strip():
                raise ValueError('Descrição ausente')
            fim = item['DthFimVig']
            validade = date.fromisoformat(fim[:10]).isoformat() if fim else ''
            linhas[codigo] = [grupo['Cst'], grupo['NomeCst'], codigo,
                              item['NomeReduzido'] or nome, nome,
                              *[v / 100 for v in reducoes], base,
                              *['Sim' if v else '' for v in docs], validade, link,
                              date.fromisoformat(item['DthIniVig'][:10]).isoformat()
                              if item.get('DthIniVig') else None]
    if len(linhas) < 173 or '000001' not in linhas:
        raise ValueError('Tabela incompleta')
    return [linhas[k] for k in sorted(linhas)]


def reserva(anterior):
    # A versão empacotada nunca deve impedir uma nova consulta ao portal.
    try:
        arquivo = Path(__file__).parent / 'static' / 'rtc_svrs.json'
        local = json.loads(arquivo.read_text(encoding='utf-8'))
        if local['verificado'] > anterior['verificado'] and len(local['cc']) >= 173:
            anterior = local
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return dict(anterior, falha=True, motivo=_motivo)


def consultar(diretorio, manual=False):
    global _falha_ate, _motivo
    arquivo = Path(diretorio) / 'rtc_cclasstrib.json'
    with _trava:
        anterior = _memoria.get(arquivo, {'cc': [], 'verificado': 0})
        try:
            dados = json.loads(arquivo.read_text(encoding='utf-8'))
            if (isinstance(dados, dict) and isinstance(dados.get('verificado'), (int, float))
                    and dados['verificado'] > anterior['verificado']
                    and isinstance(dados.get('cc'), list) and len(dados['cc']) >= 173):
                anterior = dados
        except (OSError, ValueError):
            pass
        agora = time.time()
        if agora < _falha_ate:
            return reserva(anterior)
        if agora - anterior['verificado'] < (60 if manual else 3600):
            return dict(anterior, recente=True)
        try:
            linhas = baixar()
            novo = {'cc': linhas, 'verificado': time.time()}
        except Exception as erro:
            logging.exception('Falha ao atualizar cClassTrib da SVRS')
            _falha_ate = time.time() + 60
            _motivo = motivo(erro)
            return reserva(anterior)

        caminho = None
        try:
            with tempfile.NamedTemporaryFile(dir=diretorio, delete=False, mode='w', encoding='utf-8') as tmp:
                caminho = Path(tmp.name)
                json.dump(novo, tmp, ensure_ascii=False)
            os.replace(caminho, arquivo)
            _memoria.pop(arquivo, None)
        except OSError:
            logging.exception('Não foi possível persistir a tabela RTC')
            novo['temporario'] = True
            _memoria[arquivo] = novo
            if caminho:
                try:
                    caminho.unlink(missing_ok=True)
                except OSError:
                    logging.warning('Arquivo temporário RTC retido')
        return novo
