"""Registro de quem atualizou a cClassTrib, quando e em qual destino."""
import json
import sqlite3
import time
from contextlib import closing

SCHEMA = """
CREATE TABLE IF NOT EXISTS rtc_atualizacoes (
  id INTEGER PRIMARY KEY AUTOINCREMENT, instante REAL NOT NULL,
  usuario_id INTEGER NOT NULL, nome TEXT NOT NULL, email TEXT NOT NULL,
  acao TEXT NOT NULL, situacao TEXT NOT NULL, fonte TEXT, dia TEXT,
  destino TEXT, banco TEXT, codigos TEXT NOT NULL, verificado REAL, empresa TEXT
)
"""
# Uma gravação interrompida fica como "iniciada" e continua visível para conferência.
INICIADA, CONCLUIDA, RECUSADA, INCERTA = 'iniciada', 'concluída', 'não gravada', 'não confirmada'


def _texto(valor, limite=512):
    return valor.strip()[:limite] if isinstance(valor, str) else None


def _preparar(conn):
    conn.execute(SCHEMA)
    # Instalações anteriores criaram a tabela sem a empresa.
    if 'empresa' not in {c['name'] for c in conn.execute('PRAGMA table_info(rtc_atualizacoes)')}:
        try:
            conn.execute('ALTER TABLE rtc_atualizacoes ADD COLUMN empresa TEXT')
        except sqlite3.OperationalError as exc:
            # Outra requisição pode ter criado a coluna no mesmo instante.
            if 'duplicate column' not in str(exc):
                raise


def registrar(conectar, usuario, dados, situacao, verificado=None):
    codigos = dados.get('codigos') if dados.get('acao') == 'aplicar' else None
    codigos = [c for c in codigos if isinstance(c, str)][:2000] if isinstance(codigos, list) else []
    with closing(conectar()) as conn, conn:
        _preparar(conn)
        return conn.execute(
            'INSERT INTO rtc_atualizacoes (instante,usuario_id,nome,email,acao,situacao,fonte,dia,banco,codigos,'
            'verificado,empresa) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
            (time.time(), usuario['id'], usuario['nome'], usuario['email'], dados['acao'], situacao,
             _texto(dados.get('fonte')), _texto(dados.get('dia')),
             _texto(dados.get('banco')) if dados['acao'] == 'aplicar' else None,
             json.dumps(codigos), verificado,
             _texto(dados.get('empresa'), 120) if dados['acao'] == 'aplicar' else None)).lastrowid


def concluir(conectar, registro, situacao, destino=None):
    with closing(conectar()) as conn, conn:
        conn.execute('UPDATE rtc_atualizacoes SET situacao=?, destino=COALESCE(?,destino) WHERE id=?',
                     (situacao, destino, registro))


def listar(conectar, limite=50):
    with closing(conectar()) as conn, conn:
        _preparar(conn)
        linhas = conn.execute(
            'SELECT instante,nome,email,acao,situacao,fonte,dia,destino,banco,codigos,empresa FROM rtc_atualizacoes '
            'WHERE situacao<>? ORDER BY id DESC LIMIT ?', (RECUSADA, limite)).fetchall()
    return [dict(r, codigos=json.loads(r['codigos'])) for r in linhas]


def autor_da_base(conectar, fonte, verificado):
    """Usuário que baixou a versão em uso. None quando ela veio da atualização automática."""
    with closing(conectar()) as conn, conn:
        conn.execute(SCHEMA)
        linha = conn.execute(
            "SELECT nome,email FROM rtc_atualizacoes WHERE acao='sincronizar' AND fonte=? AND verificado=? "
            'ORDER BY id LIMIT 1', (fonte, verificado)).fetchone()
    return dict(linha) if linha else None
