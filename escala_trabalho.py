"""Escala de Trabalho 5x2 do suporte: página, API do estado e feriados nacionais.

Os dados ficam em SQLite próprio (``escala_trabalho.db`` dentro de DATA_DIR):
- ``escala_estado``: estado atual (linha única) com o campo ``atualizado``;
- ``escala_historico``: as últimas ``HISTORICO_MAX`` versões salvas;
- ``feriados_cache``: respostas da BrasilAPI por ano, válidas por 30 dias.

Restaurar uma versão anterior (com o serviço parado ou em horário calmo):
    python escala_trabalho.py --listar
    python escala_trabalho.py --restaurar <id>
"""
import copy
import hmac
import json
import os
import re
import sqlite3
import logging
import unicodedata
import sys
import urllib.error
import urllib.request
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from unicodedata import normalize

from flask import abort, jsonify, make_response, render_template, request, session

DATA_DIR = os.path.abspath(os.getenv('DATA_DIR', '.'))
DB_ESCALA = os.path.join(DATA_DIR, 'escala_trabalho.db')
HISTORICO_MAX = 20
CACHE_FERIADOS_DIAS = 30
TAMANHO_MAX_ESTADO = 2 * 1024 * 1024
URL_BRASILAPI = 'https://brasilapi.com.br/api/feriados/v1/{ano}'

# Estado inicial do protótipo (formato v2). Usado quando ainda não há nada salvo.
ESTADO_PADRAO = {
    "v": 2, "inicio": "2026-12-19", "equipeInicio": "amarela", "semanas": 13,
    "semanaInicialSemFolga": True,
    "equipes": {
        "verde": {"nome": "Verde", "membros": ["Bruno", "Carol", "Davi", "Germano", "Wendel"], "sobreaviso": "Thiago"},
        "amarela": {"nome": "Amarela", "membros": ["Anndro", "Alisson", "Darkison", "Murilo", "Igor"], "sobreaviso": "Lili"},
    },
    "setores": [
        {"nome": "Supervisão", "pessoas": ["Thiago", "Lili"]},
        {"nome": "Comercial e Financeiro", "pessoas": ["Ana", "Eduardo"]},
        {"nome": "Desenvolvimento", "pessoas": ["Cristino", "Gabriel", "Armando"]},
    ],
    "usarNacionais": True, "local": {"uf": "CE", "municipio": "Fortaleza"},
    "feriados": [], "eventos": [], "ignorados": [], "folgas": {}, "sabados": {}, "atualizado": "",
}

_RE_DATA = re.compile(r'^\d{4}-\d{2}-\d{2}$')


