"""Conferência administrativa de uma única tabela de classificação IBS/CBS."""
import hashlib
import hmac
import ipaddress
import json
import os
import re
import socket
import time
from datetime import date
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, build_opener

import rtc_local

TABELA = 'CODIGOSCLASSIFTRIBUTARIA_IBSCBS'
CAMPOS = ('CCT_CODIGO', 'CIC_CODIGO', 'CCT_DESCRICAO', 'CCT_REDUCAO',
          'CCT_PERCREDIBS', 'CCT_PERCREDCBS')
ROTULO_DNS = '[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?'
# O último rótulo começa com letra. Isso exclui IPs abreviados, decimais ou hexadecimais.
NOME_DNS = re.compile(rf'(?:{ROTULO_DNS}\.)*(?=[a-z]){ROTULO_DNS}')


class Aviso(Exception):
    """Mensagem que pode ser exibida ao administrador."""


class SemRedirecionamento(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def percentual(valor):
    if valor is None:
        raise Aviso('Percentual ausente')
    try:
        numero = Decimal(str(valor))
        if numero.is_finite() and 0 <= numero <= 100 and numero == numero.quantize(Decimal('.01')):
            return format(numero, '.2f')
    except InvalidOperation:
        pass
    raise Aviso('Percentual incompatível com NUMERIC(15,2)')


def catalogo(fonte, dia):
    if fonte != 'rfb':
        raise Aviso('Selecione uma fonte válida.')
    base = os.getenv('RTC_CALCULADORA_URL', 'http://127.0.0.1:8080/api/calculadora').rstrip('/')
    u = urlsplit(base)
    if u.scheme != 'https' and not (u.scheme == 'http' and u.hostname in ('localhost', '127.0.0.1', '::1')):
        raise Aviso('Configure a Calculadora local ou use HTTPS.')
    url = base + '/dados-abertos/classificacoes-tributarias/cbs-ibs?data=' + dia
    with build_opener(SemRedirecionamento()).open(url, timeout=12) as resposta:
        registros = json.loads(resposta.read(8_000_000), parse_float=Decimal)
    for r in registros:
        yield (r['codigo'], r.get('descricao') or r.get('nomenclatura'), r.get('percentualReducaoIbsUf'),
               r.get('percentualReducaoIbsMun'), r.get('percentualReducaoCbs'))


def referencia(registros):
    saida = {}
    try:
        for codigo, descricao, uf, mun, cbs in registros:
            if not re.fullmatch('[0-9]{6}', codigo) or int(codigo) in saida:
                raise Aviso('A fonte retornou código inválido ou repetido.')
            erro = ''
            try:
                if not isinstance(descricao, str) or not descricao.strip() or len(descricao) > 1000:
                    raise Aviso('Descrição vazia ou acima de 1.000 caracteres')
                if percentual(uf) != percentual(mun):
                    raise Aviso('IBS estadual e municipal diferentes')
                uf, cbs = percentual(uf), percentual(cbs)
            except Aviso as exc:
                erro = str(exc)
                uf = cbs = None
            saida[int(codigo)] = (int(codigo[:3]), descricao, uf, cbs, erro)
    except Aviso:
        raise
    except Exception as exc:
        raise Aviso('Não foi possível consultar a fonte selecionada. Confira a conexão e a versão do serviço.') from exc
    if not saida:
        raise Aviso('Fonte sem dados para a data escolhida.')
    return saida


def ler_banco(cursor):
    cursor.execute('SELECT CIC_CODIGO FROM CST_IBSCBS')
    csts = {r[0] for r in cursor.fetchall()}
    cursor.execute(f"SELECT {', '.join(CAMPOS)} FROM {TABELA} ORDER BY CCT_CODIGO")
    linhas = {}
    for codigo, cst, desc, reducao, ibs, cbs in cursor.fetchall():
        if not isinstance(codigo, int) or codigo in linhas or not 0 <= codigo <= 999999:
            raise Aviso('Código duplicado ou incompatível no banco.')
        linhas[codigo] = [cst, desc, *[None if v is None else format(v, '.2f') for v in (reducao, ibs, cbs)]]
    return linhas, csts


def comparar(base, atual, csts, charset):
    resultado = []
    for codigo in sorted(base.keys() | atual.keys()):
        antes = atual.get(codigo)
        depois = None
        erro = ''
        if codigo not in base:
            erro = 'Fora da referência. Registro preservado'
        else:
            cst, descricao, ibs, cbs, erro = base[codigo]
            if not erro and cst not in csts:
                erro = f'CST {cst:03} ausente em CST_IBSCBS'
            if not erro and charset == 'WIN1252':
                try:
                    descricao.encode('cp1252')
                except UnicodeEncodeError:
                    erro = 'Descrição incompatível com WIN1252'
            depois = [cst, descricao, antes[2] if antes else None, ibs, cbs]
        tipo = 'bloqueado' if erro else 'novo' if not antes else 'igual' if antes == depois else 'alterado'
        resultado.append(dict(codigo=f'{codigo:06}', tipo=tipo, antes=antes, depois=depois, erro=erro))
    return resultado


def gravar(cursor, itens):
    for item in itens:
        cst, descricao, _, ibs, cbs = item['depois']
        valores = (cst, descricao, Decimal(ibs), Decimal(cbs), int(item['codigo']))
        if item['tipo'] == 'novo':
            cursor.execute(f'INSERT INTO {TABELA} (CIC_CODIGO,CCT_DESCRICAO,CCT_PERCREDIBS,'
                           'CCT_PERCREDCBS,CCT_CODIGO,CCT_REDUCAO) VALUES (?,?,?,?,?,NULL)', valores)
        elif item['tipo'] == 'alterado':
            cursor.execute(f'UPDATE {TABELA} SET CIC_CODIGO=?, CCT_DESCRICAO=?, CCT_PERCREDIBS=?, '
                           'CCT_PERCREDCBS=? WHERE CCT_CODIGO=?', valores)
        else:
            raise Aviso('Registro não elegível para gravação.')


def resolver_externo(valor):
    """Valida um IPv4 ou nome DNS e devolve o nome e o IP que será usado na conexão."""
    host = valor.strip().lower() if isinstance(valor, str) else ''
    try:
        ips = [ipaddress.IPv4Address(host)]
    except ValueError:
        if len(host) > 253 or not NOME_DNS.fullmatch(host):
            raise Aviso('Informe um IPv4 ou nome DNS/CNAME válido, sem protocolo, porta nem caminho.') from None
        try:
            respostas = socket.getaddrinfo(host, None, socket.AF_INET, socket.SOCK_STREAM)
        except (OSError, UnicodeError) as exc:
            raise Aviso('Não foi possível resolver o nome informado para um IPv4.') from exc
        ips = sorted({ipaddress.IPv4Address(r[4][0]) for r in respostas})
        if not ips:
            raise Aviso('Não foi possível resolver o nome informado para um IPv4.') from None
    if any(ip.packed[0] == 0 or ip.is_multicast or ip.is_link_local or ip.is_reserved or ip.is_loopback
           for ip in ips):
        raise Aviso('Endereço inválido para conexão externa. Para este servidor, use Local com o endereço preenchido.')
    return host, str(ips[0])


def conectar(destino, dados):
    try:
        import fdb
        return fdb.connect(host=destino['ip'], port=destino['porta'], database=destino['banco'],
                           charset=destino['charset'], user=dados['usuario'], password=dados['senha'],
                           isolation_level=fdb.ISOLATION_LEVEL_SNAPSHOT)
    except ImportError as exc:
        raise Aviso('Instale o driver fdb e o cliente Firebird no servidor.') from exc
    except Exception as exc:
        raise Aviso('Conexão recusada. Confira destino, credenciais e biblioteca cliente Firebird.') from exc


def executar(dados, servidores, operador, segredo, pasta):
    acao = dados.get('acao')
    if acao == 'sincronizar':
        dia = date.fromisoformat(dados['dia']).isoformat()
        return rtc_local.sincronizar(pasta, dados['fonte'], dia)
    if acao == 'listar':
        registros, info = rtc_local.ler(pasta, dados.get('fonte'), date.fromisoformat(dados['dia']).isoformat())
        return dict(local=info, linhas=[
            dict(codigo=f'{codigo:06}', tipo='local', antes=None, depois=[cst, descricao, None, ibs, cbs], erro=erro)
            for codigo, (cst, descricao, ibs, cbs, erro) in sorted(referencia(registros).items())])
    if acao not in ('testar', 'comparar', 'aplicar'):
        raise Aviso('Ação inválida.')
    servidor = dados.get('servidor', '')
    banco = dados.get('banco', '').strip()
    porta = dados.get('porta')
    charset = dados.get('charset')
    if type(porta) is not int or not 1 <= porta <= 65535:
        raise Aviso('Informe uma porta entre 1 e 65535.')
    if servidor == '__manual__':
        host, ip = resolver_externo(dados.get('ip'))
    elif servidor == 'Local' and servidor in servidores:
        # Local aceita outro destino digitado. O endereço cadastrado continua confiável.
        host = ip = servidores[servidor]['host']
        digitado = dados.get('ip')
        if digitado is not None and digitado != host and (digitado, host) != ('localhost', '127.0.0.1'):
            host, ip = resolver_externo(digitado)
    elif servidor in servidores:
        host = ip = servidores[servidor]['host']
    else:
        raise Aviso('Selecione um servidor cadastrado ou cliente externo.')
    if (not banco or len(banco) > 512 or any(c in banco for c in ('\x00', '\r', '\n'))
            or charset not in ('UTF8', 'WIN1252') or not dados.get('usuario') or not dados.get('senha')):
        raise Aviso('Confira o destino e as credenciais.')
    # Conecta ao IP já validado. Resolver o nome de novo permitiria trocar o destino.
    destino = dict(host=host, ip=ip, porta=porta, banco=banco, charset=charset)
    endereco = f'{host}:{porta}' + (f' ({ip})' if ip != host else '')
    if acao != 'testar':
        dia = date.fromisoformat(dados['dia']).isoformat()
        fonte = dados['fonte']
        registros, info = rtc_local.ler(pasta, fonte, dia)
        base = referencia(registros)
    conn = conectar(destino, dados)
    try:
        cursor = conn.cursor()
        atual, csts = ler_banco(cursor)
        if acao == 'testar':
            conn.rollback()
            return dict(total=len(atual), destino=endereco)
        linhas = comparar(base, atual, csts, charset)
        for linha in linhas:
            if linha['codigo'] in info.get('historicos', ()):
                linha['erro'] = 'Vigência encerrada. Registro preservado'
            elif linha['codigo'] in info.get('futuros', ()):
                linha['erro'] = 'Vigência futura. Registro preservado'
        instante = int(time.time()) if acao == 'comparar' else int(dados['instante'])
        conteudo = json.dumps([operador, destino, dados['usuario'], fonte, dia, info['versao'], instante, linhas],
                             sort_keys=True, ensure_ascii=False).encode()
        assinatura = hmac.digest(segredo, conteudo, hashlib.sha256).hex()
        if acao == 'comparar':
            conn.rollback()
            return dict(linhas=linhas, instante=instante, assinatura=assinatura, local=info, destino=endereco)
        if not 0 <= time.time() - instante <= 600 or not hmac.compare_digest(assinatura, dados['assinatura']):
            raise Aviso('Comparação expirada ou dados alterados. Compare novamente.')
        codigos = set(dados['codigos'])
        itens = [i for i in linhas if i['codigo'] in codigos and i['tipo'] in ('novo', 'alterado')]
        if not itens or len(itens) != len(codigos) or dados.get('confirmar') != banco:
            raise Aviso('Seleção ou confirmação inválida.')
        gravar(cursor, itens)
        conferido, _ = ler_banco(cursor)
        if conferido != {**atual, **{int(i['codigo']): i['depois'] for i in itens}}:
            raise Aviso('A leitura após a gravação divergiu da prévia. Operação desfeita.')
        # Evita trocar a versão local entre a última conferência e o commit.
        with rtc_local.conexao(pasta, True) as db:
            estado = db.execute('SELECT versao FROM fontes WHERE chave=?',
                                (rtc_local.chave(fonte, dia),)).fetchone()
            if not estado or estado[0] != info['versao']:
                raise Aviso('Referência local alterada. Compare novamente.')
            conn.commit()
        return dict(aplicados=sorted(codigos), destino=endereco)
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
