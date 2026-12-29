"""Leitura da LC 214, Anexo XVII, e das tabelas de IS da MP 1399 para 2027."""
import gzip
import hashlib
import html
import json
import logging
import os
import re
import tempfile
import threading
import time
from datetime import date
from pathlib import Path
from urllib.request import Request, urlopen

from rtc_svrs import motivo

LC = 'https://www.planalto.gov.br/ccivil_03/leis/lcp/lcp214.htm'
MP = 'https://www.planalto.gov.br/ccivil_03/_ato2023-2026/2026/mpv/mpv1399.htm'
STATIC = Path(__file__).parent / 'static'
LIMITE = 12 * 1024 * 1024
_trava = threading.Lock()
_cache = {}


def ler(url):
    req = Request(url, headers={'Accept-Encoding': 'gzip',
                                'User-Agent': 'Mozilla/5.0 (compatible; InfoMonitorRTC/1.0)'})
    with urlopen(req, timeout=12) as resposta:
        if resposta.headers.get('Content-Encoding') == 'gzip':
            with gzip.GzipFile(fileobj=resposta) as fluxo:
                dados = fluxo.read(LIMITE + 1)
        else:
            dados = resposta.read(LIMITE + 1)
    if len(dados) > LIMITE:
        raise ValueError('Documento excede o limite')
    try:
        return dados.decode('utf8')
    except UnicodeDecodeError:
        return dados.decode('latin1')


def texto(trecho):
    return ' '.join(html.unescape(re.sub(r'<[^>]+>', ' ', trecho)).split())


def verificar(trecho, esperado):
    # Mudanças em exceções, unidades ou ordem das linhas exigem revisão.
    if hashlib.sha256(trecho.encode()).hexdigest() != esperado:
        raise ValueError('Estrutura ou regra legal alterada')


def numero(valor):
    valor = valor.replace(' ', '')
    if not re.fullmatch(r'[0-9]{1,3}(,[0-9]{1,6})?', valor):
        raise ValueError('Número inválido')
    n = float(valor.replace(',', '.'))
    if n > 100:
        raise ValueError('Valor fora da faixa')
    return n


def extrair(mp, lc):
    lei = texto(lc)
    anexo = lei.rsplit('ANEXO XVII ', 1)[1].split('ANEXO XVIII ', 1)[0].strip()
    verificar(anexo, 'eba17f87795f0a19a1fa24624a195ef111f9a5bef99f5e34abdff2f8f2bb0a31')
    prefixos = tuple(x.replace('.', '') for x in re.findall(r'\b(?:87\.03|\d{4}(?:\.\d{2}){0,2})\b', anexo)
                     if x != '8802.60.00')
    corpo = texto(mp)
    if re.search(r'vigência encerrada|sem eficácia|perdeu (?:a )?eficácia|convertida em lei|revogada pela', corpo, re.I):
        raise ValueError('Verificar situação da MP')
    artigos = corpo.split('Art. 1º ', 1)[1].split('Brasília, 4 de novembro', 1)[0]
    verificar(artigos, '8c6e596783f147c9e61b623e5e8d063995bb6272d5314407ed4d942e8f918086')
    tabelas = re.findall(r'<table\b.*?</table>', mp, re.I | re.S)
    tabelas = tabelas[next(i for i, t in enumerate(tabelas) if texto(t).startswith('Descrição Alíquota-base')):]
    verificar(' '.join(texto(t) for t in tabelas[1:11] + tabelas[13:14]), '3a963c5a33e7cf54dc1cda6f4309ea6885b50524106547adf440e7388bedfaf4')

    def linhas(indice, cabecalho):
        return [[texto(c) for c in re.findall(r'<td\b.*?</td>', tr, re.I | re.S)]
                for tr in re.findall(r'<tr\b.*?</tr>', tabelas[indice], re.I | re.S)[cabecalho:]]

    bases = linhas(0, 1)
    bebidas = linhas(11, 2)
    transporte = linhas(12, 1)
    verificar('|'.join(r[0] for r in bases + bebidas + transporte), 'c7f2cc36633fb8fd7ceca0911370ef08a52a60c02685b2d7ab30d67fbabfb41a')
    if len(bebidas) != 11 or len(transporte) != 5 or len(bases) != 2:
        raise ValueError('Anexos incompletos')
    if not bebidas[4][1:] == bebidas[5][1:] == bebidas[6][1:]:
        raise ValueError('Exceções do IS05 divergentes')
    taxas = {}
    for i, linha in enumerate(bebidas[:5] + bebidas[7:] + transporte, 1):
        base = numero(linha[1].split(' + ')[0]) / 100
        fator = numero(linha[2])
        if not 0 < fator <= 3:
            raise ValueError('Fator inválido')
        if i in (10, 11):
            if numero(bases[i-10][1]) / 100 != base or numero(linha[3].split('×')[1]) != fator:
                raise ValueError('Anexos I e V divergentes')
            final = base * fator
        else:
            final = numero(linha[3]) / 100
            if abs(base * fator - final) > 0.00051:
                raise ValueError('Alíquota final divergente')
        especifica = str(numero(linha[4])) if i == 8 else ''
        if i <= 9 and i != 8 and linha[4] != '-':
            raise ValueError('Nova alíquota específica')
        imp = 1.45 if i <= 7 else 1.17 if i >= 10 else 1
        taxas[f'IS{i:02}'] = [base, fator, final, especifica, imp, final * imp]
    # Arts. 6º a 8º, conferidos com o restante do texto acima.
    taxas['IS15'] = [0, 1, 0, '', 1, 0]
    taxas['IS16'] = [.005, 1, .005, '', 1, .005]
    return taxas, prefixos


