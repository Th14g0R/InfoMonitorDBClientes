"""Registro de quem atualizou a cClassTrib, quando e em qual destino."""
import json
import time
from contextlib import closing

SCHEMA = """
CREATE TABLE IF NOT EXISTS rtc_atualizacoes (
  id INTEGER PRIMARY KEY AUTOINCREMENT, instante REAL NOT NULL,
  usuario_id INTEGER NOT NULL, nome TEXT NOT NULL, email TEXT NOT NULL,
  acao TEXT NOT NULL, situacao TEXT NOT NULL, fonte TEXT, dia TEXT,
  destino TEXT, banco TEXT, codigos TEXT NOT NULL, verificado REAL
)
"""
# Uma gravação interrompida fica como "iniciada" e continua visível para conferência.
INICIADA, CONCLUIDA, RECUSADA, INCERTA = 'iniciada', 'concluída', 'não gravada', 'não confirmada'


def _texto(valor, limite=512):
    return valor.strip()[:limite] if isinstance(valor, str) else None


def registrar(conectar, usuario, dados, situacao, verificado=None):
    codigos = dados.get('codigos') if dados.get('acao') == 'aplicar' else None
    codigos = [c for c in codigos if isinstance(c, str)][:2000] if isinstance(codigos, list) else []
    with closing(conectar()) as conn, conn:
        conn.execute(SCHEMA)
        return conn.execute(
            'INSERT INTO rtc_atualizacoes (instante,usuario_id,nome,email,acao,situacao,fonte,dia,banco,codigos,'
            'verificado) VALUES (?,?,?,?,?,?,?,?,?,?,?)',
            (time.time(), usuario['id'], usuario['nome'], usuario['email'], dados['acao'], situacao,
             _texto(dados.get('fonte')), _texto(dados.get('dia')),
             _texto(dados.get('banco')) if dados['acao'] == 'aplicar' else None,
             json.dumps(codigos), verificado)).lastrowid


def concluir(conectar, registro, situacao, destino=None):
    with closing(conectar()) as conn, conn:
        conn.execute('UPDATE rtc_atualizacoes SET situacao=?, destino=COALESCE(?,destino) WHERE id=?',
                     (situacao, destino, registro))


def listar(conectar, limite=50):
    with closing(conectar()) as conn, conn:
        conn.execute(SCHEMA)
        linhas = conn.execute(
            'SELECT instante,nome,email,acao,situacao,fonte,dia,destino,banco,codigos FROM rtc_atualizacoes '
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
