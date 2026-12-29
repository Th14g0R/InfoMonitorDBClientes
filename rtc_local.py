"""Base local compartilhada pelo painel RTC e pela conferência do Firebird."""
import hashlib
import json
import sqlite3
import time
from contextlib import closing, contextmanager
from datetime import date
from pathlib import Path

import rtc_is
import rtc_svrs

ARQUIVO = 'rtc_referencia.db'
SCHEMA = """
CREATE TABLE IF NOT EXISTS fontes (
  chave TEXT PRIMARY KEY, versao TEXT NOT NULL, verificado REAL NOT NULL,
  tentativa REAL NOT NULL, erro TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS cclasstrib (
  fonte TEXT NOT NULL, codigo TEXT NOT NULL, cst TEXT NOT NULL,
  descricao TEXT NOT NULL, ibs_uf TEXT, ibs_mun TEXT, cbs TEXT,
  inicio TEXT, fim TEXT, dados TEXT NOT NULL, PRIMARY KEY (fonte,codigo)
);
CREATE TABLE IF NOT EXISTS is_categorias (
  codigo TEXT PRIMARY KEY, descricao TEXT NOT NULL, abrangencia TEXT NOT NULL,
  inicial REAL NOT NULL, fator REAL NOT NULL, final REAL NOT NULL,
  especifica TEXT, fator_importacao REAL NOT NULL, importacao REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS is_ncm (
  ncm TEXT PRIMARY KEY, categoria TEXT NOT NULL REFERENCES is_categorias(codigo)
);
"""


class Indisponivel(Exception):
    pass


def chave(fonte, dia):
    if fonte not in ('svrs', 'rfb'):
        raise Indisponivel('Fonte não reconhecida.')
    return fonte if fonte == 'svrs' else 'rfb:' + date.fromisoformat(dia).isoformat()


@contextmanager
def conexao(pasta, escrita=False):
    with closing(sqlite3.connect(Path(pasta) / ARQUIVO, timeout=10)) as db:
        db.execute('PRAGMA foreign_keys=ON')
        db.executescript(SCHEMA)
        with db:
            db.execute('BEGIN IMMEDIATE' if escrita else 'BEGIN')
            yield db


def salvar(pasta, origem, dados, erro=''):
    agora = time.time()
    t = dados.get('verificado', 0)
    with conexao(pasta, True) as db:
        anterior = db.execute('SELECT verificado FROM fontes WHERE chave=?', (origem,)).fetchone()
        if erro:
            db.execute("""INSERT INTO fontes VALUES (?,'',0,?,?)
                          ON CONFLICT(chave) DO UPDATE SET tentativa=excluded.tentativa, erro=excluded.erro""",
                       (origem, agora, erro))
            return
        if not t or (anterior and anterior[0] >= t):
            return
        # A versão muda só quando o conteúdo muda. Repetir a consulta não invalida comparações.
        conteudo = {k: v for k, v in dados.items() if k in ('taxas', 'mapa', 'cc', 'registros')}
        versao = hashlib.sha256(json.dumps(conteudo, sort_keys=True, default=str).encode()).hexdigest()
        if origem == 'is':
            tabela = {r[0]:r for r in json.loads((rtc_is.STATIC/'rtc_dados.json').read_text('utf8'))['is']}
            if set(dados['taxas']) != set(tabela) or not dados['mapa']:
                raise Indisponivel('Conjunto de IS incompleto.')
            db.execute('DELETE FROM is_ncm')
            db.execute('DELETE FROM is_categorias')
            db.executemany('INSERT INTO is_categorias VALUES (?,?,?,?,?,?,?,?,?)',
                           [(k, *tabela[k][1:3], *v) for k,v in dados['taxas'].items()])
            db.executemany('INSERT INTO is_ncm VALUES (?,?)', dados['mapa'].items())
        else:
            linhas = []
            if origem == 'svrs':
                for r in dados['cc']:
                    inicio = date.fromisoformat(r[14]).isoformat()
                    fim = date.fromisoformat(r[12]).isoformat() if r[12] else None
                    if fim and fim < inicio:
                        raise Indisponivel('Vigência inválida.')
                    ibs, cbs = (str(round(x * 100, 8)) for x in r[5:7])
                    linhas.append((origem,r[2],r[0],r[4],ibs,ibs,cbs,inicio,fim,json.dumps(r,ensure_ascii=False)))
            else:
                for r in dados['registros']:
                    codigo, desc, uf, mun, cbs = r
                    valores = [None if x is None else str(x) for x in (uf,mun,cbs)]
                    linhas.append((origem,codigo,codigo[:3],desc,*valores,None,None,json.dumps(r,default=str,ensure_ascii=False)))
            if not linhas or any(len(r[1]) != 6 or not r[1].isascii() or not r[1].isdigit() for r in linhas):
                raise Indisponivel('Catálogo inválido.')
            db.execute('DELETE FROM cclasstrib WHERE fonte=?', (origem,))
            db.executemany('INSERT INTO cclasstrib VALUES (?,?,?,?,?,?,?,?,?,?)', linhas)
        db.execute('INSERT OR REPLACE INTO fontes VALUES (?,?,?,?,?)', (origem,versao,t,agora,''))