def categoria(ncm, prefixos):
    n = ncm.replace('.', '')
    if n == '88026000' or not n.startswith(prefixos):
        return None
    for prefixo, codigo in [('2202', 1), ('2203', 2), ('2204', 3), ('2206', 3), ('2205', 4),
                            ('22084000', 6), ('2208', 7), ('24022000', 8), ('24', 9),
                            ('8703', 10), ('8704', 11), ('8802', 12), ('89033', 13),
                            ('8903', 14), ('26', 15), ('27', 15)]:
        if n.startswith(prefixo):
            return f'IS{codigo:02}'
    raise ValueError('NCM sem regra')


def montar(mp, lc):
    taxas, prefixos = extrair(mp, lc)
    base = json.loads((STATIC / 'rtc_dados.json').read_text(encoding='utf8'))
    mapa = {r[0]: cod for r in base['rows'] if (cod := categoria(r[0], prefixos))}
    if not mapa or len(taxas) != len(base['is']):
        raise ValueError('Base incompleta')
    return {'taxas': taxas, 'mapa': mapa, 'verificado': time.time()}


def consultar(diretorio, manual=False):
    if date.today().year > 2027:
        return {'motivo': 'Referência exclusiva de 2027. Consulte a legislação do ano desejado.'}
    arquivo = Path(diretorio) / 'rtc_is_2027.json'
    with _trava:
        agora = time.time()
        anterior, tentar, erro = _cache.get(arquivo, ({}, 0, ''))
        if not anterior:
            try:
                salvo = json.loads(arquivo.read_text(encoding='utf8'))
                if (isinstance(salvo, dict) and isinstance(salvo.get('verificado'), (int, float))
                        and len(salvo['taxas']) == 16 and salvo['mapa']):
                    anterior = salvo
            except (OSError, ValueError, TypeError, KeyError):
                pass
        if agora < tentar:
            return dict(anterior, motivo=erro, recente=True)
        if not erro and agora - anterior.get('verificado', 0) < (60 if manual else 3600):
            return dict(anterior, recente=True)

        try:
            novo = montar(ler(MP), ler(LC))
        except Exception as exc:
            logging.exception('Erro ao conferir o Imposto Seletivo no Planalto')
            if isinstance(exc, (ValueError, IndexError, KeyError, StopIteration)):
                erro = 'Documento oficial fora do padrão validado. Revisão necessária.'
            else:
                erro = motivo(exc).replace('SVRS', 'fonte do Planalto')
            _cache[arquivo] = anterior, time.time() + 60, erro
            return dict(anterior, motivo=erro)

        caminho = None
        try:
            with tempfile.NamedTemporaryFile(dir=diretorio, delete=False, mode='w', encoding='utf8') as tmp:
                caminho = Path(tmp.name)
                json.dump(novo, tmp)
            os.replace(caminho, arquivo)
        except OSError:
            logging.exception('Falha ao salvar cache do IS')
            novo['temporario'] = True
            if caminho:
                try:
                    caminho.unlink(missing_ok=True)
                except OSError:
                    logging.warning('Arquivo temporário de IS retido')
        _cache[arquivo] = novo, 0, ''
        return novo
