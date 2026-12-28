import re
import sqlite3
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path

EQUIPES = ('Amarela', 'Verde', 'Estágio', 'Sem Equipe')
TIPOS_SABADO = {
    'nenhum': 'Nenhum — não trabalha aos sábados',
    'rodizio': 'Rodízio Normal (4h no Sábado)',
    'apoio': 'Apoio Fixo Dev/Com/Fin (8h-12h)',
    'sobreaviso': 'Sobreaviso da Equipe',
}
FAIXAS_SABADO = ('07:30 - 11:30', '08:00 - 12:00', '09:00 - 13:00',
                 '10:00 - 14:00', '13:00 - 17:00', '14:00 - 18:00', 'Sobreaviso')


def preservar_banco_antes_migracao(caminho):
    origem = Path(caminho).resolve()
    if not origem.exists():
        return
    with closing(sqlite3.connect(origem.as_uri() + '?mode=ro', uri=True)) as conn:
        colunas = {row[1] for row in conn.execute('PRAGMA table_info(funcionarios)')}
        if colunas and 'nao_trabalha_sabado' not in colunas:
            pasta = origem.parent / 'backups'
            pasta.mkdir(exist_ok=True)
            destino = pasta / f'sistema-antes-ajustes-horarios-{datetime.now():%Y%m%d-%H%M%S-%f}.db'
            with closing(sqlite3.connect(destino)) as backup:
                conn.backup(backup)


def migrar_horarios(conn):
    conn.execute('''CREATE TABLE IF NOT EXISTS substituicoes_periodo (
        id INTEGER PRIMARY KEY, titular_id INTEGER NOT NULL, substituto_id INTEGER NOT NULL,
        data_inicio TEXT NOT NULL, data_fim TEXT NOT NULL, motivo TEXT NOT NULL,
        registrado_por INTEGER NOT NULL, cargo_id INTEGER,
        manha_inicio TEXT NOT NULL, manha_fim TEXT NOT NULL,
        tarde_inicio TEXT NOT NULL, tarde_fim TEXT NOT NULL
    )''')
    colunas = {row[1] for row in conn.execute('PRAGMA table_info(funcionarios)')}
    if 'nao_trabalha_sabado' not in colunas:
        conn.execute('ALTER TABLE funcionarios ADD COLUMN nao_trabalha_sabado INTEGER NOT NULL DEFAULT 0')
    if 'prioridade' not in colunas:
        conn.execute("ALTER TABLE funcionarios ADD COLUMN prioridade TEXT DEFAULT 'P1'")
    if 'participa_sobreaviso_domingo' not in colunas:
        conn.execute('ALTER TABLE funcionarios ADD COLUMN participa_sobreaviso_domingo INTEGER NOT NULL DEFAULT 0')
    colunas = {row[1] for row in conn.execute('PRAGMA table_info(trocas_sabado)')}
    for nome, tipo in (('detalhes', 'TEXT'), ('aplicada', 'INTEGER NOT NULL DEFAULT 0'),
                       ('registrado_por', 'INTEGER')):
        if nome not in colunas and nome.isidentifier():
            conn.execute(f'ALTER TABLE trocas_sabado ADD COLUMN {nome} {tipo}')
    conn.execute('''CREATE TABLE IF NOT EXISTS jornadas_dia (
        data TEXT NOT NULL, funcionario_id INTEGER NOT NULL,
        manha_inicio TEXT NOT NULL, manha_fim TEXT NOT NULL,
        tarde_inicio TEXT NOT NULL DEFAULT '', tarde_fim TEXT NOT NULL DEFAULT '',
        PRIMARY KEY (data, funcionario_id)
    )''')
    # Ajuste temporário individual de jornada (dias úteis), separado de jornadas_dia
    # para que remover um ajuste nunca apague uma troca.
    conn.execute('''CREATE TABLE IF NOT EXISTS ajustes_jornada (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        funcionario_id INTEGER NOT NULL,
        data_inicio TEXT NOT NULL, data_fim TEXT NOT NULL,
        manha_inicio TEXT NOT NULL, manha_fim TEXT NOT NULL,
        tarde_inicio TEXT NOT NULL DEFAULT '', tarde_fim TEXT NOT NULL DEFAULT '',
        motivo TEXT NOT NULL, registrado_por INTEGER,
        criado_em TEXT DEFAULT CURRENT_TIMESTAMP
    )''')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_ajustes_jornada_func ON ajustes_jornada(funcionario_id, data_inicio, data_fim)')
    conn.execute('''CREATE TABLE IF NOT EXISTS escala_domingo (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        data_domingo TEXT NOT NULL,
        funcionario_id INTEGER NOT NULL,
        horario TEXT NOT NULL DEFAULT 'Sobreaviso TEF',
        observacao TEXT DEFAULT '',
        registrado_por INTEGER,
        criado_em TEXT DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (funcionario_id) REFERENCES funcionarios(id)
    )''')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_escala_domingo_data ON escala_domingo(data_domingo)')
    conn.execute('''INSERT INTO jornadas
        (descricao, tipo, manha_inicio, manha_fim, almoco_inicio, almoco_fim, tarde_inicio, tarde_fim)
        SELECT '08:00 às 12:00 (Meio período)', 'Semana', '08:00', '12:00', '', '', '', ''
        WHERE NOT EXISTS (SELECT 1 FROM jornadas WHERE tipo = 'Semana'
            AND manha_inicio = '08:00' AND manha_fim = '12:00'
            AND COALESCE(tarde_inicio, '') = '' AND COALESCE(tarde_fim, '') = '')''')
    tabelas = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    if 'eventos' in tabelas:
        colunas_eventos = {row[1] for row in conn.execute('PRAGMA table_info(eventos)').fetchall()}
        if 'tipo' not in colunas_eventos:
            conn.execute("ALTER TABLE eventos ADD COLUMN tipo TEXT NOT NULL DEFAULT 'comum'")