def conectar(caminho=None):
    conn = sqlite3.connect(caminho or DB_ESCALA, timeout=15, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA journal_mode=WAL')
    conn.execute('''CREATE TABLE IF NOT EXISTS escala_estado (
        id INTEGER PRIMARY KEY CHECK (id = 1), dados TEXT NOT NULL, atualizado TEXT NOT NULL)''')
    conn.execute('''CREATE TABLE IF NOT EXISTS escala_historico (
        id INTEGER PRIMARY KEY AUTOINCREMENT, dados TEXT NOT NULL, atualizado TEXT NOT NULL,
        salvo_por TEXT NOT NULL DEFAULT '')''')
    conn.execute('''CREATE TABLE IF NOT EXISTS feriados_cache (
        ano INTEGER PRIMARY KEY, dados TEXT NOT NULL, obtido_em TEXT NOT NULL)''')
    return conn


def agora_iso():
    return datetime.now(timezone.utc).isoformat(timespec='microseconds')


def estado_padrao():
    return copy.deepcopy(ESTADO_PADRAO)


def ler_estado(caminho=None):
    with closing(conectar(caminho)) as conn:
        linha = conn.execute('SELECT dados FROM escala_estado WHERE id = 1').fetchone()
    return json.loads(linha['dados']) if linha else estado_padrao()


def folgas_semana(estado, referencia):
    """Mesmo rodízio de baseFolgas em static/escala.js, incluindo ajustes manuais."""
    segunda = referencia - timedelta(days=referencia.weekday())
    sabado = segunda + timedelta(days=5)
    rodada = rodada_sabado(estado, sabado)
    if not rodada:
        return {}
    semana, equipes, equipe = rodada
    pular = int(bool(estado.get("semanaInicialSemFolga")))
    dias = [[] for _ in range(5)]
    if equipe != "nenhuma" and semana >= pular:
        giro = sum(equipes[i % 2] == equipe for i in range(pular, semana))
        for indice, nome in enumerate(estado["equipes"][equipe]["membros"]):
            dias[(indice + giro) % 5].append(nome)
    ajustes = estado.get("folgas", {})
    resultado = {}
    for indice, nomes in enumerate(dias):
        dia = (segunda + timedelta(days=indice)).isoformat()
        resultado[dia] = ajustes.get(dia, nomes)
    return resultado


def rodada_sabado(estado, sabado):
    inicio = date.fromisoformat(estado["inicio"])
    primeiro = inicio + timedelta(days=(5 - inicio.weekday()) % 7)
    semana = (sabado - primeiro).days // 7
    if not 0 <= semana < estado["semanas"]:
        return None
    inicial = estado["equipeInicio"]
    outra = "verde" if inicial == "amarela" else "amarela"
    equipes = (inicial, outra)
    equipe = estado.get("sabados", {}).get(sabado.isoformat(), equipes[semana % 2])
    return semana, equipes, equipe


def resolvedor_funcionarios(conn):
    def chave(nome):
        return " ".join(unicodedata.normalize("NFC", nome).casefold().split())

    nomes = {}
    primeiros = {}
    for fid, nome in conn.execute("SELECT id, nome FROM funcionarios WHERE ativo = 1"):
        completo = chave(nome)
        if completo:
            nomes.setdefault(completo, []).append((fid, nome))
            primeiros.setdefault(completo.split()[0], []).append((fid, nome))

    def resolver(nome):
        busca = chave(nome)
        candidatos = nomes.get(busca, primeiros.get(busca, []))
        return candidatos[0] if len(candidatos) == 1 else None

    return resolver


def folgas_automaticas(conn, referencia):
    """Resolve nomes únicos e preserva os lançamentos manuais da semana."""
    try:
        dias = folgas_semana(ler_estado(), referencia)
    except (sqlite3.Error, OSError, ValueError, KeyError, TypeError):
        logging.exception("Erro ao consultar folgas da escala")
        return []
    if not dias:
        return []

    resolver = resolvedor_funcionarios(conn)
    manuais = conn.execute("""
        SELECT funcionario_id, data_inicio, data_fim FROM ausencias
        WHERE data_fim >= ? AND data_inicio <= ?
    """, (min(dias), max(dias))).fetchall()
    folgas = {}
    for dia, lista in dias.items():
        for nome in lista:
            pessoa = resolver(nome)
            if not pessoa:
                continue
            fid, completo = pessoa
            if not any(f == fid and inicio <= dia <= fim for f, inicio, fim in manuais):
                folgas[fid, dia] = (fid, completo, dia)
    return list(folgas.values())


def validar_estado(o):
    """Devolve a mensagem de erro, ou '' se o estado é aceitável."""
    if not isinstance(o, dict):
        return 'O estado deve ser um objeto JSON.'
    equipes = o.get('equipes')
    if not isinstance(equipes, dict):
        return 'Campo "equipes" ausente ou inválido.'
    for chave in ('verde', 'amarela'):
        eq = equipes.get(chave)
        if not isinstance(eq, dict) or not isinstance(eq.get('membros'), list):
            return f'equipes.{chave}.membros deve ser uma lista.'
        if not all(isinstance(n, str) for n in eq['membros']):
            return f'equipes.{chave}.membros deve conter apenas nomes.'
    inicio = o.get('inicio')
    if not isinstance(inicio, str) or not _RE_DATA.match(inicio):
        return 'Campo "inicio" deve estar no formato AAAA-MM-DD.'
    try:
        date.fromisoformat(inicio)
    except ValueError:
        return 'Campo "inicio" não é uma data válida.'
    semanas = o.get('semanas')
    if isinstance(semanas, bool) or not isinstance(semanas, int) or not 2 <= semanas <= 104:
        return 'Campo "semanas" deve ser um inteiro entre 2 e 104.'
    return _validar_estruturas(o)


EQUIPES = ('verde', 'amarela')
TIPOS_FERIADO = {'nacional', 'estadual', 'municipal', 'facultativo', 'outro', 'evento'}


def _data_ok(s):
    if not isinstance(s, str) or not _RE_DATA.match(s):
        return False
    try:
        date.fromisoformat(s)
    except ValueError:
        return False
    return True


def _textos(v):
    return isinstance(v, list) and all(isinstance(x, str) for x in v)


def _texto_opcional(d, chave):
    return d.get(chave) is None or isinstance(d.get(chave), str)


def _validar_estruturas(o):
    """Confere as estruturas que o calendário (static/escala.js) consome."""
    if o.get('equipeInicio') not in EQUIPES:
        return 'Campo "equipeInicio" deve ser "verde" ou "amarela".'
    for chave in EQUIPES:
        eq = o['equipes'][chave]
        if not eq['membros']:
            return f'A equipe {chave} precisa de pelo menos um membro.'
        if not _texto_opcional(eq, 'nome') or not _texto_opcional(eq, 'sobreaviso'):
            return f'equipes.{chave}: nome e sobreaviso devem ser texto.'
    for chave in ('semanaInicialSemFolga', 'usarNacionais'):
        if chave in o and not isinstance(o[chave], bool):
            return f'Campo "{chave}" deve ser verdadeiro ou falso.'
    setores = o.get('setores', [])
    if not isinstance(setores, list) or not all(
            isinstance(s, dict) and isinstance(s.get('nome'), str) and _textos(s.get('pessoas')) for s in setores):
        return 'Campo "setores" deve ser uma lista de {nome, pessoas[]}.'
    folgas = o.get('folgas', {})
    if not isinstance(folgas, dict) or not all(_data_ok(k) and _textos(v) for k, v in folgas.items()):
        return 'Campo "folgas" deve mapear datas AAAA-MM-DD para listas de nomes.'
    sabados = o.get('sabados', {})
    if not isinstance(sabados, dict) or not all(
            _data_ok(k) and v in EQUIPES + ('nenhuma',) for k, v in sabados.items()):
        return 'Campo "sabados" deve mapear datas para verde, amarela ou nenhuma.'
    feriados = o.get('feriados', [])
    if not isinstance(feriados, list) or not all(
            isinstance(f, dict) and _data_ok(f.get('data')) and isinstance(f.get('nome'), str)
            and f.get('tipo') in TIPOS_FERIADO and _texto_opcional(f, 'id')
            and _texto_opcional(f, 'uf') and _texto_opcional(f, 'municipio') for f in feriados):
        return 'Campo "feriados" contém item inválido (data, nome ou tipo).'
    eventos = o.get('eventos', [])
    if not isinstance(eventos, list) or not all(
            isinstance(e, dict) and _data_ok(e.get('data')) and isinstance(e.get('titulo'), str)
            and _texto_opcional(e, 'id') for e in eventos):
        return 'Campo "eventos" contém item inválido (data ou título).'
    if not _textos(o.get('ignorados', [])):
        return 'Campo "ignorados" deve ser uma lista de textos.'
    local = o.get('local', {})
    if not isinstance(local, dict) or not _texto_opcional(local, 'uf') or not _texto_opcional(local, 'municipio'):
        return 'Campo "local" deve ter uf e municipio em texto.'
    return ''


class ConflitoVersao(Exception):
    def __init__(self, atual):
        super().__init__('versão desatualizada')
        self.atual = atual


def gravar_estado(novo, usuario='', caminho=None):
    """Grava o estado de forma atômica. Levanta ConflitoVersao se a base do cliente está velha."""
    base = novo.get('atualizado') or ''
    with closing(conectar(caminho)) as conn:
        conn.execute('BEGIN IMMEDIATE')
        try:
            linha = conn.execute('SELECT atualizado FROM escala_estado WHERE id = 1').fetchone()
            if linha and base != linha['atualizado']:
                raise ConflitoVersao(linha['atualizado'])
            salvo = dict(novo)
            salvo['atualizado'] = agora_iso()
            dados = json.dumps(salvo, ensure_ascii=False)
            conn.execute('INSERT OR REPLACE INTO escala_estado (id, dados, atualizado) VALUES (1, ?, ?)',
                         (dados, salvo['atualizado']))
            conn.execute('INSERT INTO escala_historico (dados, atualizado, salvo_por) VALUES (?, ?, ?)',
                         (dados, salvo['atualizado'], usuario or ''))
            conn.execute('''DELETE FROM escala_historico WHERE id NOT IN (
                SELECT id FROM escala_historico ORDER BY id DESC LIMIT ?)''', (HISTORICO_MAX,))
            conn.execute('COMMIT')
        except BaseException:
            conn.execute('ROLLBACK')
            raise
    return salvo


def listar_historico(caminho=None):
    with closing(conectar(caminho)) as conn:
        return [dict(r) for r in conn.execute(
            'SELECT id, atualizado, salvo_por FROM escala_historico ORDER BY id DESC')]


def restaurar_versao(id_historico, caminho=None):
    """Torna atual a versão do histórico indicada (gera uma nova entrada no histórico)."""
    with closing(conectar(caminho)) as conn:
        linha = conn.execute('SELECT dados FROM escala_historico WHERE id = ?', (id_historico,)).fetchone()
        atual = conn.execute('SELECT atualizado FROM escala_estado WHERE id = 1').fetchone()
    if not linha:
        raise KeyError(id_historico)
    dados = json.loads(linha['dados'])
    dados['atualizado'] = atual['atualizado'] if atual else ''
    return gravar_estado(dados, usuario=f'restauracao:{id_historico}', caminho=caminho)


def _buscar_brasilapi(ano):
    req = urllib.request.Request(URL_BRASILAPI.format(ano=ano),
                                 headers={'User-Agent': 'InfoMonitor-Escala/1.0', 'Accept': 'application/json'})
    with urllib.request.urlopen(req, timeout=8) as resp:  # nosec B310 - URL fixa https
        dados = json.loads(resp.read().decode('utf-8'))
    if not isinstance(dados, list):
        raise ValueError('resposta inesperada da BrasilAPI')
    return dados


def feriados_do_ano(ano, caminho=None, buscar=None):
    """Lista de feriados do ano no formato da BrasilAPI, com cache de 30 dias.

    Devolve None se a BrasilAPI falhar e não houver cache algum.
    """
    buscar = buscar or _buscar_brasilapi
    with closing(conectar(caminho)) as conn:
        linha = conn.execute('SELECT dados, obtido_em FROM feriados_cache WHERE ano = ?', (ano,)).fetchone()
    if linha:
        obtido = datetime.fromisoformat(linha['obtido_em'])
        if datetime.now(timezone.utc) - obtido < timedelta(days=CACHE_FERIADOS_DIAS):
            return json.loads(linha['dados'])
    try:
        dados = buscar(ano)
    except (urllib.error.URLError, OSError, ValueError, TimeoutError):
        return json.loads(linha['dados']) if linha else None
    with closing(conectar(caminho)) as conn:
        conn.execute('INSERT OR REPLACE INTO feriados_cache (ano, dados, obtido_em) VALUES (?, ?, ?)',
                     (ano, json.dumps(dados, ensure_ascii=False), agora_iso()))
    return dados


def _sem_cache(resp):
    resp.headers['Cache-Control'] = 'no-store, private'
    resp.vary.add('Cookie')
    return resp


def fotos_colaboradores_escala(get_db):
    with closing(get_db()) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'funcionarios'").fetchone():
            return {}
        pessoas = conn.execute('SELECT nome, foto_url FROM funcionarios WHERE ativo = 1').fetchall()

    nomes = {}
    primeiros_nomes = {}
    for nome, foto in pessoas:
        chave = ' '.join(normalize('NFC', nome).casefold().split())
        if not chave:
            continue
        foto_local = foto if foto and re.fullmatch(r'/static/fotos/[^/\\?#]+', foto) else ''
        nomes.setdefault(chave, []).append(foto_local)
        primeiros_nomes.setdefault(chave.split()[0], []).append(foto_local)
    fotos = {nome: urls[0] for nome, urls in nomes.items() if len(urls) == 1 and urls[0]}
    fotos.update({nome: urls[0] for nome, urls in primeiros_nomes.items()
                  if nome not in nomes and len(urls) == 1 and urls[0]})
    return fotos


def configurar_escala(bp, tem_permissao, get_db):
    """Registra /escala, /api/escala e /api/feriados/<ano> no blueprint principal."""

    def pode_editar():
        return bool(session.get('logged_in')) and tem_permissao('perm_horarios')

    @bp.route('/escala', endpoint='escala')
    def pagina_escala():
        editor = pode_editar()
        resp = make_response(render_template('escala.html', modo_escala=True,
                                             pode_editar_escala=editor,
                                             fotos_escala={} if editor else fotos_colaboradores_escala(get_db),
                                             estado_padrao=estado_padrao()))
        return _sem_cache(resp)

    @bp.route('/api/escala', methods=['GET'], endpoint='api_escala')
    def api_escala_ler():
        return _sem_cache(jsonify(ler_estado()))

    # Endpoint separado: não entra nas páginas públicas, então anônimo recebe 401.
    @bp.route('/api/escala', methods=['PUT'], endpoint='api_escala_salvar')
    def api_escala_salvar():
        if not pode_editar():
            return jsonify(erro='Sem permissão para editar a escala.'), 403
        esperado = session.get('_csrf_token')
        recebido = request.headers.get('X-CSRF-Token') or ''
        if not esperado or not hmac.compare_digest(esperado.encode(), recebido.encode()):
            return jsonify(erro='Requisição inválida. Recarregue a página e tente novamente.'), 400
        if (request.content_length or 0) > TAMANHO_MAX_ESTADO:
            return jsonify(erro='Estado grande demais.'), 413
        novo = request.get_json(silent=True)
        erro = validar_estado(novo)
        if erro:
            return jsonify(erro=erro), 400
        try:
            salvo = gravar_estado(novo, usuario=session.get('user_nome') or '')
        except ConflitoVersao as c:
            return jsonify(erro='Outra pessoa salvou antes, recarregue.', atualizado=c.atual), 409
        return _sem_cache(jsonify(salvo))

    @bp.route('/api/feriados/<int:ano>', endpoint='api_feriados')
    def api_feriados(ano):
        if not 1900 <= ano <= 2199:
            abort(404)
        dados = feriados_do_ano(ano)
        if dados is None:
            return jsonify(erro='BrasilAPI indisponível e sem cache para este ano.'), 502
        return jsonify(dados)


def _cli(argv):
    if len(argv) >= 1 and argv[0] == '--listar':
        for h in listar_historico():
            print(f"{h['id']:>5}  {h['atualizado']}  {h['salvo_por']}")
        return 0
    if len(argv) >= 2 and argv[0] == '--restaurar':
        salvo = restaurar_versao(int(argv[1]))
        print('Restaurada a versão', argv[1], '- atualizado', salvo['atualizado'])
        return 0
    print(__doc__)
    return 1


if __name__ == '__main__':
    sys.exit(_cli(sys.argv[1:]))