def atualizar(pasta, origem, manual=False):
    try:
        if origem == 'svrs':
            dados = rtc_svrs.consultar(pasta, manual=manual)
            if dados.get('cc') and not dados.get('falha') and len(dados['cc'][0]) < 15:
                dados = dict(cc=rtc_svrs.baixar(), verificado=time.time())
        elif origem == 'is':
            dados = rtc_is.consultar(pasta, manual=manual)
        else:
            from rtc_firebird import catalogo
            registros = list(catalogo('rfb', origem.split(':',1)[1]))
            dados = dict(registros=registros, verificado=time.time())
        erro = dados.get('motivo') or ('Fonte indisponível.' if dados.get('falha') else '')
        salvar(pasta, origem, dados, erro)
        return dados
    except Exception as exc:
        texto = 'Falha na atualização da base local. Confira a fonte e o acesso ao arquivo SQLite.'
        if origem.startswith('rfb:'):
            texto = 'Não foi possível atualizar a base local pela Calculadora da Receita.'
        salvar(pasta, origem, {}, texto)
        raise Indisponivel(texto) from exc


def ler(pasta, fonte, dia):
    origem = chave(fonte, dia)
    with conexao(pasta) as db:
        meta = db.execute('SELECT versao,verificado,erro FROM fontes WHERE chave=?', (origem,)).fetchone()
        # A base fica no servidor e vale para todos os usuários até a próxima atualização.
        if not meta or not meta[1]:
            raise Indisponivel((meta[2] + ' ' if meta and meta[2] else '') +
                               'O servidor ainda não tem base local para esta fonte e data. Clique em Atualizar base local.')
        linhas = db.execute("""SELECT codigo,descricao,ibs_uf,ibs_mun,cbs,inicio,fim
                               FROM cclasstrib WHERE fonte=? ORDER BY codigo""", (origem,)).fetchall()
        ativos = [r[:5] for r in linhas if (not r[5] or r[5] <= dia) and (not r[6] or dia < r[6])]
        if not ativos:
            raise Indisponivel('Nenhum código vigente para a data na base local.')
        return ativos, dict(versao=meta[0], verificado=meta[1], falha=meta[2], total=len(linhas), vigentes=len(ativos),
                            historicos=[r[0] for r in linhas if r[6] and dia >= r[6]],
                            futuros=[r[0] for r in linhas if r[5] and dia < r[5]])


def sincronizar(pasta, fonte, dia):
    origem = chave(fonte, dia)
    try:
        atualizar(pasta, origem, True)
        _, info = ler(pasta, fonte, dia)
        if info['falha']:
            raise Indisponivel(info['falha'] + ' A última base salva no servidor continua em uso.')
    except Indisponivel:
        # Uma falha no catálogo não deve impedir a atualização independente do IS.
        try:
            atualizar(pasta, 'is', True)
        except Indisponivel:
            pass
        raise
    try:
        dados = atualizar(pasta, 'is', True)
        info.update(isErro=dados.get('motivo'), categorias=len(dados.get('taxas', {})),
                    ncms=len(dados.get('mapa', {})))
    except Indisponivel as exc:
        info['isErro'] = str(exc)
    return info