def validar_data(valor):
    if not isinstance(valor, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', valor):
        raise ValueError('Informe uma data válida.')
    return date.fromisoformat(valor)


def jornada_no_dia(conn, funcionario_id, data):
    if validar_data(data).weekday() < 5:
        substituicao = conn.execute('''SELECT manha_inicio, manha_fim, tarde_inicio, tarde_fim
            FROM substituicoes_periodo WHERE substituto_id = ? AND ? BETWEEN data_inicio AND data_fim''',
            (funcionario_id, data)).fetchone()
        if substituicao:
            return tuple(substituicao)
    ajuste = conn.execute('''SELECT manha_inicio, manha_fim, tarde_inicio, tarde_fim
        FROM jornadas_dia WHERE data = ? AND funcionario_id = ?''', (data, funcionario_id)).fetchone()
    if ajuste:
        return tuple(ajuste)
    if validar_data(data).weekday() < 5:
        temporario = ajuste_temporario_no_dia(conn, funcionario_id, data)
        if temporario:
            return temporario
    padrao = conn.execute('''SELECT j.manha_inicio, j.manha_fim, j.tarde_inicio, j.tarde_fim
        FROM funcionarios f JOIN jornadas j ON j.id = f.jornada_id
        WHERE f.id = ? AND j.tipo = 'Semana' ''', (funcionario_id,)).fetchone()
    if not padrao:
        raise ValueError('Os dois funcionários precisam ter uma jornada da semana cadastrada.')
    return tuple(valor or '' for valor in padrao)


def descrever_jornada(horarios):
    faixas = [f'{horarios[i]} - {horarios[i + 1]}' for i in (0, 2) if horarios[i] and horarios[i + 1]]
    return ' / '.join(faixas) or 'Folga'


def registrar_historico(conn, data, titular, substituto, motivo, detalhes, autor):
    conn.execute('''INSERT INTO trocas_sabado
        (data_sabado, funcionario_substituido_id, funcionario_substituto_id,
         motivo, detalhes, aplicada, registrado_por) VALUES (?, ?, ?, ?, ?, 1, ?)''',
        (data, titular, substituto, motivo, detalhes, autor))


def validar_participante_sabado(conn, funcionario_id):
    pessoa = conn.execute('SELECT ativo, nao_trabalha_sabado FROM funcionarios WHERE id = ?', (funcionario_id,)).fetchone()
    if not pessoa or not pessoa[0] or pessoa[1]:
        raise ValueError('Selecione um funcionário ativo que trabalhe aos sábados.')


def ajustar_escala(conn, escala_id, funcionario_id, horario, observacao, autor):
    item = conn.execute('SELECT data_sabado, funcionario_id, horario, observacao FROM escala_sabado WHERE id = ?', (escala_id,)).fetchone()
    if not item:
        raise ValueError('Item da escala não encontrado.')
    funcionario_id = funcionario_id if funcionario_id is not None else item[1]
    observacao = item[3] if observacao is None else observacao
    validar_participante_sabado(conn, funcionario_id)
    if horario not in FAIXAS_SABADO or len(observacao or '') > 500:
        raise ValueError('Horário ou observação inválidos.')
    if (funcionario_id, horario, observacao) != (item[1], item[2], item[3]):
        conn.execute('UPDATE escala_sabado SET funcionario_id=?, horario=?, observacao=? WHERE id=?',
                     (funcionario_id, horario, observacao, escala_id))
        registrar_historico(conn, item[0], item[1], funcionario_id, observacao,
                           f'Ajuste de escala: {item[2]} → {horario}', autor)
    return item[0]


def aplicar_troca(conn, data, titular, substituto, motivo, autor):
    dia = validar_data(data)
    if titular == substituto:
        raise ValueError('Selecione dois funcionários diferentes.')
    pessoas = {row[0]: row for row in conn.execute(
        'SELECT id, nome, nao_trabalha_sabado FROM funcionarios WHERE id IN (?, ?) AND ativo = 1',
        (titular, substituto))}
    if len(pessoas) != 2:
        raise ValueError('Selecione dois funcionários ativos.')
    if dia.weekday() == 6:
        raise ValueError('Não há jornada cadastrada para domingo.')
    automatico = None
    if dia.weekday() == 5 and conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='modelo_sabado'").fetchone():
        import sabado_5x2
        automatico = sabado_5x2.montar(conn, data)
    if automatico:
        turnos = automatico["turnos"]
        a, b = str(titular), str(substituto)
        if a not in turnos or b not in turnos:
            raise ValueError("Selecione duas pessoas da equipe escalada neste sábado.")
        anteriores = {fid: " / ".join(f"{ini} - {fim}" for ini, fim in sabado_5x2.intervalos(automatico, fid))
                      for fid in (titular, substituto)}
        turnos[a], turnos[b] = turnos[b], turnos[a]
        sabado_5x2.salvar(conn, data, turnos)
    elif dia.weekday() == 5:
        turnos = {pessoa: [row[0] for row in conn.execute(
            'SELECT horario FROM escala_sabado WHERE data_sabado = ? AND funcionario_id = ? ORDER BY horario',
            (data, pessoa))] for pessoa in (titular, substituto)}
        if not turnos[titular]:
            raise ValueError('O primeiro funcionário não está escalado nesse sábado.')
        if pessoas[substituto][2] or (turnos[substituto] and pessoas[titular][2]):
            raise ValueError('Funcionário com sábado "Nenhum" não pode receber um turno de sábado.')
        anteriores = {pessoa: ' / '.join(turnos[pessoa]) or 'Folga' for pessoa in turnos}
        conn.execute('''UPDATE escala_sabado
            SET funcionario_id = CASE funcionario_id WHEN ? THEN ? ELSE ? END
            WHERE data_sabado = ? AND funcionario_id IN (?, ?)''',
            (titular, substituto, titular, data, titular, substituto))
    else:
        if conn.execute('''SELECT 1 FROM substituicoes_periodo
            WHERE ? BETWEEN data_inicio AND data_fim AND substituto_id IN (?, ?)''',
            (data, titular, substituto)).fetchone():
            raise ValueError('Há substituição por período nesta data; remova-a antes de trocar jornadas.')
        com_ajuste = conn.execute('''SELECT f.nome FROM ajustes_jornada a JOIN funcionarios f ON f.id = a.funcionario_id
            WHERE ? BETWEEN a.data_inicio AND a.data_fim AND a.funcionario_id IN (?, ?) ORDER BY f.nome''',
            (data, titular, substituto)).fetchall()
        if com_ajuste:
            raise ValueError(f"{', '.join(r[0] for r in com_ajuste)} tem ajuste temporário de jornada nesta data; "
                             'remova o ajuste antes de trocar jornadas.')
        horarios = {pessoa: jornada_no_dia(conn, pessoa, data) for pessoa in pessoas}
        anteriores = {pessoa: descrever_jornada(horarios[pessoa]) for pessoa in pessoas}
        for pessoa, outro in ((titular, substituto), (substituto, titular)):
            conn.execute('''INSERT INTO jornadas_dia
                (data, funcionario_id, manha_inicio, manha_fim, tarde_inicio, tarde_fim)
                VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(data, funcionario_id) DO UPDATE SET
                manha_inicio=excluded.manha_inicio, manha_fim=excluded.manha_fim,
                tarde_inicio=excluded.tarde_inicio, tarde_fim=excluded.tarde_fim''',
                (data, pessoa, *horarios[outro]))
    detalhes = '; '.join(f'{pessoas[pessoa][1]}: {anteriores[pessoa]} → {anteriores[outro]}'
                         for pessoa, outro in ((titular, substituto), (substituto, titular)))
    registrar_historico(conn, data, titular, substituto, motivo, detalhes, autor)


def registrar_substituicao(conn, titular, substituto, inicio, fim, motivo, autor):
    if validar_data(inicio) > validar_data(fim):
        raise ValueError('A data final deve ser igual ou posterior à inicial.')
    if titular == substituto:
        raise ValueError('Selecione dois funcionários diferentes.')
    if not motivo or len(motivo) > 500:
        raise ValueError('Informe um motivo de até 500 caracteres.')
    pessoas = conn.execute('SELECT id FROM funcionarios WHERE id IN (?, ?) AND ativo = 1',
                          (titular, substituto)).fetchall()
    if len(pessoas) != 2:
        raise ValueError('Selecione dois funcionários ativos.')
    if conn.execute('''SELECT 1 FROM substituicoes_periodo
        WHERE data_inicio <= ? AND data_fim >= ?
        AND (titular_id IN (?, ?) OR substituto_id IN (?, ?))''',
        (fim, inicio, titular, substituto, titular, substituto)).fetchone():
        raise ValueError('Um dos funcionários já participa de substituição neste período.')
    if conn.execute('''SELECT 1 FROM jornadas_dia WHERE funcionario_id = ? AND data BETWEEN ? AND ?
        AND strftime('%w', data) BETWEEN '1' AND '5' ''', (substituto, inicio, fim)).fetchone():
        raise ValueError('O substituto possui ajustes de jornada neste período.')
    temporario = conn.execute('''SELECT a.data_inicio, a.data_fim, f.nome FROM ajustes_jornada a
        JOIN funcionarios f ON f.id = a.funcionario_id
        WHERE a.funcionario_id IN (?, ?) AND a.data_inicio <= ? AND a.data_fim >= ?
        ORDER BY a.data_inicio LIMIT 1''', (titular, substituto, fim, inicio)).fetchone()
    if temporario:
        raise ValueError(f'{temporario[2]} tem ajuste temporário de jornada de {_br(temporario[0])} a '
                         f'{_br(temporario[1])}; remova o ajuste antes de cadastrar a substituição.')
    jornada = conn.execute('''SELECT f.cargo_id, j.manha_inicio, j.manha_fim,
        COALESCE(j.tarde_inicio, ''), COALESCE(j.tarde_fim, '')
        FROM funcionarios f JOIN jornadas j ON j.id = f.jornada_id
        WHERE f.id = ? AND j.tipo = 'Semana' ''', (titular,)).fetchone()
    if not jornada:
        raise ValueError('O titular precisa ter jornada da semana cadastrada.')
    conn.execute('''INSERT INTO substituicoes_periodo (titular_id, substituto_id, data_inicio,
        data_fim, motivo, registrado_por, cargo_id, manha_inicio, manha_fim, tarde_inicio, tarde_fim)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
        (titular, substituto, inicio, fim, motivo, autor, *jornada))


AJUSTE_MAX_DIAS = 366
_HORA = re.compile(r'([01]\d|2[0-3]):[0-5]\d')


def _br(iso):
    return f'{iso[8:10]}/{iso[5:7]}/{iso[:4]}'


def ajuste_temporario_no_dia(conn, funcionario_id, data):
    """Jornada do ajuste temporário vigente na data (dia útil), ou None."""
    linha = conn.execute('''SELECT manha_inicio, manha_fim, tarde_inicio, tarde_fim FROM ajustes_jornada
        WHERE funcionario_id = ? AND ? BETWEEN data_inicio AND data_fim
        ORDER BY id DESC LIMIT 1''', (funcionario_id, data)).fetchone()
    return tuple(v or '' for v in linha) if linha else None


def jornada_usual(conn, funcionario_id):
    """Quatro limites da jornada da semana cadastrada: entrada, almoço início, almoço fim, saída."""
    linha = conn.execute('''SELECT j.manha_inicio, j.manha_fim, j.tarde_inicio, j.tarde_fim
        FROM funcionarios f JOIN jornadas j ON j.id = f.jornada_id
        WHERE f.id = ? AND j.tipo = 'Semana' ''', (funcionario_id,)).fetchone()
    if not linha:
        return None
    m_in, m_fim, t_in, t_fim = (v or '' for v in linha)
    if t_in and t_fim:
        return {'entrada': m_in, 'almoco_inicio': m_fim, 'almoco_fim': t_in, 'saida': t_fim}
    return {'entrada': m_in, 'almoco_inicio': '', 'almoco_fim': '', 'saida': m_fim}


def _dias_uteis(inicio, fim):
    # Para no último dia sem somar além dele (evita OverflowError em 9999-12-31).
    dias = []
    for deslocamento in range((fim - inicio).days + 1):
        dia = inicio + timedelta(days=deslocamento)
        if dia.weekday() < 5:
            dias.append(dia.isoformat())
    return dias


def registrar_ajuste_jornada(conn, funcionario_id, inicio, fim, entrada, saida,
                             almoco_inicio, almoco_fim, motivo, autor):
    """Grava um ajuste temporário (segunda a sexta do intervalo inclusivo). Nunca sobrescreve:
    conflitos com outro ajuste, troca (jornadas_dia) ou substituição por período geram ValueError.
    Devolve (id, dias_uteis, dias_com_ausencia)."""
    try:
        d_in, d_fim = validar_data(inicio), validar_data(fim)
    except ValueError:
        raise ValueError('Informe datas de início e fim válidas.')
    if d_in > d_fim:
        raise ValueError('A data final deve ser igual ou posterior à inicial.')
    if (d_fim - d_in).days + 1 > AJUSTE_MAX_DIAS:
        raise ValueError(f'O ajuste pode ter no máximo {AJUSTE_MAX_DIAS} dias.')
    dias = _dias_uteis(d_in, d_fim)
    if not dias:
        raise ValueError('O período não tem dias úteis. Sábados e domingos seguem as escalas próprias.')
    motivo = (motivo or '').strip()
    if not motivo or len(motivo) > 500:
        raise ValueError('Informe um motivo de até 500 caracteres.')
    entrada, saida = (entrada or '').strip(), (saida or '').strip()
    almoco_inicio, almoco_fim = (almoco_inicio or '').strip(), (almoco_fim or '').strip()
    for valor in (entrada, saida, almoco_inicio, almoco_fim):
        if valor and not _HORA.fullmatch(valor):
            raise ValueError('Informe horários no formato HH:MM.')
    if not entrada or not saida:
        raise ValueError('Informe os horários de entrada e saída.')
    if entrada >= saida:
        raise ValueError('A entrada deve ser anterior à saída.')
    if bool(almoco_inicio) != bool(almoco_fim):
        raise ValueError('Informe o início e o fim do almoço, ou deixe os dois em branco.')
    if almoco_inicio and not (entrada < almoco_inicio < almoco_fim < saida):
        raise ValueError('O almoço deve começar depois da entrada e terminar antes da saída.')
    pessoa = conn.execute('SELECT nome, ativo FROM funcionarios WHERE id = ?', (funcionario_id,)).fetchone()
    if not pessoa or not pessoa[1]:
        raise ValueError('Selecione um funcionário ativo.')
    nome = pessoa[0]

    outro = conn.execute('''SELECT data_inicio, data_fim FROM ajustes_jornada
        WHERE funcionario_id = ? AND data_inicio <= ? AND data_fim >= ? ORDER BY data_inicio LIMIT 1''',
        (funcionario_id, fim, inicio)).fetchone()
    if outro:
        raise ValueError(f'{nome} já tem ajuste temporário de {_br(outro[0])} a {_br(outro[1])}. '
                         'Remova-o ou escolha outro período.')
    troca = conn.execute(f'''SELECT data FROM jornadas_dia WHERE funcionario_id = ?
        AND data IN ({','.join('?' * len(dias))}) ORDER BY data LIMIT 1''', (funcionario_id, *dias)).fetchone()
    if troca:
        raise ValueError(f'{nome} tem troca de jornada registrada em {_br(troca[0])}. '
                         'Ajuste o período para não incluir esse dia.')
    subst = conn.execute('''SELECT data_inicio, data_fim, CASE WHEN titular_id = ? THEN 'titular' ELSE 'substituto' END
        FROM substituicoes_periodo WHERE (titular_id = ? OR substituto_id = ?)
        AND data_inicio <= ? AND data_fim >= ? ORDER BY data_inicio LIMIT 1''',
        (funcionario_id, funcionario_id, funcionario_id, fim, inicio)).fetchone()
    if subst:
        raise ValueError(f'{nome} participa como {subst[2]} de uma substituição de {_br(subst[0])} a '
                         f'{_br(subst[1])}. Remova a substituição ou escolha outro período.')

    if almoco_inicio:
        horarios = (entrada, almoco_inicio, almoco_fim, saida)
    else:
        horarios = (entrada, saida, '', '')
    ajuste_id = conn.execute('''INSERT INTO ajustes_jornada (funcionario_id, data_inicio, data_fim,
        manha_inicio, manha_fim, tarde_inicio, tarde_fim, motivo, registrado_por)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)''', (funcionario_id, inicio, fim, *horarios, motivo, autor)).lastrowid
    ausencias = conn.execute('''SELECT data_inicio, data_fim FROM ausencias
        WHERE funcionario_id = ? AND data_inicio <= ? AND data_fim >= ?''', (funcionario_id, fim, inicio)).fetchall()
    com_ausencia = [d for d in dias if any(a[0] <= d <= a[1] for a in ausencias)]
    return ajuste_id, dias, com_ausencia


def remover_ajuste_jornada(conn, ajuste_id):
    """Remove só a linha do ajuste (trocas em jornadas_dia ficam intactas)."""
    linha = conn.execute('''SELECT a.id, a.funcionario_id, f.nome, a.data_inicio, a.data_fim, a.manha_inicio,
        a.manha_fim, a.tarde_inicio, a.tarde_fim, a.motivo FROM ajustes_jornada a
        LEFT JOIN funcionarios f ON f.id = a.funcionario_id WHERE a.id = ?''', (ajuste_id,)).fetchone()
    if not linha:
        return None
    conn.execute('DELETE FROM ajustes_jornada WHERE id = ?', (ajuste_id,))
    chaves = ('id', 'funcionario_id', 'nome', 'data_inicio', 'data_fim', 'manha_inicio',
              'manha_fim', 'tarde_inicio', 'tarde_fim', 'motivo')
    return dict(zip(chaves, tuple(linha)))


def intervalos_cobertura(conn, data):
    dia = validar_data(data)
    pessoas = conn.execute('''SELECT f.id, f.nome, f.foto_url FROM funcionarios f
        LEFT JOIN substituicoes_periodo s ON s.substituto_id = f.id
            AND ? BETWEEN s.data_inicio AND s.data_fim AND ? < 5
        LEFT JOIN cargos c ON c.id = CASE WHEN s.id IS NOT NULL THEN s.cargo_id ELSE f.cargo_id END
        WHERE f.ativo = 1 AND (c.nome LIKE '%Suporte%' OR
            CASE WHEN s.id IS NOT NULL THEN s.cargo_id ELSE f.cargo_id END IS NULL)''',
        (data, dia.weekday())).fetchall()
    tabelas = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    sabado = None
    if dia.weekday() == 5 and "modelo_sabado" in tabelas:
        import sabado_5x2
        sabado = sabado_5x2.montar(conn, data)
        if sabado:
            pessoas = conn.execute("SELECT id, nome, foto_url FROM funcionarios WHERE ativo=1").fetchall()
            pessoas = [p for p in pessoas if str(p[0]) in sabado["turnos"]]

    def intervalos_sabado(pessoa):
        if sabado:
            return sabado_5x2.intervalos(sabado, pessoa)
        turnos = conn.execute(
            'SELECT horario FROM escala_sabado WHERE funcionario_id = ? AND data_sabado = ?', (pessoa, data))
        return [m.groups() for (horario,) in turnos
                if (m := re.fullmatch(r'(\d{2}:\d{2})\s*-\s*(\d{2}:\d{2})', horario or ''))]

    feriado_evento = None
    if 'eventos' in tabelas:
        colunas_ev = {r[1] for r in conn.execute('PRAGMA table_info(eventos)').fetchall()}
        if 'tipo' in colunas_ev:
            feriado_evento = conn.execute('''SELECT id, tipo, hora_inicio, hora_fim FROM eventos
                WHERE data_evento = ? AND tipo IN ('feriado_sem_expediente', 'feriado_escala_reduzida')
                ORDER BY CASE WHEN tipo = 'feriado_escala_reduzida' THEN 1 ELSE 2 END, id DESC LIMIT 1''',
                (data,)).fetchone()

    resultado = []
    if feriado_evento and feriado_evento[1] == 'feriado_sem_expediente':
        for pessoa, nome, foto in pessoas:
            resultado.append((pessoa, nome, foto, []))
        return resultado

    if feriado_evento and feriado_evento[1] == 'feriado_escala_reduzida':
        ev_id, _, ev_inicio, ev_fim = feriado_evento
        participantes = {r[0] for r in conn.execute(
            'SELECT funcionario_id FROM evento_participantes WHERE evento_id = ? AND funcionario_id IS NOT NULL',
            (ev_id,)).fetchall()}
        ids_pessoas = {p[0] for p in pessoas}
        if participantes:
            interrogs = ','.join('?' * len(participantes))
            extras = conn.execute(f'''SELECT id, nome, foto_url FROM funcionarios
                WHERE id IN ({interrogs}) AND ativo = 1''', tuple(participantes)).fetchall()
            for extra in extras:
                if extra[0] not in ids_pessoas:
                    pessoas.append(extra)
                    ids_pessoas.add(extra[0])

        for pessoa, nome, foto in pessoas:
            if pessoa in participantes:
                if ev_inicio and ev_fim:
                    intervalos = [(ev_inicio, ev_fim)]
                elif dia.weekday() == 5:
                    intervalos = intervalos_sabado(pessoa)
                elif dia.weekday() == 6:
                    intervalos = []
                else:
                    try:
                        horarios = jornada_no_dia(conn, pessoa, data)
                        intervalos = [(horarios[i], horarios[i + 1]) for i in (0, 2) if horarios[i] and horarios[i + 1]]
                    except ValueError:
                        intervalos = []
            else:
                intervalos = []
            resultado.append((pessoa, nome, foto, intervalos))
        return resultado

    for pessoa, nome, foto in pessoas:
        if dia.weekday() == 6:
            intervalos = []
        elif dia.weekday() == 5:
            intervalos = intervalos_sabado(pessoa)
        else:
            try:
                horarios = jornada_no_dia(conn, pessoa, data)
            except ValueError:
                continue
            intervalos = [(horarios[i], horarios[i + 1]) for i in (0, 2) if horarios[i] and horarios[i + 1]]
        resultado.append((pessoa, nome, foto, intervalos))
    return resultado


def obter_proximo_domingo(data_base=None):
    if isinstance(data_base, str) and data_base:
        hoje = validar_data(data_base)
    elif isinstance(data_base, date):
        hoje = data_base
    else:
        hoje = date.today()
    # No Python: segunda=0 ... sábado=5, domingo=6
    dias_ate_domingo = (6 - hoje.weekday()) % 7
    proximo = hoje + timedelta(days=dias_ate_domingo)
    return proximo.isoformat()


def gerar_rodizio_domingo(conn, data_inicio, qtd_domingos=1, autor=None):
    dt_inicio = validar_data(data_inicio)
    if dt_inicio.weekday() != 6:
        raise ValueError(f"A data {dt_inicio.strftime('%d/%m/%Y')} não é um domingo.")
    try:
        qtd_domingos = max(1, min(int(qtd_domingos), 52))
    except (TypeError, ValueError):
        qtd_domingos = 1

    candidatos = conn.execute("""
        SELECT f.id, f.nome
        FROM funcionarios f
        WHERE f.ativo = 1 AND f.participa_sobreaviso_domingo = 1
        ORDER BY f.prioridade ASC, f.nome ASC
    """).fetchall()

    if not candidatos:
        raise ValueError("Nenhum funcionário ativo está marcado para participar do Sobreaviso aos Domingos.")

    cand_ids = [c[0] for c in candidatos]
    total_gerados = 0

    for i in range(qtd_domingos):
        dt_domingo = dt_inicio + timedelta(days=7 * i)
        data_str = dt_domingo.isoformat()

        # Descobre quem foi o último escalado antes desta data
        ultimo_row = conn.execute("""
            SELECT funcionario_id FROM escala_domingo
            WHERE data_domingo < ?
            ORDER BY data_domingo DESC, id DESC LIMIT 1
        """, (data_str,)).fetchone()

        if ultimo_row and ultimo_row[0] in cand_ids:
            idx_inicio = (cand_ids.index(ultimo_row[0]) + 1) % len(cand_ids)
        else:
            idx_inicio = 0

        # Escolhe o primeiro candidato da rotação que não possua ausência cadastrada nesta data
        escolhido_id = None
        for offset in range(len(cand_ids)):
            tentativa_id = cand_ids[(idx_inicio + offset) % len(cand_ids)]
            esta_ausente = conn.execute("""
                SELECT 1 FROM ausencias
                WHERE funcionario_id = ? AND ? BETWEEN data_inicio AND data_fim
            """, (tentativa_id, data_str)).fetchone()
            if not esta_ausente:
                escolhido_id = tentativa_id
                break

        if not escolhido_id:
            # Se todos estiverem ausentes, mantém a ordem da vez
            escolhido_id = cand_ids[idx_inicio]

        existe = conn.execute("SELECT id FROM escala_domingo WHERE data_domingo = ?", (data_str,)).fetchone()
        if existe:
            conn.execute("""
                UPDATE escala_domingo
                SET funcionario_id = ?, horario = 'Sobreaviso TEF', observacao = 'Sobreaviso TEF (Rodízio)', registrado_por = ?
                WHERE id = ?
            """, (escolhido_id, autor, existe[0]))
        else:
            conn.execute("""
                INSERT INTO escala_domingo (data_domingo, funcionario_id, horario, observacao, registrado_por)
                VALUES (?, ?, 'Sobreaviso TEF', 'Sobreaviso TEF (Rodízio)', ?)
            """, (data_str, escolhido_id, autor))
        total_gerados += 1

    return total_gerados

