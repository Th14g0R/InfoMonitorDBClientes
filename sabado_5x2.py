"""Escala de sábado derivada do rodízio, sem modificar a escala de quatro horas."""
import json
from datetime import date

import escala_trabalho

TURNOS = {
    "cedo_11": ("07:30", "17:30", "11:00", "13:00"),
    "cedo_12": ("07:30", "17:30", "12:00", "14:00"),
    "cedo_13": ("07:30", "17:30", "13:00", "15:00"),
    "11": ("08:00", "18:00", "11:00", "13:00"),
    "12": ("08:00", "18:00", "12:00", "14:00"),
    "13": ("08:00", "18:00", "13:00", "15:00"),
}


def criar_tabela(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS modelo_sabado (
        chave TEXT PRIMARY KEY, modelo TEXT NOT NULL, turnos TEXT NOT NULL DEFAULT '{}'
    )""")


def modelo(conn, chave):
    linha = conn.execute("SELECT modelo FROM modelo_sabado WHERE chave=?", (chave,)).fetchone()
    return linha[0] if linha else None


def definir_modelo(conn, chave, valor):
    if valor not in ("4h", "5x2"):
        raise ValueError("Modelo inválido.")
    conn.execute("""INSERT INTO modelo_sabado(chave, modelo) VALUES (?, ?)
        ON CONFLICT(chave) DO UPDATE SET modelo=excluded.modelo""", (chave, valor))


def montar(conn, data):
    if not data or modelo(conn, "geral") == "4h":
        return None
    try:
        dia = date.fromisoformat(data)
    except ValueError:
        return None
    if dia.weekday() != 5 or dia.isoformat() != data:
        return None
    escolha = modelo(conn, data)
    if escolha == "4h" or (not escolha and conn.execute(
            "SELECT 1 FROM escala_sabado WHERE data_sabado=? LIMIT 1", (data,)).fetchone()):
        return None
    estado = escala_trabalho.ler_estado()
    rodada = escala_trabalho.rodada_sabado(estado, dia)
    if not rodada:
        return None
    semana, equipes, equipe = rodada
    nomes = [] if equipe == "nenhuma" else estado["equipes"][equipe]["membros"]
    resolver = escala_trabalho.resolvedor_funcionarios(conn)
    impedidos = {r[0] for r in conn.execute("SELECT id FROM funcionarios WHERE nao_trabalha_sabado=1")}
    pessoas = {}
    pendentes = []
    for nome in nomes:
        pessoa = resolver(nome)
        if not pessoa or pessoa[0] in pessoas or pessoa[0] in impedidos:
            pendentes.append(nome)
        else:
            pessoas[pessoa[0]] = pessoa[1]
    ausentes = {r[0] for r in conn.execute("""SELECT funcionario_id FROM ausencias
        WHERE ? BETWEEN data_inicio AND data_fim AND (coalesce(hora_inicio,'')=''
        OR coalesce(hora_fim,'')='')""", (data,))}
    disponiveis = [fid for fid in pessoas if fid not in ausentes]
    if disponiveis:
        inicio = int(bool(estado.get("semanaInicialSemFolga")))
        giro = sum(equipes[i % 2] == equipe for i in range(inicio, semana)) % len(disponiveis)
        disponiveis = disponiveis[giro:] + disponiveis[:giro]
    distribuicao = {
        4: ("cedo_11", "12", "12", "13"),
        5: ("cedo_11", "11", "12", "12", "13"),
    }.get(len(disponiveis), ("cedo_11", "12", "13"))
    turnos = {str(fid): distribuicao[i] if i < len(distribuicao) else ("11", "12", "13")[i % 3]
              for i, fid in enumerate(disponiveis)}
    row = conn.execute("SELECT turnos FROM modelo_sabado WHERE chave=?", (data,)).fetchone()
    salvos = json.loads(row[0]) if row else {}
    # Preserva a pessoa escolhida no modelo anterior de manhã curta.
    salvos = {fid: "cedo_11" if turno == "curto" else turno for fid, turno in salvos.items()}
    valido = bool(salvos) and salvos.keys() == turnos.keys()
    if valido:
        turnos = salvos
    return dict(equipe=equipe, pessoas=pessoas, turnos=turnos, pendentes=pendentes,
                ausentes=[pessoas[f] for f in pessoas if f in ausentes],
                ajustado=valido, revisar=bool(salvos) and not valido)


def salvar(conn, data, turnos):
    atual = montar(conn, data)
    if not atual or atual["turnos"].keys() != turnos.keys():
        raise ValueError("A equipe mudou. Recarregue a escala.")
    if any(t not in TURNOS for t in turnos.values()) or sum(t.startswith("cedo_") for t in turnos.values()) != 1:
        raise ValueError("Selecione exatamente uma pessoa para 07:30–17:30 e um almoço para cada pessoa.")
    definir_modelo(conn, data, "5x2")
    conn.execute("UPDATE modelo_sabado SET turnos=? WHERE chave=?", (json.dumps(turnos), data))


def intervalos(escala, pessoa):
    turno = escala["turnos"].get(str(pessoa))
    if not turno:
        return []
    entrada, saida, inicio, fim = TURNOS[turno]
    return [(entrada, inicio), (fim, saida)]
