from flask import Blueprint, render_template, render_template_string, request, redirect, url_for, session, flash, jsonify, send_file, abort
import io
import escala_trabalho
import sabado_5x2
import logging
import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter
import sqlite3
import functools
from html import escape
from contextlib import closing
import os
from datetime import datetime, date, timedelta
from werkzeug.utils import secure_filename
from seguranca import csrf_token, registrar_acao_admin, destino_redirect_seguro, origem_para_login
from escalas import (EQUIPES, TIPOS_SABADO, FAIXAS_SABADO, preservar_banco_antes_migracao,
                     migrar_horarios, validar_data, aplicar_troca, intervalos_cobertura,
                     validar_participante_sabado, ajustar_escala, registrar_substituicao,
                     obter_proximo_domingo, gerar_rodizio_domingo,
                     registrar_ajuste_jornada, remover_ajuste_jornada, jornada_usual)

horarios_bp = Blueprint('horarios', __name__, template_folder='templates')
DATA_DIR = os.path.abspath(os.getenv('DATA_DIR', '.'))
os.makedirs(DATA_DIR, exist_ok=True)
DB_NAME = os.path.join(DATA_DIR, 'sistema.db')
MAX_FOTO_BYTES = int(os.getenv('MAX_FOTO_KB', '2048')) * 1024

UPLOAD_FOLDER = (os.path.join(DATA_DIR, 'fotos') if os.getenv('DATA_DIR', '').strip()
                 else os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static', 'fotos'))
os.makedirs(UPLOAD_FOLDER, exist_ok=True)
EXTENSOES_PERMITIDAS = {'png', 'jpg', 'jpeg', 'gif', 'webp'}

def extensao_permitida(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in EXTENSOES_PERMITIDAS

def get_db():
    conn = sqlite3.connect(DB_NAME, timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA foreign_keys = ON")
    return conn

PERMISSOES_MENU = {'perm_servidores', 'perm_gestao_bancos', 'perm_horarios'}


def usuario_tem_permissao(codigo_permissao):
    """Valida uma permissão do menu diretamente no banco, sem confiar em dados antigos da sessão."""
    if codigo_permissao not in PERMISSOES_MENU:
        return False
    if not session.get('logged_in') or not session.get('user_id'):
        return False
    conn = get_db()
    usuario = conn.execute(
        "SELECT eh_master, ativo, perm_servidores, perm_gestao_bancos, perm_horarios FROM usuarios WHERE id = ?",
        (session['user_id'],)
    ).fetchone()
    conn.close()
    if not usuario or not usuario['ativo']:
        return False
    return bool(usuario['eh_master']) or bool(usuario[codigo_permissao])


def pode_editar_horarios():
    """Checa Master ou perm_horarios sempre com os dados atuais do banco."""
    return usuario_tem_permissao('perm_horarios')


def eh_usuario_master():
    """Valida se o usuário autenticado atual é Master."""
    if not session.get('logged_in') or not session.get('user_id'):
        return False
    try:
        conn = get_db()
        usuario = conn.execute(
            "SELECT eh_master, ativo FROM usuarios WHERE id = ?",
            (session['user_id'],)
        ).fetchone()
        conn.close()
        if usuario and usuario['ativo']:
            return bool(usuario['eh_master'])
    except (KeyError, sqlite3.Error):
        pass
    except Exception as exc:
        import logging
        logging.getLogger('horarios').debug('Erro inesperado em eh_usuario_master: %s', exc)
    return bool(session.get('eh_master', False))

horarios_bp.add_app_template_global(pode_editar_horarios, name='pode_editar_horarios')
horarios_bp.add_app_template_global(usuario_tem_permissao, name='usuario_tem_permissao')
horarios_bp.add_app_template_global(eh_usuario_master, name='eh_usuario_master')

@horarios_bp.context_processor
def opcoes_funcionario():
    return dict(equipes=EQUIPES, tipos_sabado=TIPOS_SABADO, hoje=date.today().isoformat())


def init_db():
    preservar_banco_antes_migracao(DB_NAME)
    with closing(get_db()) as conn, conn:
        conn.execute("PRAGMA journal_mode = WAL")
        cursor = conn.cursor()
        
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS cargos (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                nome TEXT UNIQUE NOT NULL
            )
        ''')
        
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS jornadas (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                descricao TEXT NOT NULL,
                tipo TEXT DEFAULT 'Semana',
                manha_inicio TEXT NOT NULL,
                manha_fim TEXT NOT NULL,
                almoco_inicio TEXT DEFAULT '',
                almoco_fim TEXT DEFAULT '',
                tarde_inicio TEXT DEFAULT '',
                tarde_fim TEXT DEFAULT ''
            )
        ''')

        cursor.execute('''
            CREATE TABLE IF NOT EXISTS funcionarios (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                nome TEXT NOT NULL,
                prioridade TEXT DEFAULT 'P1',
                foto_url TEXT DEFAULT '',
                ativo INTEGER DEFAULT 1
            )
        ''')

        cursor.execute("PRAGMA table_info(funcionarios)")
        colunas_func = [c[1] for c in cursor.fetchall()]

        if 'cargo_id' not in colunas_func: cursor.execute("ALTER TABLE funcionarios ADD COLUMN cargo_id INTEGER")
        if 'jornada_id' not in colunas_func: cursor.execute("ALTER TABLE funcionarios ADD COLUMN jornada_id INTEGER")
        if 'equipe_sabado' not in colunas_func: cursor.execute("ALTER TABLE funcionarios ADD COLUMN equipe_sabado TEXT DEFAULT 'Amarela'")
        if 'eh_apoiador_sabado' not in colunas_func: cursor.execute("ALTER TABLE funcionarios ADD COLUMN eh_apoiador_sabado INTEGER DEFAULT 0")
        if 'eh_sobreaviso' not in colunas_func: cursor.execute("ALTER TABLE funcionarios ADD COLUMN eh_sobreaviso INTEGER DEFAULT 0")
        if 'prioridade' not in colunas_func: cursor.execute("ALTER TABLE funcionarios ADD COLUMN prioridade TEXT DEFAULT 'P1'")
        if 'foto_url' not in colunas_func: cursor.execute("ALTER TABLE funcionarios ADD COLUMN foto_url TEXT DEFAULT ''")
        if 'ativo' not in colunas_func: cursor.execute("ALTER TABLE funcionarios ADD COLUMN ativo INTEGER DEFAULT 1")
        if 'data_nascimento' not in colunas_func: cursor.execute("ALTER TABLE funcionarios ADD COLUMN data_nascimento TEXT")

        cursor.execute('''
            CREATE TABLE IF NOT EXISTS escala_sabado (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                data_sabado TEXT NOT NULL,
                cor_equipe TEXT NOT NULL,
                funcionario_id INTEGER,
                horario TEXT DEFAULT '08:00 - 12:00',
                observacao TEXT,
                FOREIGN KEY (funcionario_id) REFERENCES funcionarios(id) ON DELETE CASCADE
            )
        ''')

        cursor.execute('''
            CREATE TABLE IF NOT EXISTS trocas_sabado (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                data_sabado TEXT NOT NULL,
                funcionario_substituido_id INTEGER,
                funcionario_substituto_id INTEGER,
                motivo TEXT,
                data_registro TEXT DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        cursor.execute('''
            CREATE TABLE IF NOT EXISTS ausencias (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                funcionario_id INTEGER NOT NULL,
                motivo TEXT NOT NULL,
                data_inicio TEXT NOT NULL,
                data_fim TEXT NOT NULL,
                hora_inicio TEXT DEFAULT '',
                hora_fim TEXT DEFAULT '',
                FOREIGN KEY (funcionario_id) REFERENCES funcionarios(id) ON DELETE CASCADE
            )
        ''')

        cursor.execute('''
            CREATE TABLE IF NOT EXISTS eventos (
                id INTEGER PRIMARY KEY AUTOINCREMENT, data_evento TEXT NOT NULL,
                nome TEXT NOT NULL CHECK(length(nome) BETWEEN 1 AND 150),
                observacao TEXT NOT NULL DEFAULT '' CHECK(length(observacao) <= 1000)
            )
        ''')
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS evento_participantes (
                id INTEGER PRIMARY KEY AUTOINCREMENT, evento_id INTEGER NOT NULL,
                funcionario_id INTEGER, nome_externo TEXT,
                FOREIGN KEY (evento_id) REFERENCES eventos(id) ON DELETE CASCADE,
                FOREIGN KEY (funcionario_id) REFERENCES funcionarios(id) ON DELETE SET NULL,
                CHECK ((funcionario_id IS NOT NULL AND nome_externo IS NULL) OR
                    (funcionario_id IS NULL AND length(trim(nome_externo)) BETWEEN 1 AND 150))
            )
        ''')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_eventos_data ON eventos(data_evento)')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_evento_participantes_evento ON evento_participantes(evento_id)')
        colunas_eventos = {c[1] for c in cursor.execute('PRAGMA table_info(eventos)')}
        for coluna, definicao in {
            'local': "TEXT NOT NULL DEFAULT ''",
            'hora_inicio': "TEXT NOT NULL DEFAULT ''",
            'hora_fim': "TEXT NOT NULL DEFAULT ''",
            'tipo': "TEXT NOT NULL DEFAULT 'comum'",
        }.items():
            if coluna not in colunas_eventos and coluna.isidentifier():
                cursor.execute(f'ALTER TABLE eventos ADD COLUMN {coluna} {definicao}')
        colunas_participantes = {c[1] for c in cursor.execute('PRAGMA table_info(evento_participantes)')}
        if 'genero' not in colunas_participantes:
            cursor.execute("ALTER TABLE evento_participantes ADD COLUMN genero TEXT NOT NULL DEFAULT 'masculino'")
        cursor.execute("PRAGMA table_info(ausencias)")
        colunas_aus = [c[1] for c in cursor.fetchall()]
        if 'hora_inicio' not in colunas_aus: cursor.execute("ALTER TABLE ausencias ADD COLUMN hora_inicio TEXT DEFAULT ''")
        if 'hora_fim' not in colunas_aus: cursor.execute("ALTER TABLE ausencias ADD COLUMN hora_fim TEXT DEFAULT ''")

        cursor.execute("SELECT COUNT(*) FROM cargos")
        if cursor.fetchone()[0] == 0:
            cargos_p = [("Suporte Técnico",), ("Desenvolvedor",), ("Comercial",), ("Financeiro",), ("Coordenador",)]
            cursor.executemany("INSERT INTO cargos (nome) VALUES (?)", cargos_p)

        cursor.execute("SELECT COUNT(*) FROM jornadas")
        if cursor.fetchone()[0] == 0:
            jornadas_p = [
                ("07:30 às 17:30 (Almoço 11-13)", "Semana", "07:30", "11:00", "11:00", "13:00", "13:00", "17:30"),
                ("08:00 às 18:00 (Almoço 11-13)", "Semana", "08:00", "11:00", "11:00", "13:00", "13:00", "18:00"),
                ("08:00 às 18:00 (Almoço 12-14)", "Semana", "08:00", "12:00", "12:00", "14:00", "14:00", "18:00"),
                ("08:00 às 18:00 (Almoço 13-15)", "Semana", "08:00", "13:00", "13:00", "15:00", "15:00", "18:00"),
                ("09:00 às 19:00 (Almoço 13-15)", "Semana", "09:00", "13:00", "13:00", "15:00", "15:00", "19:00"),
                ("Sábado - 07:30 às 11:30", "Sabado", "07:30", "11:30", "", "", "", ""),
                ("Sábado - 08:00 às 12:00", "Sabado", "08:00", "12:00", "", "", "", ""),
                ("Sábado - 09:00 às 13:00", "Sabado", "09:00", "13:00", "", "", "", ""),
                ("Sábado - 10:00 às 14:00", "Sabado", "10:00", "14:00", "", "", "", ""),
                ("Sábado - 13:00 às 17:00", "Sabado", "13:00", "17:00", "", "", "", ""),
                ("Sábado - 14:00 às 18:00", "Sabado", "14:00", "18:00", "", "", "", "")
            ]
            cursor.executemany("""
                INSERT INTO jornadas (descricao, tipo, manha_inicio, manha_fim, almoco_inicio, almoco_fim, tarde_inicio, tarde_fim)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, jornadas_p)
        migrar_horarios(conn)
        sabado_5x2.criar_tabela(conn)
        conn.commit()

init_db()

def login_required(f):
    @functools.wraps(f)
    def decorated_function(*args, **kwargs):
        # FIX: usa a MESMA sessão/login do painel de bancos (/admin/login), verificando a
        # permissão 'perm_horarios' fresca no banco a cada requisição (efeito imediato ao
        # inativar/alterar permissão de alguém). O antigo login por senha única fixa foi removido.
        if not session.get('logged_in') or not session.get('user_id'):
            return redirect(url_for('bancos.admin_login', next=origem_para_login()))
        conn = get_db()
        usuario = conn.execute("SELECT eh_master, ativo, perm_horarios FROM usuarios WHERE id = ?", (session['user_id'],)).fetchone()
        conn.close()
        if not usuario or not usuario['ativo']:
            session.clear()
            return redirect(url_for('bancos.admin_login', next=origem_para_login()))
        if not usuario['eh_master'] and not usuario['perm_horarios']:
            return "Você não tem permissão para acessar o Painel de Horários. Fale com o administrador Master. <a href='/horarios'>Voltar</a>", 403
        return f(*args, **kwargs)
    return decorated_function

def hora_para_minutos(h_str):
    if not h_str or ':' not in str(h_str):
        return 0
    try:
        h, m = map(int, str(h_str).split(':'))
        return h * 60 + m
    except (ValueError, TypeError):
        return 0

def obter_proximo_sabado():
    hoje = date.today()
    dias_ate_sabado = (5 - hoje.weekday()) % 7
    proximo_sabado = hoje + timedelta(days=dias_ate_sabado)
    return proximo_sabado.strftime('%Y-%m-%d')

MOTIVO_FOLGA = "Folga 5x2"


def linhas_folga(conn, inicio, fim, motivo):
    if motivo and motivo != MOTIVO_FOLGA:
        return []
    return [(None, nome, MOTIVO_FOLGA, dia, dia, "", "")
            for _, nome, dia in escala_trabalho.folgas_automaticas(conn, date.today())
            if (not inicio or dia >= inicio) and (not fim or dia <= fim)]


def calcular_cobertura_diaria(data_referencia=None):
    data_referencia = data_referencia or date.today().isoformat()
    with closing(get_db()) as conn, conn:
        cursor = conn.cursor()
        
        ausencias_lista = []
        if data_referencia:
            cursor.execute("""
                SELECT funcionario_id, hora_inicio, hora_fim FROM ausencias 
                WHERE ? BETWEEN data_inicio AND data_fim
            """, (data_referencia,))
            ausencias_lista = cursor.fetchall()
            referencia = date.fromisoformat(data_referencia)
            if referencia.weekday() < 5:
                ausencias_lista.extend((fid, "", "") for fid, _, dia in escala_trabalho.folgas_automaticas(conn, referencia)
                                       if dia == data_referencia)

        funcs = intervalos_cobertura(conn, data_referencia or date.today().isoformat())
        aniversariantes = {row[0] for row in conn.execute(
            "SELECT id FROM funcionarios WHERE strftime('%m-%d', data_nascimento) = ?",
            (data_referencia[5:],))}

        evento_feriado = None
        tabelas = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if 'eventos' in tabelas:
            colunas_ev = {r[1] for r in conn.execute('PRAGMA table_info(eventos)').fetchall()}
            if 'tipo' in colunas_ev:
                evento_feriado = conn.execute('''
                    SELECT id, nome, tipo, hora_inicio, hora_fim FROM eventos
                    WHERE data_evento = ? AND tipo IN ('feriado_sem_expediente', 'feriado_escala_reduzida')
                    ORDER BY CASE WHEN tipo = 'feriado_escala_reduzida' THEN 1 ELSE 2 END, id DESC LIMIT 1
                ''', (data_referencia,)).fetchone()

    horarios_grade = []
    minutos_inicio = hora_para_minutos("07:30")
    minutos_fim = hora_para_minutos("19:00")

    ev_tipo = evento_feriado[2] if evento_feriado else None
    ev_h_ini = evento_feriado[3] if evento_feriado else ''
    ev_h_fim = evento_feriado[4] if evento_feriado else ''

    while minutos_inicio < minutos_fim:
        m_start = minutos_inicio
        m_end = minutos_inicio + 30
        h_label = f"{m_start//60:02d}:{m_start%60:02d} - {m_end//60:02d}:{m_end%60:02d}"
        
        atendentes = []
        for f in funcs:
            f_id, nome, foto, intervalos = f
            
            # Verifica se o funcionário possui alguma ausência afeta a janela m_start/m_end
            esta_ausente = False
            for aus_f_id, h_in, h_out in ausencias_lista:
                if aus_f_id == f_id:
                    if not h_in or not h_out:
                        esta_ausente = True
                        break
                    else:
                        m_aus_in = hora_para_minutos(h_in)
                        m_aus_out = hora_para_minutos(h_out)
                        if m_start < m_aus_out and m_end > m_aus_in:
                            esta_ausente = True
                            break
            
            if esta_ausente:
                continue
                
            if any(hora_para_minutos(inicio) <= m_start and m_end <= hora_para_minutos(fim) for inicio, fim in intervalos):
                atendentes.append({'nome': nome, 'foto': foto or '/static/avatar-padrao.svg',
                                   'aniversariante': f_id in aniversariantes})

        qtd = len(atendentes)
        if ev_tipo == 'feriado_sem_expediente':
            alerta = "folga"
        elif ev_tipo == 'feriado_escala_reduzida':
            if ev_h_ini and ev_h_fim:
                em_plantao = (hora_para_minutos(ev_h_ini) <= m_start and m_end <= hora_para_minutos(ev_h_fim))
            else:
                em_plantao = (hora_para_minutos("08:00") <= m_start and m_end <= hora_para_minutos("18:00"))
            if em_plantao:
                alerta = "normal" if qtd >= 1 else "atencao"
            else:
                alerta = "folga" if qtd == 0 else "normal"
        else:
            alerta = "normal"
            if m_start < hora_para_minutos("08:00") or m_start >= hora_para_minutos("18:00"):
                if qtd < 1: alerta = "critico"
            else:
                if qtd <= 2: alerta = "atencao"

        horarios_grade.append({
            'faixa': h_label,
            'quantidade': qtd,
            'atendentes': atendentes,
            'alerta': alerta,
            'sem_expediente': ev_tipo == 'feriado_sem_expediente',
            'feriado': bool(ev_tipo)
        })
        minutos_inicio += 30

    return horarios_grade

# --- TEMPLATE HTML ---
HTML_INTERFACE = """
<!DOCTYPE html>
<html lang="pt-br">
<head>
    <meta charset="UTF-8">
    <title>Gestão Integrada de Horários e Escalas</title>
    <link rel="icon" href="{{ url_for('static', filename='favicon.ico') }}" type="image/x-icon">
    <script src="https://cdnjs.cloudflare.com/ajax/libs/html2pdf.js/0.10.1/html2pdf.bundle.min.js"></script>
    <style>
        /* Horarios-specific styles that extend the design system */
        .topo-horarios { position: sticky; top: var(--barra-site-altura); z-index: 20; }
        [id^="secao-"] { scroll-margin-top: calc(var(--barra-site-altura) + 3.5rem); }
        @media (max-width: 700px) {
            .topo-horarios { position: static; }
            [id^="secao-"] { scroll-margin-top: 12px; }
        }
        .nav-bar { 
            position: sticky; 
            top: 0; 
            z-index: var(--z-sticky); 
            display: flex; 
            justify-content: space-between; 
            align-items: center; 
            background: var(--cor-superficie); 
            border: 1px solid var(--cor-borda);
            padding: var(--space-3) var(--space-4); 
            border-radius: var(--raio-lg); 
            margin-bottom: var(--space-5); 
            box-shadow: var(--shadow-sm); 
        }
        .card { background: var(--cor-superficie); border: 1px solid var(--cor-borda); padding: var(--space-5); border-radius: var(--raio-lg); box-shadow: var(--shadow-sm); margin-bottom: var(--space-5); }
        table { width: 100%; border-collapse: collapse; margin-top: var(--space-3); }
        th, td { border: 1px solid var(--cor-borda); padding: var(--space-2) var(--space-3); text-align: left; font-size: var(--font-size-sm); vertical-align: middle; }
        th { background-color: var(--cor-fundo); color: var(--cor-texto); font-weight: 600; user-select: none; position: sticky; top: 0; z-index: 1; }
        
        .form-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); gap: var(--space-3); margin-top: var(--space-3); align-items: end; }
        .form-grid input, .form-grid select { padding: var(--space-2) var(--space-3); border: 1px solid var(--cor-borda); border-radius: var(--raio-md); width: 100%; box-sizing: border-box; font-family: inherit; font-size: var(--font-size-sm); }
        .form-grid input:focus, .form-grid select:focus { outline: none; border-color: var(--cor-primaria); box-shadow: var(--shadow-focus); }
        
        .col-acoes { width: 120px; text-align: center; white-space: nowrap; }
        .acoes-container { display: flex; gap: var(--space-2); justify-content: center; align-items: center; }

        .badge-amarela { background: var(--cor-aviso-bg); color: var(--cor-aviso); border: 1px solid var(--cor-aviso-borda); }
        .badge-verde { background: var(--cor-sucesso-bg); color: var(--cor-sucesso); border: 1px solid var(--cor-sucesso-borda); }
        .badge-prio { background: var(--cor-roxo-bg); color: var(--cor-roxo); border: 1px solid var(--cor-roxo-borda); font-size: var(--font-size-xs); }
        .badge-inativo { background: var(--cor-fundo); color: var(--cor-texto-suave); border: 1px solid var(--cor-borda); font-size: var(--font-size-xs); }

        .tr-inativo { opacity: 0.6; background-color: var(--cor-fundo); }

        .lista-rolagem { max-height: 360px; overflow: auto; margin-top: var(--space-3); }
        .lista-rolagem table { margin-top: 0; }
        .lista-rolagem thead th { position: sticky; top: 0; z-index: 1; background: var(--cor-superficie); }
        .grid-cobertura { display: grid; grid-template-columns: repeat(auto-fill, minmax(140px, 1fr)); gap: var(--space-3); margin-top: var(--space-3); }
        .card-cobertura-slot { border-radius: var(--raio-md); border: 1px solid var(--cor-borda); padding: var(--space-2); text-align: center; background: var(--cor-superficie); }
        .cov-normal { border-top: 4px solid var(--cor-sucesso); background: var(--cor-sucesso-bg); }
        .cov-atencao { border-top: 4px solid var(--cor-aviso); background: var(--cor-aviso-bg); }
        .cov-critico { border-top: 4px solid var(--cor-perigo); background: var(--cor-perigo-bg); }
        .cov-folga { border-top: 4px solid #94a3b8; background: rgba(148, 163, 184, 0.12); }
        .badge-feriado-folga { background: #dcfce7; color: #166534; border: 1px solid #bbf7d0; padding: 2px 8px; border-radius: 999px; font-size: var(--font-size-xs); font-weight: 700; display: inline-flex; align-items: center; gap: 4px; }
        .badge-feriado-plantao { background: #fef9c3; color: #854d0e; border: 1px solid #fde68a; padding: 2px 8px; border-radius: 999px; font-size: var(--font-size-xs); font-weight: 700; display: inline-flex; align-items: center; gap: 4px; }
        .evento-feriado-folga { border-left-color: #22c55e !important; }
        .evento-feriado-plantao { border-left-color: #eab308 !important; }
        .evento-campo-tipo { grid-column: span 3; }
        .slot-hora { font-weight: 600; font-size: var(--font-size-sm); color: var(--cor-texto); margin-bottom: var(--space-1); }
        .slot-qtd { font-size: var(--font-size-xs); color: var(--cor-texto-suave); margin-bottom: var(--space-2); }

        .avatars-container { display: flex; flex-wrap: wrap; gap: var(--space-1); justify-content: center; align-items: center; min-height: 36px; }
        .avatar-item { position: relative; display: inline-block; }
        .avatar-img { width: 28px; height: 28px; border-radius: 50%; object-fit: cover; border: 1px solid var(--cor-superficie); box-shadow: 0 1px 2px rgba(0,0,0,0.2); transition: transform var(--transition-fast) ease, z-index var(--transition-fast); cursor: pointer; }
        .avatar-item:hover .avatar-img { transform: scale(2.5); z-index: 100; position: relative; }
        .foto-cobertura { padding: 0; border: 0; background: transparent; cursor: zoom-in; line-height: 0; }
        .foto-cobertura:hover .avatar-img { transform: none; }
        .foto-cobertura:focus-visible { outline: 3px solid var(--cor-primaria); outline-offset: 3px; border-radius: 50%; }
        .foto-cobertura.aniversariante .avatar-img { border: 2px solid var(--cor-aviso); box-shadow: 0 0 0 2px var(--cor-aviso-bg); }
        .aniversario-icone { position: absolute; bottom: -3px; right: -3px; font-size: 14px; line-height: 1; pointer-events: none; }
        #foto-ampliada { max-width: min(90vw, 720px); padding: var(--space-5); border: 0; border-radius: var(--raio-xl); color: var(--cor-texto); background: var(--cor-superficie); }
        #foto-ampliada::backdrop { background: rgba(0, 0, 0, .75); }
        #foto-ampliada img { display: block; max-width: 100%; max-height: 75vh; margin: var(--space-3) auto 0; object-fit: contain; }

        .grid-escala { display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); gap: var(--space-2); margin-top: var(--space-3); }
        .coluna-turno { background: var(--cor-fundo); border: 1px solid var(--cor-borda); border-radius: var(--raio-md); min-height: 180px; padding: var(--space-2); }
        .coluna-turno-header { font-weight: 600; font-size: var(--font-size-sm); text-align: center; padding: var(--space-1) var(--space-2); background: var(--cor-superficie-hover); border-radius: var(--raio-sm); margin-bottom: var(--space-2); color: var(--cor-texto); }
        
        /* Cores de equipe (Verde/Amarela) mantidas intencionalmente: identificam a equipe real do técnico, não são decorativas. */
        .card-tec { background: var(--cor-superficie); border: 1px solid var(--cor-borda); border-left: 4px solid var(--cor-primaria); border-radius: var(--raio-md); padding: var(--space-2); margin-bottom: var(--space-2); box-shadow: var(--shadow-sm); display: flex; align-items: center; gap: var(--space-2); }
        .card-tec[draggable="true"] { cursor: grab; user-select: none; }
        .card-tec[draggable="true"]:active { cursor: grabbing; opacity: 0.6; }
        .card-tec.is-dragging { opacity: 0.35; transform: scale(0.97); }
        .coluna-turno { transition: background-color 0.2s ease, border-color 0.2s ease; }
        .coluna-turno.drag-over { background: rgba(52, 152, 219, 0.15) !important; border: 2px dashed #2980b9 !important; }
        .card-tec.eq-Verde { border-left-color: #005b41; }
        .card-tec.eq-Amarela { border-left-color: #f3c716; }
        .card-avatar { width: 36px; height: 36px; border-radius: 50%; object-fit: cover; background: var(--cor-borda); flex-shrink: 0; transition: transform var(--transition-fast) ease; }
        .card-avatar:hover { transform: scale(2); z-index: 50; }
        .card-info { flex: 1; overflow: hidden; }
        .card-nome { font-weight: 600; font-size: var(--font-size-sm); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
        .card-obs { font-size: var(--font-size-xs); color: var(--cor-texto-suave); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }

        .secao-sobreaviso-box { background: var(--cor-aviso-bg); border: 1px dashed var(--cor-aviso-borda); border-radius: var(--raio-md); padding: var(--space-4); margin-top: var(--space-4); }
        .grid-sobreaviso-apoio { display: grid; grid-template-columns: 1fr 1fr; gap: var(--space-4); margin-top: var(--space-3); }
        .subcoluna-box { background: var(--cor-superficie); border: 1px solid var(--cor-borda); border-radius: var(--raio-md); padding: var(--space-3); }
        .subcoluna-title { font-weight: 600; font-size: var(--font-size-xs); margin-bottom: var(--space-2); text-transform: uppercase; letter-spacing: 0.5px; color: var(--cor-texto-suave); }

        .pdf-header {
            display: flex;
            align-items: center;
            justify-content: space-between;
            padding: var(--space-3) var(--space-5);
            border-radius: var(--raio-md);
            margin-bottom: var(--space-4);
            color: var(--cor-texto-invertido);
        }

        .pdf-header.tema-verde {
            background-color: #005b41;
        }

        .pdf-header.tema-amarela {
            background-color: #f3c716;
            color: #1a1a1a;
        }

        .pdf-date-badge {
            background: rgba(255, 255, 255, 0.25);
            padding: var(--space-1) var(--space-3);
            border-radius: 4px;
            font-weight: bold;
            font-size: 16px;
        }

        .pdf-title-container {
            text-align: center;
        }

        .pdf-title-container h1 {
            margin: 0;
            font-size: 22px;
            text-transform: uppercase;
            letter-spacing: 1px;
        }

        .pdf-title-container h2 {
            margin: 2px 0 0 0;
            font-size: 15px;
            font-weight: normal;
        }

        .is-exporting .grid-escala {
            display: grid !important;
            grid-template-columns: repeat(6, 1fr) !important;
            gap: 6px !important;
        }

        .is-exporting .grid-escala .card-obs {
            display: none !important;
        }

        .is-exporting .coluna-turno {
            min-height: auto !important;
            padding: 4px !important;
        }

        .is-exporting .card-tec {
            padding: 4px !important;
            margin-bottom: 4px !important;
        }
    </style>
<meta name="csrf-token" content="{{ csrf_token() }}">
<script src="{{ url_for('static', filename='csrf.js') }}"></script>
<link rel="stylesheet" href="{{ url_for('static', filename='ui.css', v='layout-20261207-1') }}">
<link rel="stylesheet" href="{{ url_for('static', filename='menu_navegacao.css', v='menu-20261217-1') }}">
<script src="{{ url_for('static', filename='ui.js', v='menu-20261023-1') }}" defer></script>
</head>
<body>
    <!-- Skip link para acessibilidade -->
    <a href="#conteudo-principal" class="skip-link">Pular para o conteúdo principal</a>

    <!-- Overlay para focus trap em modais -->
    <div class="focus-trap-overlay" aria-hidden="true"></div>

    <header class="barra-site">
        {% include 'menu_navegacao.html' %}
    </header>

    <div class="topo-horarios faixa-pagina" style="background: var(--cor-superficie); padding: 10px 20px 0 20px;">
        <h2 style="margin: 0; font-size: 1.2rem;">🗓️ Controle de Horários, Cobertura e Rodízio</h2>
    </div>

    <div class="faixa-pagina" style="background: var(--cor-superficie); border-bottom: 1px solid var(--cor-borda); padding: 8px 16px; display: flex; gap: 8px; flex-wrap: wrap; align-items: center;">
        <span style="font-weight: 600; font-size: 0.85rem; color: var(--cor-texto-suave);">Seções:</span>
        <a href="#secao-escala-sabado" class="btn btn-secondary btn-sm" style="padding: 4px 10px; font-size: 0.82rem;">📅 Sábados</a>
        <a href="#secao-cobertura" class="btn btn-secondary btn-sm" style="padding: 4px 10px; font-size: 0.82rem;">📊 Cobertura</a>
        <a href="#secao-escala-domingo" class="btn btn-secondary btn-sm" style="padding: 4px 10px; font-size: 0.82rem; border-color: #f39c12; color: #b7791f; font-weight: 600;">📱 Domingos</a>
        <a href="#secao-ausencias" class="btn btn-secondary btn-sm" style="padding: 4px 10px; font-size: 0.82rem;">🏖️ Ausências</a>
        <a href="#secao-eventos" class="btn btn-secondary btn-sm" style="padding: 4px 10px; font-size: 0.82rem;">📌 Eventos</a>
        <a href="#secao-equipe" class="btn btn-secondary btn-sm" style="padding: 4px 10px; font-size: 0.82rem;">👥 Equipes</a>
        <a href="#secao-trocas" class="btn btn-secondary btn-sm" style="padding: 4px 10px; font-size: 0.82rem;">🔄 Trocas</a>
        <a href="#secao-ajustes-jornada" class="btn btn-secondary btn-sm" style="padding: 4px 10px; font-size: 0.82rem;">⏱️ Ajustes de jornada</a>
        {% if pode_editar_horarios() %}<a href="#secao-cargos-jornadas" class="btn btn-secondary btn-sm" style="padding: 4px 10px; font-size: 0.82rem;">💼 Cargos e Jornadas</a>{% endif %}
    </div>

    <div id="conteudo-principal" class="pagina-equipe-{{ cor_equipe_dia|lower }} faixa-pagina" role="main" style="padding-top: var(--space-5); padding-bottom: var(--space-6);">

    {% with messages = get_flashed_messages() %}
      {% if messages %}
        {% for message in messages %}
          <div class="alert-box">⚠️ {{ message }}</div>
        {% endfor %}
      {% endif %}
    {% endwith %}

    <!-- 1. ESCALA DE SÁBADOS -->
    <div class="card" id="secao-escala-sabado">
        <div class="section-header">
            <h3>📅 Escala de Sábados · {{ '5x2' if sabado_auto else '4h por técnico' }}</h3>
        </div>
        
        {% include 'ajustes_sabado.html' %}
        <div class="info-box info-box-primary d-flex flex-wrap justify-between items-center gap-3">
            <div class="d-flex gap-2 items-center flex-wrap">
                {% if not sabado_auto and pode_editar_horarios() %}
                    <form action="/horarios/gerar_sugestao_sabado" method="POST" class="form-inline d-flex flex-wrap gap-2 items-center" onsubmit="return validarSabadoForm(this.data_sabado)">
                        <input type="hidden" name="csrf_token" value="{{ csrf_token() }}">
                        <label>⚡ <strong>Gerar Rodízio:</strong></label>
                        <input type="date" name="data_sabado" id="input_gerar_sabado" required class="form-control" onchange="validarApenasSabado(this)" style="width: auto;">
                        <button type="submit" class="btn btn-success">Montar Escala do Sábado</button>
                    </form>
                {% endif %}
                <button onclick="exportarEscalaPDF()" class="btn btn-export btn-with-icon">🖨️ Exportar Escala</button>
            </div>

            <form action="/horarios#secao-escala-sabado" method="GET" class="d-flex gap-2 items-center flex-wrap">
                {% if busca_func_id %}<input type="hidden" name="busca_funcionario" value="{{ busca_func_id }}">{% endif %}
                <label>🔍 <strong>Ver Data Específica:</strong></label>
                <input type="date" name="data_filtro_sabado" value="{{ data_filtro_sabado }}" onchange="validarApenasSabado(this)" class="form-control" style="width: auto;">
                <button type="submit" class="btn btn-primary">Filtrar</button>
                {% if data_filtro_sabado or modo_todos %}
                    <a href="/horarios#secao-escala-sabado" class="btn btn-danger">Ver Próximo Sábado</a>
                {% else %}
                    <a href="/horarios?modo=todos#secao-escala-sabado" class="btn btn-secondary">Ver Histórico Completo</a>
                {% endif %}
            </form>
        </div>

        {% if data_filtro_sabado_formatada %}
            <div class="alert alert-success d-flex justify-between items-center" style="margin-bottom: var(--space-3);">
                <span>📅 Exibindo Escala do Sábado: {{ data_filtro_sabado_formatada }}</span>
                {% if not sabado_auto and pode_editar_horarios() and data_filtro_sabado %}
                    <form action="/horarios/excluir_dia_inteiro/{{ data_filtro_sabado }}" method="POST" class="form-inline">
                        <input type="hidden" name="csrf_token" value="{{ csrf_token() }}">
                        <button type="submit" class="btn btn-danger btn-sm" onclick="return confirm('Apagar a escala do dia {{ data_filtro_sabado_formatada }}?')">🗑️ Limpar Este Dia</button>
                    </form>
                {% endif %}
            </div>
        {% endif %}

        {% if not sabado_auto and pode_editar_horarios() and data_filtro_sabado %}
            <div class="card" style="margin-bottom: var(--space-4);">
                <h4 style="margin: 0 0 var(--space-3); font-size: var(--font-size-base);">➕ Adicionar / Encaixar Técnico Nesta Escala</h4>
                <form action="/horarios/adicionar_item_escala" method="POST" class="d-flex flex-wrap gap-2 items-end" style="width: 100%;">
                    <input type="hidden" name="csrf_token" value="{{ csrf_token() }}">
                    <input type="hidden" name="data_sabado" value="{{ data_filtro_sabado }}">
                    <div>
                        <label class="form-label">Funcionário</label>
                        <select name="funcionario_id" required class="form-select">
                            <option value="">Selecione o Funcionário...</option>
                            {% for f in funcionarios %}
                                {% if f[11] == 1 and f[12] == 0 %}
                                    <option value="{{ f[0] }}">{{ f[1] }} ({{ f[4] }})</option>
                                {% endif %}
                            {% endfor %}
                        </select>
                    </div>
                    <div>
                        <label class="form-label">Horário</label>
                        <select name="horario" required class="form-select">
                            <option value="07:30 - 11:30">07:30 - 11:30</option>
                            <option value="08:00 - 12:00">08:00 - 12:00</option>
                            <option value="09:00 - 13:00">09:00 - 13:00</option>
                            <option value="10:00 - 14:00">10:00 - 14:00</option>
                            <option value="13:00 - 17:00">13:00 - 17:00</option>
                            <option value="14:00 - 18:00">14:00 - 18:00</option>
                            <option value="Sobreaviso">Sobreaviso</option>
                        </select>
                    </div>
                    <div>
                        <label class="form-label">Tipo</label>
                        <select name="tipo_sabado" class="form-select">
                            <option value="rodizio">Rodízio Normal</option>
                            <option value="apoio">Apoio Fixo Dev/Com/Fin</option>
                            <option value="sobreaviso">Sobreaviso Oficial</option>
                        </select>
                    </div>
                    <div>
                        <label class="form-label">Observação</label>
                        <input type="text" name="observacao" placeholder="Obs / Motivo (Opcional)" class="form-control">
                    </div>
                    <button type="submit" class="btn btn-success">Adicionar à Escala</button>
                </form>
            </div>
        {% endif %}

        <div id="area-impressao-escala" style="padding: 10px; background: white;">
            
            <div class="pdf-header tema-{{ cor_equipe_dia|lower }}">
                <div class="pdf-date-badge">{{ data_filtro_sabado_formatada or '08/08/2026' }}</div>
                <div class="pdf-title-container">
                    <h1>ESCALA SÁBADO</h1>
                    <h2>Time {{ cor_equipe_dia }} - Infobrasil</h2>
                </div>
                <div style="width: 80px;"></div>
            </div>

            {% if sabado_auto %}
            <table style="width:100%">
                <thead><tr><th>Técnico</th><th>Entrada</th><th>Almoço</th><th>Saída</th></tr></thead>
                <tbody>
                {% for fid, turno in sabado_auto.turnos.items() %}
                    {% set horas = turnos_5x2[turno] %}
                    <tr><td><strong>{{ sabado_auto.pessoas[fid|int] }}</strong></td>
                        <td>{{ horas[0] }}</td>
                        <td>{{ horas[2] ~ ' – ' ~ horas[3] if horas[2] else '—' }}</td>
                        <td>{{ horas[1] }}</td></tr>
                {% else %}
                    <tr><td colspan="4">Sem técnicos escalados para este sábado.</td></tr>
                {% endfor %}
                </tbody>
            </table>
            {% else %}
            <div class="grid-escala">
                {% set faixas = ["07:30 - 11:30", "08:00 - 12:00", "09:00 - 13:00", "10:00 - 14:00", "13:00 - 17:00", "14:00 - 18:00"] %}
                {% for faixa in faixas %}
                    <div class="coluna-turno" data-horario="{{ faixa }}" ondragover="allowDrop(event)" ondragleave="dragLeave(event)" ondrop="drop(event)">
                        <div class="coluna-turno-header">⏰ {{ faixa }}</div>
                        {% for e in escala_sabados %}
                            {% if e[4] == faixa and 'Apoio Fixo' not in (e[5] or '') %}
                                <div class="card-tec eq-{{ e[6] }}" id="card-escala-{{ e[0] }}" {% if pode_editar_horarios() %}draggable="true"{% endif %} ondragstart="drag(event)" ondragend="dragEnd(event)" data-id="{{ e[0] }}">
                                    <img src="{{ e[7] or '/static/avatar-padrao.svg' }}" class="card-avatar">
                                    <div class="card-info">
                                        <div class="card-nome">{{ e[3] }}</div>
                                        <div class="card-obs">{{ e[5] or 'Rodízio' }}</div>
                                    </div>
                                    {% if pode_editar_horarios() %}
                                        <div class="acoes-container">
                                            <a href="/horarios/editar_item_escala/{{ e[0] }}" class="btn-icon btn-icon-warning" title="Editar Item" aria-label="Editar item da escala"><svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M11 4H4a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7"></path><path d="M18.5 2.5a2.121 2.121 0 0 1 3 3L12 15l-4 1 1-4 9.5-9.5z"></path></svg></a>
                                            <form action="/horarios/excluir_escala_sabado/{{ e[0] }}" method="POST" class="form-inline"><input type="hidden" name="csrf_token" value="{{ csrf_token() }}"><button type="submit" class="btn-icon btn-icon-danger" onclick="return confirm('Remover item?')" aria-label="Excluir item da escala"><svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="3 6 5 6 21 6"></polyline><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"></path></svg></button></form>
                                        </div>
                                    {% endif %}
                                </div>
                            {% endif %}
                        {% endfor %}
                    </div>
                {% endfor %}
            </div>

            <div class="secao-sobreaviso-box">
                <h4 style="margin: 0 0 10px 0; color: #d35400;">⚠️ SUPORTE INTERNO E SOBREAVISO</h4>
                
                <div class="grid-sobreaviso-apoio">
                    <div class="subcoluna-box">
                        <div class="subcoluna-title" style="color: #c0392b;">🚨 SOBREAVISO</div>
                        <div class="coluna-turno" data-horario="Sobreaviso" ondragover="allowDrop(event)" ondragleave="dragLeave(event)" ondrop="drop(event)" style="min-height: 100px;">
                            {% for e in escala_sabados %}
                                {% if e[4] == 'Sobreaviso' or 'Sobreaviso' in (e[5] or '') %}
                                    <div class="card-tec eq-{{ e[6] }}" id="card-escala-{{ e[0] }}" {% if pode_editar_horarios() %}draggable="true"{% endif %} ondragstart="drag(event)" ondragend="dragEnd(event)" data-id="{{ e[0] }}">
                                        <img src="{{ e[7] or '/static/avatar-padrao.svg' }}" class="card-avatar">
                                        <div class="card-info">
                                            <div class="card-nome">{{ e[3] }}</div>
                                            <div class="card-obs">{{ e[5] or 'Sobreaviso Oficial' }}</div>
                                        </div>
                                        {% if pode_editar_horarios() %}
                                            <div class="acoes-container">
                                                <a href="/horarios/editar_item_escala/{{ e[0] }}" class="btn-icon btn-icon-warning" title="Editar Item" aria-label="Editar item da escala"><svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M11 4H4a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7"></path><path d="M18.5 2.5a2.121 2.121 0 0 1 3 3L12 15l-4 1 1-4 9.5-9.5z"></path></svg></a>
                                                <form action="/horarios/excluir_escala_sabado/{{ e[0] }}" method="POST" class="form-inline"><input type="hidden" name="csrf_token" value="{{ csrf_token() }}"><button type="submit" class="btn-icon btn-icon-danger" onclick="return confirm('Remover item?')" aria-label="Excluir item da escala"><svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="3 6 5 6 21 6"></polyline><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"></path></svg></button></form>
                                            </div>
                                        {% endif %}
                                    </div>
                                {% endif %}
                            {% endfor %}
                        </div>
                    </div>

                    <div class="subcoluna-box">
                        <div class="subcoluna-title" style="color: #27ae60;">🛠️ APOIO FIXO (DEV/COM/FIN)</div>
                        <div class="coluna-turno" data-horario="08:00 - 12:00" ondragover="allowDrop(event)" ondragleave="dragLeave(event)" ondrop="drop(event)" style="min-height: 100px;">
                            {% for e in escala_sabados %}
                                {% if 'Apoio Fixo' in (e[5] or '') %}
                                    <div class="card-tec eq-{{ e[6] }}" id="card-escala-{{ e[0] }}" {% if pode_editar_horarios() %}draggable="true"{% endif %} ondragstart="drag(event)" ondragend="dragEnd(event)" data-id="{{ e[0] }}">
                                        <img src="{{ e[7] or '/static/avatar-padrao.svg' }}" class="card-avatar">
                                        <div class="card-info">
                                            <div class="card-nome">{{ e[3] }}</div>
                                            <div class="card-obs">{{ e[4] }} - {{ e[5] }}</div>
                                        </div>
                                        {% if pode_editar_horarios() %}
                                            <div class="acoes-container">
                                                <a href="/horarios/editar_item_escala/{{ e[0] }}" class="btn-icon btn-icon-warning" title="Editar Item" aria-label="Editar item da escala"><svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M11 4H4a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7"></path><path d="M18.5 2.5a2.121 2.121 0 0 1 3 3L12 15l-4 1 1-4 9.5-9.5z"></path></svg></a>
                                                <form action="/horarios/excluir_escala_sabado/{{ e[0] }}" method="POST" class="form-inline"><input type="hidden" name="csrf_token" value="{{ csrf_token() }}"><button type="submit" class="btn-icon btn-icon-danger" onclick="return confirm('Remover item?')" aria-label="Excluir item da escala"><svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="3 6 5 6 21 6"></polyline><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"></path></svg></button></form>
                                            </div>
                                        {% endif %}
                                    </div>
                                {% endif %}
                            {% endfor %}
                        </div>
                    </div>
                </div>
            </div>
            {% endif %}
        </div>

    </div>

    <!-- 2. COBERTURA DE ATENDIMENTO -->
    <div class="card" id="secao-cobertura">
        <div class="section-header">
            <h3>📊 Cobertura de Atendimento</h3>
            <form action="/horarios#secao-cobertura" method="GET" class="d-flex gap-2 items-center">
                {% if data_filtro_sabado %}<input type="hidden" name="data_filtro_sabado" value="{{ data_filtro_sabado }}">{% endif %}
                <label>📅 <strong>Consultar dia:</strong></label>
                <input type="date" name="data_cobertura" value="{{ data_cobertura or '' }}" onchange="this.form.submit()" class="form-control" style="width: auto;">
                {% if data_cobertura %}
                    <a href="/horarios#secao-cobertura" class="btn btn-danger btn-sm">Limpar</a>
                {% endif %}
            </form>
        </div>

        {% if feriado_cobertura %}
            {% if feriado_cobertura.tipo == 'feriado_sem_expediente' %}
                <div class="info-box info-box-primary" style="margin-bottom: 10px; background-color: #f0fdf4; border: 1px solid #86efac; color: #166534;">
                    🏖️ <strong>Feriado (Sem Expediente):</strong> {{ feriado_cobertura.nome }} ({{ data_cobertura_formatada }}). Toda a equipe está de folga hoje.
                </div>
            {% elif feriado_cobertura.tipo == 'feriado_escala_reduzida' %}
                <div class="info-box info-box-primary" style="margin-bottom: 10px; background-color: #fefce8; border: 1px solid #fde047; color: #854d0e;">
                    ⚡ <strong>Feriado em Escala Reduzida (Plantão):</strong> {{ feriado_cobertura.nome }} ({{ data_cobertura_formatada }}){% if feriado_cobertura.hora_inicio %} — Plantão das {{ feriado_cobertura.hora_inicio }} às {{ feriado_cobertura.hora_fim }}{% endif %}. Apenas os colaboradores escalados no evento participam do atendimento.
                </div>
            {% endif %}
        {% elif data_cobertura %}
            <div class="info-box info-box-primary" style="margin-bottom: 10px;">
                ℹ️ Exibindo cobertura para o dia <strong>{{ data_cobertura_formatada }}</strong>.
            </div>
        {% endif %}

        <div class="grid-cobertura">
            {% for c in cobertura %}
                <div class="card-cobertura-slot cov-{{ c.alerta }}">
                    <div class="slot-hora">{{ c.faixa }}</div>
                    <div class="slot-qtd">{{ c.quantidade }} presente(s)</div>
                    <div class="avatars-container">
                        {% if c.atendentes %}
                            {% for at in c.atendentes %}
                                <button type="button" class="avatar-item foto-cobertura{% if at.aniversariante %} aniversariante{% endif %}" title="{{ at.nome }}{% if at.aniversariante %} — Aniversariante do dia! 🎂{% endif %}" aria-label="Ampliar foto de {{ at.nome }}{% if at.aniversariante %}, aniversariante do dia{% endif %}">
                                    <img src="{{ at.foto }}" class="avatar-img" alt="{{ at.nome }}">
                                    {% if at.aniversariante %}<span class="aniversario-icone" aria-hidden="true">🎂</span>{% endif %}
                                </button>
                            {% endfor %}
                        {% elif c.sem_expediente %}
                            <span style="color: #64748b; font-size:0.7em; font-weight: bold;">🏖️ FOLGA</span>
                        {% else %}
                            <span style="color: #78281f; font-size:0.7em; font-weight: bold;">⚠️ VAZIO</span>
                        {% endif %}
                    </div>
                </div>
            {% endfor %}
        </div>
    </div>

    <!-- 3. ESCALA DE SOBREAVISO AOS DOMINGOS (TEF) -->
    <div class="card" id="secao-escala-domingo">
        <div class="section-header d-flex justify-between items-center flex-wrap gap-2">
            <h3>📱 Escala de Sobreaviso aos Domingos (Plantão TEF)</h3>
            <button onclick="window.print()" class="btn btn-export btn-sm">🖨️ Imprimir Escala</button>
        </div>

        <div class="info-box info-box-primary d-flex flex-wrap justify-between items-center gap-3">
            <form action="/horarios#secao-escala-domingo" method="GET" class="d-flex gap-2 items-center flex-wrap">
                <label>🔍 <strong>Filtrar Período:</strong></label>
                <input type="date" name="data_inicio_domingo" value="{{ data_inicio_domingo }}" class="form-control" style="width: auto;" title="Data inicial">
                <span>até</span>
                <input type="date" name="data_fim_domingo" value="{{ data_fim_domingo }}" class="form-control" style="width: auto;" title="Data final">
                <button type="submit" class="btn btn-primary">Filtrar</button>
                <a href="/horarios#secao-escala-domingo" class="btn btn-success" title="Exibir os próximos domingos">Próximos Domingos</a>
                <a href="/horarios?modo_domingo=passados#secao-escala-domingo" class="btn btn-secondary">Passados</a>
                <a href="/horarios?modo_domingo=todos#secao-escala-domingo" class="btn btn-secondary">Histórico Completo</a>
            </form>
        </div>

        {% if pode_editar_horarios() %}
            <div style="background: var(--cor-superficie); border: 1px solid var(--cor-borda); border-radius: var(--raio-md); padding: var(--space-3); margin-top: 15px;">
                <div class="d-flex flex-wrap gap-4">
                    <!-- Gerador Automático de Rodízio -->
                    <div style="flex: 1; min-width: min(300px, 100%); border-right: 1px solid var(--cor-borda); padding-right: 15px;">
                        <h4 style="margin: 0 0 8px; font-size: 0.95rem; color: #d35400;">⚡ Gerar Lançamento do Rodízio Automático (TEF)</h4>
                        <form action="/horarios/gerar_sugestao_domingo" method="POST" class="d-flex flex-wrap gap-2 items-end">
                            <input type="hidden" name="csrf_token" value="{{ csrf_token() }}">
                            <div>
                                <label class="form-label" style="font-size: 0.8rem;">A partir do Domingo</label>
                                <input type="date" name="data_inicio_gerar" value="{{ proximo_domingo_iso }}" required class="form-control form-control-sm" style="width: auto;">
                            </div>
                            <div>
                                <label class="form-label" style="font-size: 0.8rem;">Quantidade</label>
                                <select name="qtd_domingos" class="form-select form-select-sm" style="width: auto;">
                                    <option value="1">1 Domingo</option>
                                    <option value="4" selected>Próximos 4 Domingos</option>
                                    <option value="8">Próximos 8 Domingos</option>
                                    <option value="12">Próximos 12 Domingos</option>
                                </select>
                            </div>
                            <button type="submit" class="btn btn-success btn-sm">⚡ Gerar Rodízio</button>
                        </form>
                        <small style="color: var(--cor-texto-suave); display: block; margin-top: 6px;">
                            Escala automaticamente em ciclo contínuo os funcionários marcados com <em>Sobreaviso TEF</em> no cadastro, pulando quem estiver de férias/ausência.
                        </small>
                    </div>

                    <!-- Lançamento / Ajuste Manual -->
                    <div style="flex: 1; min-width: min(300px, 100%);">
                        <h4 style="margin: 0 0 8px; font-size: 0.95rem; color: var(--cor-primaria);">➕ Lançar / Encaixar Manualmente</h4>
                        <form action="/horarios/adicionar_item_escala_domingo" method="POST" class="d-flex flex-wrap gap-2 items-end">
                            <input type="hidden" name="csrf_token" value="{{ csrf_token() }}">
                            <div>
                                <label class="form-label" style="font-size: 0.8rem;">Domingo</label>
                                <input type="date" name="data_domingo" value="{{ proximo_domingo_iso }}" required class="form-control form-control-sm" style="width: auto;">
                            </div>
                            <div>
                                <label class="form-label" style="font-size: 0.8rem;">Funcionário</label>
                                <select name="funcionario_id" required class="form-select form-select-sm" style="width: auto; max-width: 200px;">
                                    <option value="">Selecione...</option>
                                    <optgroup label="📱 Participam do Sobreaviso TEF">
                                        {% for f in funcionarios if f[11] == 1 and f[14] == 1 %}
                                             <option value="{{ f[0] }}">{{ f[1] }}</option>
                                        {% endfor %}
                                    </optgroup>
                                    <optgroup label="Outros Colaboradores Ativos">
                                        {% for f in funcionarios if f[11] == 1 and f[14] == 0 %}
                                            <option value="{{ f[0] }}">{{ f[1] }}</option>
                                        {% endfor %}
                                    </optgroup>
                                </select>
                            </div>
                            <div>
                                <label class="form-label" style="font-size: 0.8rem;">Obs (Opcional)</label>
                                <input type="text" name="observacao" value="Sobreaviso TEF" class="form-control form-control-sm" style="width: 140px;">
                            </div>
                            <button type="submit" class="btn btn-primary btn-sm">Salvar</button>
                        </form>
                    </div>
                </div>
            </div>
        {% endif %}

        {% if escala_domingos %}
            <div style="display: grid; grid-template-columns: repeat(auto-fill, minmax(290px, 1fr)); gap: 14px; margin-top: 15px;">
                {% for d in escala_domingos %}
                    <div class="card-tec" style="border-left-color: #e67e22; flex-direction: column; align-items: stretch; padding: 12px 14px; margin-bottom: 0;">
                        <div style="display: flex; justify-content: space-between; align-items: center; border-bottom: 1px solid var(--cor-borda); padding-bottom: 6px; margin-bottom: 8px;">
                            <div style="font-weight: 700; color: #d35400; font-size: 0.98rem; display: flex; align-items: center; gap: 6px;">
                                <span data-domingo="{{ d[1] }}">📅 {{ d[2] }}</span>
                            </div>
                            {% if d[1] == proximo_domingo_iso %}
                                <span class="badge" style="background: #27ae60; color: #fff; font-size: 0.7rem; padding: 3px 6px;">Próximo Domingo</span>
                            {% endif %}
                        </div>
                        <div style="display: flex; align-items: center; gap: 12px;">
                            <img src="{{ d[7] or '/static/avatar-padrao.svg' }}" class="card-avatar" style="width: 44px; height: 44px; border-radius: 50%; object-fit: cover;">
                            <div style="flex: 1; min-width: 0;">
                                <div style="font-weight: 600; font-size: 1rem; white-space: nowrap; overflow: hidden; text-overflow: ellipsis;" title="{{ d[3] }}">{{ d[3] }}</div>
                                <div style="font-size: 0.8rem; color: var(--cor-texto-suave);">{{ d[4] }}</div>
                                <div style="margin-top: 4px;">
                                    <span class="badge" style="background: #fff8e7; color: #b7791f; border: 1px solid #f39c12; font-size: 0.75rem; padding: 2px 6px;">
                                        📱 {{ d[5] or 'Sobreaviso TEF' }}
                                    </span>
                                </div>
                                {% if d[6] and d[6] != 'Sobreaviso TEF' and d[6] != 'Sobreaviso TEF (Rodízio)' %}
                                    <div style="font-size: 0.76rem; color: var(--cor-texto-suave); margin-top: 3px; font-style: italic;">{{ d[6] }}</div>
                                {% endif %}
                            </div>
                            {% if pode_editar_horarios() %}
                                <div style="display: flex; gap: 4px; align-items: center;">
                                    <a href="/horarios/editar_item_escala_domingo/{{ d[0] }}" class="btn-icon btn-icon-warning" title="Editar Plantão" aria-label="Editar escala de domingo">
                                        <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M11 4H4a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7"></path><path d="M18.5 2.5a2.121 2.121 0 0 1 3 3L12 15l-4 1 1-4 9.5-9.5z"></path></svg>
                                    </a>
                                    <form action="/horarios/excluir_escala_domingo/{{ d[0] }}" method="POST" class="form-inline">
                                        <input type="hidden" name="csrf_token" value="{{ csrf_token() }}">
                                        <button type="submit" class="btn-icon btn-icon-danger" onclick="return confirm('Remover escala deste domingo?')" title="Remover" aria-label="Remover escala">
                                            <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="3 6 5 6 21 6"></polyline><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"></path></svg>
                                        </button>
                                    </form>
                                </div>
                            {% endif %}
                        </div>
                    </div>
                {% endfor %}
            </div>
        {% else %}
            <div class="alert alert-info" style="margin-top: 15px; background: #fdfefe; border-left: 4px solid #3498db; padding: 14px 18px;">
                <p style="margin: 0; font-weight: 500;">Nenhum plantão de Sobreaviso para TEF encontrado para o período filtrado.</p>
                {% if pode_editar_horarios() %}
                    <p style="margin: 6px 0 0; font-size: 0.88rem; color: var(--cor-texto-suave);">
                        Utilize a opção acima <strong>⚡ Gerar Rodízio Automático</strong> para montar a escala para os próximos domingos, ou lance manualmente.
                    </p>
                {% endif %}
            </div>
        {% endif %}
    </div>

    <!-- 3. AUSÊNCIAS, FÉRIAS E LICENÇAS -->
    <div class="card" id="secao-ausencias">
        <div class="section-header">
            <h3>🏖️ Ausências, Férias e Licenças</h3>
            <span class="text-muted" style="font-size: 0.85em; font-weight: bold;">{{ 'Resultados do filtro' if filtro_ausencias else 'Ausências vigentes e futuras' }}</span>
        </div>

        {% if pode_editar_horarios() %}
            <form action="/horarios/salvar_ausencia" method="POST" class="form-grid" style="margin-bottom: 20px;">
                <input type="hidden" name="csrf_token" value="{{ csrf_token() }}">
                <fieldset class="selecao-ausentes" data-selecao-ausentes>
                    <legend>Funcionários ausentes</legend>
                    <div class="selecao-toolbar">
                        <small id="ausentes-contagem" aria-live="polite">Nenhum selecionado</small>
                        <span class="d-flex gap-2">
                            <button type="button" class="btn btn-secondary btn-sm" data-ausentes-todos>Selecionar todos</button>
                            <button type="button" class="btn btn-secondary btn-sm" data-ausentes-limpar>Limpar</button>
                        </span>
                    </div>
                    <div class="lista-ausentes" role="group" aria-describedby="ausentes-contagem">
                        {% for f in funcionarios %}{% if f[11] == 1 %}<label class="opcao-ausente"><input type="checkbox" name="funcionario_id" value="{{ f[0] }}"> <span>{{ f[1] }}</span></label>{% endif %}{% endfor %}
                    </div>
                    <small class="text-muted">Marque um ou mais funcionários. Um único lançamento cria a ausência para todos os marcados.</small>
                </fieldset>
                <input type="text" name="motivo" placeholder="Motivo (Férias, Atestado, Licença...)" required class="form-control">
                <div>
                    <label class="form-label">Data Início:</label>
                    <input type="date" name="data_inicio" required class="form-control">
                </div>
                <div>
                    <label class="form-label">Hora Início (Opcional):</label>
                    <input type="time" name="hora_inicio" class="form-control">
                </div>
                <div>
                    <label class="form-label">Data Fim:</label>
                    <input type="date" name="data_fim" required class="form-control">
                </div>
                <div>
                    <label class="form-label">Hora Fim (Opcional):</label>
                    <input type="time" name="hora_fim" class="form-control">
                </div>
                <button type="submit" class="btn btn-admin">Cadastrar Ausência</button>
            </form>
            <script>
            (function () {
                var caixa = document.querySelector('[data-selecao-ausentes]');
                if (!caixa) return;
                var form = caixa.closest('form');
                var marcas = Array.prototype.slice.call(caixa.querySelectorAll('input[type=checkbox]'));
                var contagem = document.getElementById('ausentes-contagem');
                function atualizar() {
                    var n = marcas.filter(function (m) { return m.checked; }).length;
                    contagem.textContent = n === 0 ? 'Nenhum selecionado' : (n === 1 ? '1 selecionado' : n + ' selecionados');
                    if (marcas[0]) marcas[0].setCustomValidity(n === 0 ? 'Selecione pelo menos um funcionário.' : '');
                }
                caixa.querySelector('[data-ausentes-todos]').addEventListener('click', function () { marcas.forEach(function (m) { m.checked = true; }); atualizar(); });
                caixa.querySelector('[data-ausentes-limpar]').addEventListener('click', function () { marcas.forEach(function (m) { m.checked = false; }); atualizar(); });
                marcas.forEach(function (m) { m.addEventListener('change', atualizar); });
                form.addEventListener('submit', function (e) { atualizar(); if (!form.checkValidity()) { e.preventDefault(); form.reportValidity(); } });
                atualizar();
            })();
            </script>
        {% endif %}

        <form action="/horarios#secao-ausencias" method="GET" class="form-grid">
            <label class="form-label">Início do período <input type="date" name="ausencia_inicio" value="{{ ausencia_inicio }}" class="form-control"></label>
            <label class="form-label">Fim do período <input type="date" name="ausencia_fim" value="{{ ausencia_fim }}" class="form-control"></label>
            <label class="form-label">Motivo <select name="ausencia_motivo" class="form-select">
                <option value="">Todos os motivos</option>
                {% for motivo in motivos_ausencias %}<option value="{{ motivo }}" {% if motivo == ausencia_motivo %}selected{% endif %}>{{ motivo }}</option>{% endfor %}
            </select></label>
            <button class="btn btn-bancos" type="submit">Filtrar ausências</button>
            <a href="/horarios#secao-ausencias" class="btn btn-secondary">Limpar filtros</a>
            {% if pode_editar_horarios() %}
            <a href="{{ url_for('horarios.exportar_ausencias', ausencia_inicio=ausencia_inicio, ausencia_fim=ausencia_fim, ausencia_motivo=ausencia_motivo) }}" class="btn btn-secondary">📥 Exportar Ausências (Excel)</a>
            {% endif %}
        </form>
        <div class="lista-rolagem" tabindex="0" role="region" aria-label="Lista com rolagem"><table>
            <thead>
                <tr>
                    <th>Técnico</th>
                    <th>Motivo</th>
                    <th>Data Início</th>
                    <th>Hora Início</th>
                    <th>Data Fim</th>
                    <th>Hora Fim</th>
                    {% if pode_editar_horarios() %}<th class="col-acoes">Ações</th>{% endif %}
                </tr>
            </thead>
            <tbody>
                {% for a in ausencias %}
                <tr>
                    <td><strong>{{ a[1] }}</strong></td>
                    <td>{{ a[2] }}</td>
                    <td>{{ a[3] }}</td>
                    <td>{{ a[5] or 'Dia Todo' }}</td>
                    <td>{{ a[4] }}</td>
                    <td>{{ a[6] or 'Dia Todo' }}</td>
                    {% if pode_editar_horarios() %}
                    <td class="col-acoes">
                        {% if a[0] is none %}
                        <span class="text-muted">Automática da escala</span>
                        {% else %}
                        <div class="acoes-container">
                            <a href="/horarios/editar_ausencia/{{ a[0] }}" class="btn btn-edit btn-sm">✏️ Editar</a>
                            <form action="/horarios/excluir_ausencia/{{ a[0] }}" method="POST" class="form-inline"><input type="hidden" name="csrf_token" value="{{ csrf_token() }}"><button type="submit" class="btn btn-delete btn-sm" onclick="return confirm('Deseja excluir a ausência de {{ a[1] }} ({{ a[2] }})?')" title="Excluir ausência" aria-label="Excluir ausência">❌</button></form>
                        </div>
                        {% endif %}
                    </td>
                    {% endif %}
                </tr>
                {% else %}
                <tr>
                    <td colspan="7" style="text-align: center; color: #777;">Nenhuma ausência encontrada para este período ou motivo.</td>
                </tr>
                {% endfor %}
            </tbody>
        </table></div>
    </div>

    {% include 'eventos.html' %}

    <!-- 4. EQUIPE E JORNADAS CADASTRADAS -->
    <div class="card" id="secao-equipe">
        <div class="section-header">
            <h3>👥 Equipe e Jornadas Cadastradas</h3>
        </div>
        <div class="lista-rolagem" tabindex="0" role="region" aria-label="Lista com rolagem"><table id="tabela-equipe">
            <thead>
                <tr>
                    <th onclick="ordenarTabela('tabela-equipe', 0)" style="cursor: pointer;">Status ↕</th>
                    <th onclick="ordenarTabela('tabela-equipe', 1)" style="cursor: pointer;">Prioridade ↕</th>
                    <th onclick="ordenarTabela('tabela-equipe', 2)" style="cursor: pointer;">Nome ↕</th>
                    <th onclick="ordenarTabela('tabela-equipe', 3)" style="cursor: pointer;">Cargo ↕</th>
                    <th onclick="ordenarTabela('tabela-equipe', 4)" style="cursor: pointer;">Jornada / Horário ↕</th>
                    <th onclick="ordenarTabela('tabela-equipe', 5)" style="cursor: pointer;">Equipe ↕</th>
                    <th onclick="ordenarTabela('tabela-equipe', 6)" style="cursor: pointer;">Tipo no Sábado ↕</th>
                    <th onclick="ordenarTabela('tabela-equipe', 7)" style="cursor:pointer;">Aniversário ↕</th>
                    <th onclick="ordenarTabela('tabela-equipe', 8)" style="cursor:pointer;">TEF (Dom) ↕</th>
                    {% if pode_editar_horarios() %} <th class="col-acoes">Ações</th> {% endif %}
                </tr>
            </thead>
            <tbody>
                {% for f in funcionarios if f[11] == 1 or eh_usuario_master() %}
                <tr class="{% if f[11] == 0 %}tr-inativo{% endif %}">
                    <td>
                        {% if f[11] == 1 %}
                            <span class="badge-verde" style="font-size:0.75em;">ATIVO</span>
                        {% else %}
                            <span class="badge-inativo">INATIVO</span>
                        {% endif %}
                    </td>
                    <td><span class="badge-prio">{{ f[8] or 'P1' }}</span></td>
                    <td>
                        <div style="display:flex; align-items:center; gap:8px;">
                            <img src="{{ f[10] or '/static/avatar-padrao.svg' }}" style="width:32px; height:32px; border-radius:50%; object-fit:cover;">
                            <strong>{{ f[1] }}</strong>
                        </div>
                    </td>
                    <td>{{ f[6] or 'Não definido' }}</td>
                    <td style="white-space: nowrap;">{{ (f[7] or 'Não definida')|replace('(Almoço ', '(')|replace('(almoço ', '(') }}</td>
                    <td>
                        {% if f[4] == 'Amarela' %}<span class="badge-amarela">Amarela</span>
                        {% elif f[4] == 'Verde' %}<span class="badge-verde">Verde</span>
                        {% else %}<span class="badge-prio">{{ f[4] or 'Sem Equipe' }}</span>{% endif %}
                    </td>
                    <td>
                        {% if f[12] == 1 %}Nenhum — não trabalha aos sábados
                        {% elif f[9] == 1 %}⚠️ <strong>Sobreaviso</strong>
                        {% elif f[5] == 1 %}🛠️ Apoio Fixo (8h-12h)
                        {% else %}🔄 Rodízio Normal{% endif %}
                    </td>
                    <td data-sort="{{ (f[13][3:5] ~ f[13][:2]) if f[13] else '9999' }}">{{ f[13] or 'Não informada' }}</td>
                    <td>
                        {% if f[14] == 1 %}
                            <span class="badge" style="background:#e67e22; color:#fff; font-size:0.8em; padding:3px 7px; border-radius:4px;" title="Participa do Sobreaviso aos Domingos (TEF)">📱 Sim (TEF)</span>
                        {% else %}
                            <span style="color:var(--cor-texto-suave); opacity:0.5;">-</span>
                        {% endif %}
                    </td>
                    {% if pode_editar_horarios() %}
                    <td class="col-acoes">
                        <div class="acoes-container">
                            <a href="/horarios/editar_funcionario/{{ f[0] }}" class="btn btn-edit btn-sm">✏️ Editar</a>
                            <form action="/horarios/excluir_funcionario/{{ f[0] }}" method="POST" class="form-inline"><input type="hidden" name="csrf_token" value="{{ csrf_token() }}"><button type="submit" class="btn btn-delete btn-sm" onclick="return confirm('Excluir permanentemente?')" aria-label="Excluir funcionário">❌</button></form>
                        </div>
                    </td>
                    {% endif %}
                </tr>
                {% endfor %}
            </tbody>
        </table></div>

        {% if pode_editar_horarios() %}
            <div class="d-flex gap-2 flex-wrap" style="margin-top: var(--space-4);">
                <a href="{{ url_for('horarios.novo_funcionario') }}" class="btn btn-admin">➕ Cadastrar novo funcionário</a>
            </div>
        {% endif %}
    </div>

    <!-- AJUSTE TEMPORÁRIO DE JORNADA -->
    <div class="card" id="secao-ajustes-jornada">
        <div class="section-header">
            <h3>⏱️ Ajuste temporário de jornada</h3>
            <span class="text-muted" style="font-size: 0.85em; font-weight: bold;">Vigentes e futuros</span>
        </div>
        <p class="text-muted" style="font-size: 0.88em; margin-top: 0;">Muda o horário de trabalho ou de almoço de um funcionário em um dia ou período (início e fim inclusive), sem alterar o cadastro nem exigir troca. Vale só de segunda a sexta: sábados e domingos seguem as escalas próprias. Ausências e feriados continuam prevalecendo na cobertura.</p>
        {% if pode_editar_horarios() %}
        <form action="/horarios/ajuste_jornada" method="POST" class="form-grid" data-form-ajuste-jornada style="margin-bottom: 16px;">
            <input type="hidden" name="csrf_token" value="{{ csrf_token() }}">
            <label class="form-label">Funcionário <select name="funcionario_id" required class="form-select" data-ajuste-funcionario>
                <option value="">Selecione...</option>
                {% for f in funcionarios if f[11] == 1 %}{% set ju = jornadas_usuais.get(f[0]) %}<option value="{{ f[0] }}"{% if ju %} data-entrada="{{ ju.entrada }}" data-almoco-inicio="{{ ju.almoco_inicio }}" data-almoco-fim="{{ ju.almoco_fim }}" data-saida="{{ ju.saida }}"{% endif %}>{{ f[1] }}</option>{% endfor %}
            </select></label>
            <label class="form-label">Início <input type="date" name="data_inicio" required class="form-control"></label>
            <label class="form-label">Fim (inclusive) <input type="date" name="data_fim" required class="form-control"></label>
            <label class="form-label">Entrada <input type="time" name="entrada" required class="form-control"></label>
            <label class="form-label">Saída para almoço (opcional) <input type="time" name="almoco_inicio" class="form-control"></label>
            <label class="form-label">Volta do almoço (opcional) <input type="time" name="almoco_fim" class="form-control"></label>
            <label class="form-label">Saída <input type="time" name="saida" required class="form-control"></label>
            <label class="form-label">Motivo <input name="motivo" maxlength="500" required placeholder="Ex.: consulta, curso, compensação" class="form-control"></label>
            <button type="submit" class="btn btn-admin">Salvar ajuste</button>
        </form>
        <p class="text-muted" style="font-size: 0.82em; margin-top: -8px;">Ao escolher o funcionário, os horários são preenchidos com a jornada usual dele; altere só o que muda (por exemplo, apenas o almoço). Sem almoço, deixe os dois campos de almoço em branco.</p>
        <script>
        (function () {
            var form = document.querySelector('[data-form-ajuste-jornada]');
            if (!form) return;
            var sel = form.querySelector('[data-ajuste-funcionario]');
            var campos = {entrada: 'entrada', almocoInicio: 'almoco_inicio', almocoFim: 'almoco_fim', saida: 'saida'};
            var ini = form.querySelector('[name=data_inicio]'), fim = form.querySelector('[name=data_fim]');
            sel.addEventListener('change', function () {
                var op = sel.options[sel.selectedIndex];
                Object.keys(campos).forEach(function (k) {
                    var v = op && op.dataset[k];
                    if (v !== undefined) form.querySelector('[name=' + campos[k] + ']').value = v;
                });
            });
            ini.addEventListener('change', function () { if (!fim.value || fim.value < ini.value) fim.value = ini.value; fim.min = ini.value; });
        })();
        </script>
        {% endif %}
        <div class="lista-rolagem" tabindex="0" role="region" aria-label="Ajustes temporários de jornada">
        <table><thead><tr><th>Funcionário</th><th>Início</th><th>Fim</th><th>Horário</th><th>Motivo</th>{% if pode_editar_horarios() %}<th>Ações</th>{% endif %}</tr></thead><tbody>
        {% for a in ajustes_jornada %}<tr data-ajuste-id="{{ a[0] }}"><td>{{ a[1] }}</td><td>{{ a[2][8:10] }}/{{ a[2][5:7] }}/{{ a[2][:4] }}</td><td>{{ a[3][8:10] }}/{{ a[3][5:7] }}/{{ a[3][:4] }}</td>
            <td style="white-space: nowrap;">{% if a[6] and a[7] %}{{ a[4] }} - {{ a[5] }} / {{ a[6] }} - {{ a[7] }}{% else %}{{ a[4] }} - {{ a[5] }} (sem almoço){% endif %}</td><td>{{ a[8] }}</td>
            {% if pode_editar_horarios() %}<td><form action="/horarios/excluir_ajuste_jornada/{{ a[0] }}" method="POST" class="form-inline"><input type="hidden" name="csrf_token" value="{{ csrf_token() }}"><button type="submit" class="btn btn-delete btn-sm" onclick="return confirm('Remover este ajuste de jornada?')" aria-label="Remover ajuste de {{ a[1] }}">Remover</button></form></td>{% endif %}</tr>
        {% else %}<tr><td colspan="6" class="text-muted">Nenhum ajuste temporário vigente ou futuro.</td></tr>{% endfor %}
        </tbody></table></div>
    </div>

    <!-- 5. TROCAS E CONSULTA DE DIAS TRABALHADOS -->
    <div class="card" id="secao-trocas">
        <div class="section-header">
            <h3>🔄 Registros de Trocas e Consulta de Dias Trabalhados</h3>
        </div>
        <form action="/horarios#secao-trocas" method="GET" class="d-flex gap-2 flex-wrap" style="margin-bottom: 15px;">
            <label class="form-label">Data das trocas <input type="date" name="data_trocas" value="{{ data_trocas }}" class="form-control"></label>
            <select name="busca_funcionario" class="form-select" style="width: auto;">
                <option value="">Filtrar Histórico por Funcionário...</option>
                {% for f in funcionarios %}
                    <option value="{{ f[0] }}" {% if busca_func_id == f[0]|string %}selected{% endif %}>{{ f[1] }}</option>
                {% endfor %}
            </select>
            <button type="submit" class="btn btn-bancos">🔍 Consultar Histórico</button>
            {% if busca_func_id or data_trocas %}<a href="/horarios#secao-trocas" class="btn btn-danger">Limpar Filtro</a>{% endif %}
        </form>

        {% if pode_editar_horarios() %}
            <h4>➕ Trocar horários em uma data</h4>
            <form action="/horarios/registrar_troca" method="POST" class="form-grid">
                <input type="hidden" name="csrf_token" value="{{ csrf_token() }}">
                <input type="date" name="data_sabado" value="{{ data_cobertura }}" aria-label="Data da troca" required class="form-control">
                <select name="substituido_id" required class="form-select">
                    <option value="">Primeiro funcionário...</option>
                    {% for f in funcionarios if f[11] == 1 %}<option value="{{ f[0] }}">{{ f[1] }}</option>{% endfor %}
                </select>
                <select name="substituto_id" required class="form-select">
                    <option value="">Trocar com...</option>
                    {% for f in funcionarios if f[11] == 1 %}<option value="{{ f[0] }}">{{ f[1] }}</option>{% endfor %}
                </select>
                <input type="text" name="motivo" placeholder="Motivo da troca" class="form-control">
                <button type="submit" class="btn btn-admin">Salvar Troca</button>
            </form>
            <p class="text-muted" style="font-size: 0.85em;">A troca vale apenas para essa data. Aos sábados, se o segundo funcionário estiver de folga, ele assume o turno do primeiro; se ambos estiverem escalados, os turnos são trocados. A cobertura usa os horários resultantes e mantém as ausências registradas.</p>
        {% endif %}

        <h4>Substituição de atribuições por período (segunda a sexta)</h4>
        <p>O substituto assume o cargo e a jornada do titular no período informado. Ao terminar, volta automaticamente às atribuições habituais. Cadastre também a ausência do titular em Ausências. Os sábados seguem a escala normal.</p>
        {% if pode_editar_horarios() %}
        <form action="/horarios/substituicao_periodo" method="POST" class="form-grid">
            <input type="hidden" name="csrf_token" value="{{ csrf_token() }}">
            <label class="form-label">Titular <select name="titular_id" required class="form-select"><option value="">Selecione...</option>{% for f in funcionarios if f[11] == 1 %}<option value="{{ f[0] }}">{{ f[1] }}</option>{% endfor %}</select></label>
            <label class="form-label">Substituto <select name="substituto_id" required class="form-select"><option value="">Selecione...</option>{% for f in funcionarios if f[11] == 1 %}<option value="{{ f[0] }}">{{ f[1] }}</option>{% endfor %}</select></label>
            <label class="form-label">Início <input type="date" name="data_inicio" required class="form-control"></label>
            <label class="form-label">Fim (inclusive) <input type="date" name="data_fim" required class="form-control"></label>
            <input name="motivo" placeholder="Motivo da substituição" maxlength="500" required class="form-control">
            <button class="btn btn-admin" type="submit">Cadastrar substituição</button>
        </form>
        {% endif %}
        <div class="lista-rolagem" tabindex="0" role="region" aria-label="Substituições por período">
        <table><thead><tr><th>Titular</th><th>Substituto</th><th>Início</th><th>Fim</th><th>Motivo</th>{% if pode_editar_horarios() %}<th>Ações</th>{% endif %}</tr></thead><tbody>
        {% for s in substituicoes %}<tr><td>{{ s[1] }}</td><td>{{ s[2] }}</td><td>{{ s[3][8:10] }}/{{ s[3][5:7] }}/{{ s[3][:4] }}</td><td>{{ s[4][8:10] }}/{{ s[4][5:7] }}/{{ s[4][:4] }}</td><td>{{ s[5] }}</td>
        {% if pode_editar_horarios() %}<td><form action="/horarios/excluir_substituicao/{{ s[0] }}" method="POST" class="form-inline"><input type="hidden" name="csrf_token" value="{{ csrf_token() }}"><button type="submit" class="btn btn-delete btn-sm" onclick="return confirm('Excluir esta substituição?')" aria-label="Excluir substituição">Excluir</button></form></td>{% endif %}</tr>
        {% else %}<tr><td colspan="6" class="text-muted">Nenhuma substituição cadastrada.</td></tr>{% endfor %}
        </tbody></table></div>

        <h4 style="margin-top: 15px;">Histórico de Trocas Cadastradas</h4>
        <div class="lista-rolagem" tabindex="0" role="region" aria-label="Lista com rolagem"><table>
            <thead>
                <tr>
                    <th>Data</th>
                    <th>Funcionário</th>
                    <th>Troca com / Ajuste</th>
                    <th>Motivo</th><th>Horários e registro</th>
                </tr>
            </thead>
            <tbody>
                {% for t in trocas %}
                <tr>
                    <td><strong>{{ t[1] }}</strong></td>
                    <td style="color: #c0392b;">{{ t[2] }}</td>
                    <td style="color: #27ae60;"><strong>{{ t[3] }}</strong></td>
                    <td>{{ t[4] or '-' }}</td><td>{{ t[5] or 'Registro anterior: sem aplicação automática à cobertura.' }}</td>
                </tr>
                {% endfor %}
            </tbody>
        </table></div>
    </div>

    <!-- 6. GERENCIAMENTO DE CARGOS E JORNADAS -->
    {% if pode_editar_horarios() %}
    <div class="card" id="secao-cargos-jornadas">
        <div class="section-header">
            <h3>⚙️ Gerenciamento de Cargos e Tabela de Horários (CRUD)</h3>
        </div>
        <div style="display: grid; grid-template-columns: repeat(auto-fit, minmax(min(280px, 100%), 1fr)); gap: 20px;">
            
            <div style="min-width: 0;">
                <h4>📋 Gestão de Cargos</h4>
                <div class="tabela-wrap" style="overflow-x: auto; -webkit-overflow-scrolling: touch; margin-top: var(--space-2);">
                <table>
                    <thead>
                        <tr><th>Cargo</th><th class="col-acoes">Ação</th></tr>
                    </thead>
                    <tbody>
                        {% for c in cargos %}
                        <tr>
                            <td>{{ c[1] }}</td>
                            <td class="col-acoes">
                                <form action="/horarios/excluir_cargo/{{ c[0] }}" method="POST" class="form-inline"><input type="hidden" name="csrf_token" value="{{ csrf_token() }}"><button type="submit" class="btn btn-delete btn-sm" onclick="return confirm('Excluir cargo?')" aria-label="Excluir cargo">Excluir</button></form>
                            </td>
                        </tr>
                        {% endfor %}
                    </tbody>
                </table>
                </div>
                <form action="/horarios/novo_cargo" method="POST" class="d-flex gap-2" style="margin-top: 10px;">
                    <input type="hidden" name="csrf_token" value="{{ csrf_token() }}">
                    <input type="text" name="nome_cargo" placeholder="Novo Cargo" required class="form-control" style="flex: 1; min-width: 0;">
                    <button type="submit" class="btn btn-admin">Adicionar</button>
                </form>
            </div>

            <div style="min-width: 0;">
                <h4>⏰ Tabela de Horários / Jornadas</h4>
                <div class="tabela-wrap" style="overflow-x: auto; -webkit-overflow-scrolling: touch; margin-top: var(--space-2);">
                <table>
                    <thead>
                        <tr><th>Descrição</th><th>Tipo</th><th class="col-acoes">Ação</th></tr>
                    </thead>
                    <tbody>
                        {% for j in jornadas %}
                        <tr>
                            <td>{{ j[1] }}</td>
                            <td><strong>{{ j[2] }}</strong></td>
                            <td class="col-acoes">
                                <form action="/horarios/excluir_jornada/{{ j[0] }}" method="POST" class="form-inline"><input type="hidden" name="csrf_token" value="{{ csrf_token() }}"><button type="submit" class="btn btn-delete btn-sm" onclick="return confirm('Excluir jornada?')" aria-label="Excluir jornada">Excluir</button></form>
                            </td>
                        </tr>
                        {% endfor %}
                    </tbody>
                </table>
                </div>
                <form action="/horarios/nova_jornada" method="POST" class="form-grid" style="grid-template-columns: repeat(auto-fit, minmax(min(280px, 100%), 1fr));">
                    <input type="hidden" name="csrf_token" value="{{ csrf_token() }}">
                    <input type="text" name="descricao" placeholder="Ex: 08:00 às 12:00 (Sábado)" required class="form-control" style="min-width: 0;">
                    <select name="tipo" class="form-select" style="min-width: 0;">
                        <option value="Semana">Semana</option>
                        <option value="Sabado">Sábado</option>
                    </select>
                    <input type="text" name="m_in" placeholder="Início Manhã (08:00)" required class="form-control" style="min-width: 0;">
                    <input type="text" name="m_out" placeholder="Fim Manhã (12:00)" required class="form-control" style="min-width: 0;">
                    <button type="submit" class="btn btn-admin" style="grid-column: 1 / -1;">Adicionar Horário</button>
                </form>
            </div>

        </div>
    </div>
    {% endif %}

    <dialog id="foto-ampliada" aria-labelledby="foto-ampliada-nome">
        <form method="dialog"><button type="submit" class="btn" autofocus>Fechar ✕</button></form>
        <h3 id="foto-ampliada-nome"></h3>
        <img alt="">
    </dialog>
    <script>
        const fotoDialog = document.getElementById('foto-ampliada');
        document.querySelectorAll('.foto-cobertura').forEach(botao => {
            botao.addEventListener('click', () => {
                const origem = botao.querySelector('img');
                const ampliada = fotoDialog.querySelector('img');
                ampliada.src = origem.src;
                ampliada.alt = origem.alt;
                document.getElementById('foto-ampliada-nome').textContent = botao.title;
                fotoDialog.showModal();
            });
        });
        fotoDialog.addEventListener('click', event => {
            const rect = fotoDialog.getBoundingClientRect();
            if (event.target === fotoDialog && (event.clientX < rect.left || event.clientX > rect.right ||
                event.clientY < rect.top || event.clientY > rect.bottom)) fotoDialog.close();
        });
        document.addEventListener("DOMContentLoaded", function() {
            var scrollpos = localStorage.getItem('scrollpos');
            if (scrollpos && !window.location.hash) {
                window.scrollTo(0, scrollpos);
            }
        });

        window.onbeforeunload = function() {
            localStorage.setItem('scrollpos', window.scrollY);
        };

        function ordenarTabela(tabelaId, colunaIndex) {
            const tabela = document.getElementById(tabelaId);
            if (!tabela) return;
            
            const tbody = tabela.querySelector("tbody");
            const linhas = Array.from(tbody.querySelectorAll("tr"));
            const th = tabela.querySelectorAll("th")[colunaIndex];
            
            const direcaoAtual = th.getAttribute("data-ordem") || "asc";
            const novaDirecao = direcaoAtual === "asc" ? "desc" : "asc";

            tabela.querySelectorAll("th").forEach(header => {
                header.removeAttribute("data-ordem");
            });
            th.setAttribute("data-ordem", novaDirecao);

            linhas.sort((linhaA, linhaB) => {
                const celulaA = linhaA.children[colunaIndex].dataset.sort ?? linhaA.children[colunaIndex].innerText.trim();
                const celulaB = linhaB.children[colunaIndex].dataset.sort ?? linhaB.children[colunaIndex].innerText.trim();

                const comparacao = celulaA.localeCompare(celulaB, 'pt-BR', { numeric: true, sensitivity: 'base' });
                return novaDirecao === "asc" ? comparacao : -comparacao;
            });

            linhas.forEach(linha => tbody.appendChild(linha));
        }

        function validarApenasSabado(input) {
            if (!input.value) return true;
            const partes = input.value.split('-');
            const data = new Date(partes[0], partes[1] - 1, partes[2], 12, 0, 0);
            if (data.getDay() !== 6) {
                alert('⚠️ Atenção: A data selecionada não cai em um Sábado!');
                input.value = '';
                return false;
            }
            return true;
        }

        function validarSabadoForm(input) {
            return validarApenasSabado(input);
        }

        const isAdmin = {{ 'true' if pode_editar_horarios() else 'false' }};

        function allowDrop(ev) {
            if (!isAdmin) return;
            ev.preventDefault();
            if (ev.dataTransfer) ev.dataTransfer.dropEffect = "move";
            const col = ev.target.closest('.coluna-turno');
            if (col) col.classList.add('drag-over');
        }

        function dragLeave(ev) {
            if (!isAdmin) return;
            const col = ev.target.closest('.coluna-turno');
            if (col && (!ev.relatedTarget || !col.contains(ev.relatedTarget))) {
                col.classList.remove('drag-over');
            }
        }

        function drag(ev) {
            if (!isAdmin) return;
            const card = ev.target.closest('.card-tec');
            if (!card) return;
            ev.dataTransfer.setData("text/plain", card.id);
            ev.dataTransfer.setData("escalaId", card.getAttribute('data-id') || '');
            ev.dataTransfer.effectAllowed = "move";
            card.classList.add('is-dragging');
        }

        function dragEnd(ev) {
            const card = ev.target.closest('.card-tec') || document.querySelector('.card-tec.is-dragging');
            if (card) card.classList.remove('is-dragging');
            document.querySelectorAll('.coluna-turno').forEach(col => col.classList.remove('drag-over'));
        }

        function drop(ev) {
            if (!isAdmin) return;
            ev.preventDefault();
            document.querySelectorAll('.coluna-turno').forEach(col => col.classList.remove('drag-over'));

            const colunaDestino = ev.target.closest('.coluna-turno');
            if (!colunaDestino) return;

            const cardId = ev.dataTransfer.getData("text/plain");
            const card = (cardId ? document.getElementById(cardId) : null) || document.querySelector('.card-tec.is-dragging');
            if (!card) return;

            card.classList.remove('is-dragging');

            const escalaId = card.getAttribute('data-id') || ev.dataTransfer.getData("escalaId");
            const novoHorario = colunaDestino.getAttribute('data-horario');
            const colunaOrigem = card.parentElement;

            if (colunaOrigem === colunaDestino) return;

            // Movimento imediato no DOM
            colunaDestino.appendChild(card);
            card.style.opacity = '0.5';

            csrfFetch('/horarios/atualizar_horario_escala', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ id: escalaId, horario: novoHorario })
            }).then(res => res.json()).then(data => {
                card.style.opacity = '1';
                if (!data.success) {
                    colunaOrigem.appendChild(card);
                    alert(data.erro || 'Não foi possível mover o funcionário.');
                    return;
                }
                card.style.transition = 'all 0.3s ease';
                card.style.boxShadow = '0 0 0 3px #27ae60';
                setTimeout(() => { card.style.boxShadow = ''; }, 1200);
            }).catch(() => {
                card.style.opacity = '1';
                colunaOrigem.appendChild(card);
                alert('Falha de conexão. A alteração foi revertida.');
            });
        }

        function exportarEscalaPDF() {
            var element = document.getElementById('area-impressao-escala');
            document.body.classList.add('is-exporting');

            var opt = {
              margin:       [0.3, 0.3, 0.3, 0.3],
              filename:     'escala_sabado.pdf',
              image:        { type: 'jpeg', quality: 0.98 },
              html2canvas:  { scale: 2, useCORS: true, logging: false },
              jsPDF:        { unit: 'in', format: 'a4', orientation: 'landscape' }
            };

            html2pdf().set(opt).from(element).save().then(function() {
                document.body.classList.remove('is-exporting');
            });
        }
    </script>
</div>
</body>
</html>
"""

# --- ROTAS PRINCIPAIS ---
@horarios_bp.route('/horarios')
def ver_horarios():
    busca_func_id = request.args.get('busca_funcionario', '')
    data_trocas = request.args.get('data_trocas', '')
    data_filtro_sabado = request.args.get('data_filtro_sabado', '')
    data_cobertura = request.args.get('data_cobertura')
    if not data_cobertura:
        data_cobertura = date.today().strftime('%Y-%m-%d')
    try:
        validar_data(data_cobertura)
        if data_trocas:
            validar_data(data_trocas)
    except ValueError:
        return 'Informe uma data válida.', 400
    modo_todos = request.args.get('modo', '') == 'todos'
    
    if not data_filtro_sabado and not modo_todos and not busca_func_id:
        data_filtro_sabado = obter_proximo_sabado()

    data_filtro_sabado_formatada = ""
    if data_filtro_sabado:
        try:
            dt = datetime.strptime(data_filtro_sabado, '%Y-%m-%d')
            data_filtro_sabado_formatada = dt.strftime('%d/%m/%Y')
        except ValueError:
            pass

    data_cobertura_formatada = ""
    if data_cobertura:
        try:
            dt_cob = datetime.strptime(data_cobertura, '%Y-%m-%d')
            data_cobertura_formatada = dt_cob.strftime('%d/%m/%Y')
        except ValueError:
            pass

    ausencia_inicio = request.args.get('ausencia_inicio', '').strip()
    ausencia_fim = request.args.get('ausencia_fim', '').strip()
    ausencia_motivo = request.args.get('ausencia_motivo', '').strip()
    evento_data = request.args.get('evento_data', '').strip()
    evento_inicio = request.args.get('evento_inicio', '').strip()
    evento_fim = request.args.get('evento_fim', '').strip()
    data_inicio_domingo = request.args.get('data_inicio_domingo', '').strip()
    data_fim_domingo = request.args.get('data_fim_domingo', '').strip()
    modo_domingo = request.args.get('modo_domingo', '').strip()
    proximo_domingo_iso = obter_proximo_domingo()
    try:
        for valor in (data_inicio_domingo, data_fim_domingo):
            if valor:
                validar_data(valor)
        if data_inicio_domingo and data_fim_domingo and data_inicio_domingo > data_fim_domingo:
            raise ValueError
    except ValueError:
        return 'Informe um período de domingos válido.', 400
    try:
        pagina_eventos = max(1, int(request.args.get('pagina_eventos', '1')))
    except ValueError:
        return 'Informe uma página válida.', 400
    filtro_ausencias = bool(ausencia_inicio or ausencia_fim or ausencia_motivo)
    try:
        for valor in (ausencia_inicio, ausencia_fim):
            if valor:
                validar_data(valor)
        if ausencia_inicio and ausencia_fim and ausencia_inicio > ausencia_fim:
            raise ValueError()
    except ValueError:
        return 'Informe um período válido.', 400
    try:
        for valor in (evento_data, evento_inicio, evento_fim):
            if valor:
                validar_data(valor)
        if evento_inicio and evento_fim and evento_inicio > evento_fim:
            raise ValueError
    except ValueError:
        return 'Informe uma data ou período de evento válido.', 400
    with closing(get_db()) as conn, conn:
        cursor = conn.cursor()
        
        cursor.execute("""
            SELECT f.id, f.nome, f.cargo_id, f.jornada_id, f.equipe_sabado, f.eh_apoiador_sabado, c.nome, j.descricao, f.prioridade, f.eh_sobreaviso, f.foto_url, f.ativo, f.nao_trabalha_sabado,
                   strftime('%d/%m', f.data_nascimento), COALESCE(f.participa_sobreaviso_domingo, 0)
            FROM funcionarios f
            LEFT JOIN cargos c ON f.cargo_id = c.id
            LEFT JOIN jornadas j ON f.jornada_id = j.id
            ORDER BY f.ativo DESC, f.nome ASC
        """)
        funcionarios = cursor.fetchall()
        if not eh_usuario_master():
            funcionarios = [f for f in funcionarios if f[11] == 1]

        if filtro_ausencias:
            limite_inicio = ausencia_inicio or '0001-01-01'
            limite_fim = ausencia_fim or '9999-12-31'
            cursor.execute("""
                SELECT a.id, f.nome, a.motivo, 
                       strftime('%d/%m/%Y', a.data_inicio), 
                       strftime('%d/%m/%Y', a.data_fim),
                       a.hora_inicio, a.hora_fim
                FROM ausencias a
                JOIN funcionarios f ON f.id = a.funcionario_id
                WHERE a.data_fim >= ? AND a.data_inicio <= ? AND (? = '' OR a.motivo = ?)
                ORDER BY a.data_inicio DESC
            """, (limite_inicio, limite_fim, ausencia_motivo, ausencia_motivo))
        else:
            hoje_iso = date.today().isoformat()
            cursor.execute("""
                SELECT a.id, f.nome, a.motivo, 
                       strftime('%d/%m/%Y', a.data_inicio), 
                       strftime('%d/%m/%Y', a.data_fim),
                       a.hora_inicio, a.hora_fim
                FROM ausencias a
                JOIN funcionarios f ON f.id = a.funcionario_id
                WHERE a.data_fim >= ?
                ORDER BY a.data_inicio ASC, a.data_fim ASC
            """, (hoje_iso,))
        ausencias = cursor.fetchall()
        motivos_ausencias = [r[0] for r in conn.execute('SELECT DISTINCT motivo FROM ausencias ORDER BY motivo')]
        extras = linhas_folga(conn, ausencia_inicio, ausencia_fim, ausencia_motivo)
        if extras:
            for _, nome, motivo, dia, *_ in extras:
                data_br = date.fromisoformat(dia).strftime("%d/%m/%Y")
                ausencias.append((None, nome, motivo, data_br, data_br, "", ""))
            ausencias.sort(key=lambda a: datetime.strptime(a[3], "%d/%m/%Y"), reverse=filtro_ausencias)
        if MOTIVO_FOLGA not in motivos_ausencias:
            motivos_ausencias.append(MOTIVO_FOLGA)

        ajustes_jornada = conn.execute('''SELECT a.id, f.nome, a.data_inicio, a.data_fim, a.manha_inicio,
            a.manha_fim, a.tarde_inicio, a.tarde_fim, a.motivo FROM ajustes_jornada a
            JOIN funcionarios f ON f.id = a.funcionario_id WHERE a.data_fim >= ?
            ORDER BY a.data_inicio, f.nome''', (date.today().isoformat(),)).fetchall()
        jornadas_usuais = {f[0]: jornada_usual(conn, f[0]) for f in funcionarios if f[11] == 1}
        substituicoes = conn.execute('''SELECT s.id, t.nome, f.nome, s.data_inicio, s.data_fim, s.motivo
            FROM substituicoes_periodo s JOIN funcionarios t ON t.id = s.titular_id
            JOIN funcionarios f ON f.id = s.substituto_id ORDER BY s.data_inicio DESC''').fetchall()
        
        cursor.execute("SELECT id, nome FROM cargos ORDER BY nome")
        cargos = cursor.fetchall()

        cursor.execute("SELECT id, descricao, tipo FROM jornadas ORDER BY tipo, descricao")
        jornadas = cursor.fetchall()
        eventos, participantes = [], {}
        hoje = date.today()
        filtros_eventos, params_eventos = [], []
        if evento_data:
            filtros_eventos.append('data_evento = ?')
            params_eventos.append(evento_data)
        elif evento_inicio or evento_fim:
            if evento_inicio:
                filtros_eventos.append('data_evento >= ?')
                params_eventos.append(evento_inicio)
            if evento_fim:
                filtros_eventos.append('data_evento <= ?')
                params_eventos.append(evento_fim)
        else:
            primeiro_dia_mes = hoje.replace(day=1)
            primeiro_dia_proximo_mes = (primeiro_dia_mes.replace(day=28) + timedelta(days=4)).replace(day=1)
            filtros_eventos.extend(('data_evento >= ?', 'data_evento < ?'))
            params_eventos.extend((primeiro_dia_mes.isoformat(), primeiro_dia_proximo_mes.isoformat()))
        where_eventos = (' WHERE ' + ' AND '.join(filtros_eventos)) if filtros_eventos else ''
        total_eventos = conn.execute('SELECT COUNT(*) FROM eventos' + where_eventos, params_eventos).fetchone()[0]
        total_paginas_eventos = max(1, (total_eventos + 2) // 3)
        pagina_eventos = min(pagina_eventos, total_paginas_eventos)
        eventos_rows = conn.execute(f'''SELECT id, data_evento, nome, observacao, local, hora_inicio, hora_fim, COALESCE(tipo, 'comum')
            FROM eventos{where_eventos} ORDER BY CASE WHEN data_evento >= ? THEN 0 ELSE 1 END,
            data_evento, id LIMIT 3 OFFSET ?''', (*params_eventos, hoje.isoformat(), (pagina_eventos - 1) * 3)).fetchall()
        ids_eventos = [e[0] for e in eventos_rows]
        if ids_eventos:
            for p in conn.execute(f'''SELECT ep.id, ep.evento_id, COALESCE(f.nome, ep.nome_externo),
                    ep.funcionario_id IS NULL, f.foto_url, ep.genero
                FROM evento_participantes ep LEFT JOIN funcionarios f ON f.id=ep.funcionario_id
                WHERE ep.evento_id IN ({','.join('?' * len(ids_eventos))})
                ORDER BY COALESCE(f.nome, ep.nome_externo) COLLATE NOCASE''', ids_eventos):
                avatar = (p[4] or '/static/avatar-padrao.svg') if not p[3] else (
                    '/static/avatar-feminino.svg' if p[5] == 'feminino' else '/static/avatar-masculino.svg'
                )
                participantes.setdefault(p[1], []).append({
                    'id': p[0], 'nome': p[2], 'externo': bool(p[3]), 'avatar': avatar
                })
        for e in eventos_rows:
            data_evento = datetime.strptime(e[1], '%Y-%m-%d').date()
            estado = 'hoje' if data_evento == hoje else 'vespera' if data_evento == hoje + timedelta(days=1) else 'normal'
            eventos.append({'id': e[0], 'data_formatada': data_evento.strftime('%d/%m/%Y'),
                'nome': e[2], 'observacao': e[3], 'local': e[4], 'hora_inicio': e[5],
                'hora_fim': e[6], 'tipo': e[7], 'estado': estado, 'participantes': participantes.get(e[0], [])})

        query_escala = """
            SELECT e.id, strftime('%d/%m/%Y', e.data_sabado), e.cor_equipe, f.nome, e.horario, e.observacao, f.equipe_sabado, f.foto_url, f.ativo
            FROM escala_sabado e
            JOIN funcionarios f ON f.id = e.funcionario_id
            WHERE 1=1
        """
        params_escala = []

        if busca_func_id:
            query_escala += " AND e.funcionario_id = ?"
            params_escala.append(busca_func_id)

        if data_filtro_sabado:
            query_escala += " AND e.data_sabado = ?"
            params_escala.append(data_filtro_sabado)

        query_escala += " ORDER BY e.data_sabado DESC, e.horario ASC"
        cursor.execute(query_escala, params_escala)
        escala_sabados = cursor.fetchall()

        geral_4h = sabado_5x2.modelo(conn, "geral") == "4h"
        sabado_auto = sabado_5x2.montar(conn, data_filtro_sabado)
        cor_equipe_dia = "Verde"
        if sabado_auto:
            cor_equipe_dia = sabado_auto["equipe"].capitalize()
        elif escala_sabados:
            cor_equipe_dia = escala_sabados[0][2]

        query_trocas = """
            SELECT t.id, strftime('%d/%m/%Y', t.data_sabado), COALESCE(f1.nome, 'Funcionário removido'), COALESCE(f2.nome, 'Funcionário removido'), t.motivo, t.detalhes, t.aplicada
            FROM trocas_sabado t
            LEFT JOIN funcionarios f1 ON f1.id = t.funcionario_substituido_id
            LEFT JOIN funcionarios f2 ON f2.id = t.funcionario_substituto_id
            WHERE 1=1
        """
        params_trocas = []

        if busca_func_id:
            query_trocas += " AND (t.funcionario_substituido_id = ? OR t.funcionario_substituto_id = ?)"
            params_trocas.extend([busca_func_id, busca_func_id])

        if data_trocas:
            query_trocas += " AND t.data_sabado = ?"
            params_trocas.append(data_trocas)

        query_trocas += " ORDER BY t.data_sabado DESC, t.id DESC"
        cursor.execute(query_trocas, params_trocas)
        trocas = cursor.fetchall()

        query_domingo = """
            SELECT e.id, e.data_domingo, strftime('%d/%m/%Y', e.data_domingo), f.nome,
                   COALESCE(c.nome, 'Não definido'), e.horario, e.observacao, f.foto_url, f.id, f.ativo
            FROM escala_domingo e
            JOIN funcionarios f ON f.id = e.funcionario_id
            LEFT JOIN cargos c ON c.id = f.cargo_id
            WHERE 1=1
        """
        params_domingo = []
        if modo_domingo == 'passados':
            query_domingo += " AND e.data_domingo < ?"
            params_domingo.append(date.today().isoformat())
        elif modo_domingo == 'todos':
            pass
        elif data_inicio_domingo or data_fim_domingo:
            if data_inicio_domingo:
                query_domingo += " AND e.data_domingo >= ?"
                params_domingo.append(data_inicio_domingo)
            if data_fim_domingo:
                query_domingo += " AND e.data_domingo <= ?"
                params_domingo.append(data_fim_domingo)
        else:
            domingo_ref = date.today() - timedelta(days=7)
            query_domingo += " AND e.data_domingo >= ?"
            params_domingo.append(domingo_ref.isoformat())

        query_domingo += " ORDER BY e.data_domingo ASC, e.id ASC"
        cursor.execute(query_domingo, params_domingo)
        escala_domingos = cursor.fetchall()

        feriado_cobertura = None
        ev_cob = conn.execute('''
            SELECT id, nome, tipo, hora_inicio, hora_fim, observacao FROM eventos
            WHERE data_evento = ? AND tipo IN ('feriado_sem_expediente', 'feriado_escala_reduzida')
            ORDER BY CASE WHEN tipo = 'feriado_escala_reduzida' THEN 1 ELSE 2 END, id DESC LIMIT 1
        ''', (data_cobertura,)).fetchone()
        if ev_cob:
            feriado_cobertura = {
                'id': ev_cob[0],
                'nome': ev_cob[1],
                'tipo': ev_cob[2],
                'hora_inicio': ev_cob[3],
                'hora_fim': ev_cob[4],
                'observacao': ev_cob[5]
            }

    cobertura = calcular_cobertura_diaria(data_referencia=data_cobertura)

    return render_template_string(
        HTML_INTERFACE, 
        funcionarios=funcionarios, 
        cargos=cargos, 
        jornadas=jornadas,
        escala_sabados=escala_sabados, geral_4h=geral_4h,
        sabado_auto=sabado_auto, turnos_5x2=sabado_5x2.TURNOS,
        escala_domingos=escala_domingos,
        data_inicio_domingo=data_inicio_domingo,
        data_fim_domingo=data_fim_domingo,
        modo_domingo=modo_domingo,
        proximo_domingo_iso=proximo_domingo_iso,
        cor_equipe_dia=cor_equipe_dia,
        trocas=trocas,
        cobertura=cobertura,
        feriado_cobertura=feriado_cobertura,
        ausencias=ausencias, motivos_ausencias=motivos_ausencias,
        ausencia_inicio=ausencia_inicio, ausencia_fim=ausencia_fim, ausencia_motivo=ausencia_motivo,
        filtro_ausencias=filtro_ausencias, substituicoes=substituicoes,
        ajustes_jornada=ajustes_jornada, jornadas_usuais=jornadas_usuais,
        busca_func_id=busca_func_id,
        data_filtro_sabado=data_filtro_sabado,
        data_filtro_sabado_formatada=data_filtro_sabado_formatada,
        data_cobertura=data_cobertura,
        data_cobertura_formatada=data_cobertura_formatada,
        modo_todos=modo_todos, data_trocas=data_trocas, funcionario={}, eventos=eventos,
        evento_data=evento_data, evento_inicio=evento_inicio, evento_fim=evento_fim,
        pagina_eventos=pagina_eventos, total_paginas_eventos=total_paginas_eventos,
        total_eventos=total_eventos
    )

def validar_formulario_evento():
    data_evento, nome = request.form.get('data_evento', '').strip(), request.form.get('nome', '').strip()
    observacao = request.form.get('observacao', '').strip()
    local = request.form.get('local', '').strip()
    hora_inicio, hora_fim = request.form.get('hora_inicio', '').strip(), request.form.get('hora_fim', '').strip()
    tipo = request.form.get('tipo', 'comum').strip() or 'comum'
    if tipo not in ('comum', 'feriado_sem_expediente', 'feriado_escala_reduzida'):
        tipo = 'comum'
    try:
        validar_data(data_evento)
        if bool(hora_inicio) != bool(hora_fim):
            raise ValueError
        if hora_inicio:
            inicio = datetime.strptime(hora_inicio, '%H:%M').time()
            fim = datetime.strptime(hora_fim, '%H:%M').time()
            if fim <= inicio:
                raise ValueError
    except ValueError:
        raise ValueError('Informe data e horários válidos; o término deve ser posterior ao início.')
    if not nome or len(nome) > 150 or len(local) > 200 or len(observacao) > 1000:
        raise ValueError('Revise os dados do evento.')
    return data_evento, nome, observacao, local, hora_inicio, hora_fim, tipo

@horarios_bp.post('/horarios/salvar_evento')
@login_required
def salvar_evento():
    try:
        dados = validar_formulario_evento()
    except ValueError as erro:
        return str(erro), 400
    with closing(get_db()) as conn, conn:
        evento_id = conn.execute('''INSERT INTO eventos
            (data_evento,nome,observacao,local,hora_inicio,hora_fim,tipo) VALUES (?,?,?,?,?,?,?)''',
            dados).lastrowid
    registrar_acao_admin('criar_evento', {'evento_id': evento_id, 'data_evento': dados[0], 'nome': dados[1], 'tipo': dados[6]})
    return redirect(url_for('horarios.ver_horarios') + '#secao-eventos')

@horarios_bp.route('/horarios/editar_evento/<int:id>', methods=['GET', 'POST'])
@login_required
def editar_evento(id):
    with closing(get_db()) as conn, conn:
        evento = conn.execute('SELECT * FROM eventos WHERE id=?', (id,)).fetchone()
        if not evento:
            return 'Evento não encontrado.', 404
        if request.method == 'POST':
            try:
                dados = validar_formulario_evento()
            except ValueError as erro:
                return str(erro), 400
            conn.execute('''UPDATE eventos SET data_evento=?, nome=?, observacao=?, local=?,
                hora_inicio=?, hora_fim=?, tipo=? WHERE id=?''', (*dados, id))
            registrar_acao_admin('editar_evento', {
                'evento_id': id, 'data_evento': dados[0], 'nome': dados[1], 'tipo': dados[6]
            })
            return redirect(url_for('horarios.ver_horarios') + '#secao-eventos')
    return render_template('editar_evento.html', evento=dict(evento))

@horarios_bp.post('/horarios/adicionar_participante_evento')
@login_required
def adicionar_participante_evento():
    nome_externo = request.form.get('nome_externo', '').strip()
    genero = request.form.get('genero', 'masculino')
    try:
        evento_id = int(request.form.get('evento_id', ''))
        ids_brutos = request.form.getlist('funcionario_ids')
        if request.form.get('funcionario_id'):
            ids_brutos.append(request.form['funcionario_id'])
        funcionario_ids = list(dict.fromkeys(int(valor) for valor in ids_brutos))
    except ValueError:
        return 'Evento ou participante inválido.', 400
    if evento_id <= 0 or (not funcionario_ids and not nome_externo) or len(nome_externo) > 150 or genero not in {'masculino', 'feminino'}:
        return 'Selecione funcionários ou informe um participante não cadastrado.', 400
    with closing(get_db()) as conn, conn:
        if not conn.execute('SELECT 1 FROM eventos WHERE id=?', (evento_id,)).fetchone():
            return 'Evento não encontrado.', 404
        validos = {r[0] for r in conn.execute(
            f"SELECT id FROM funcionarios WHERE ativo=1 AND id IN ({','.join('?' * len(funcionario_ids))})",
            funcionario_ids
        )} if funcionario_ids else set()
        if validos != set(funcionario_ids):
            return 'Funcionário inválido.', 400
        existentes = {r[0] for r in conn.execute(
            'SELECT funcionario_id FROM evento_participantes WHERE evento_id=? AND funcionario_id IS NOT NULL',
            (evento_id,))}
        novos = [id_ for id_ in funcionario_ids if id_ not in existentes]
        conn.executemany('INSERT INTO evento_participantes (evento_id,funcionario_id) VALUES (?,?)',
                         ((evento_id, id_) for id_ in novos))
        if nome_externo:
            if conn.execute('''SELECT 1 FROM evento_participantes WHERE evento_id=? AND
                funcionario_id IS NULL AND nome_externo=? COLLATE NOCASE''', (evento_id, nome_externo)).fetchone():
                return 'Participante externo já adicionado ao evento.', 409
            conn.execute('''INSERT INTO evento_participantes
                (evento_id,nome_externo,genero) VALUES (?,?,?)''', (evento_id, nome_externo, genero))
    registrar_acao_admin('adicionar_participantes_evento', {
        'evento_id': evento_id, 'funcionarios_adicionados': novos, 'participante_externo': nome_externo or None
    })
    return redirect(url_for('horarios.ver_horarios') + '#secao-eventos')

@horarios_bp.post('/horarios/excluir_participante_evento/<int:id>')
@login_required
def excluir_participante_evento(id):
    with closing(get_db()) as conn, conn:
        removido = conn.execute('DELETE FROM evento_participantes WHERE id=?', (id,)).rowcount
    if not removido:
        return 'Participante não encontrado.', 404
    registrar_acao_admin('excluir_participante_evento', {'participante_id': id})
    return redirect(url_for('horarios.ver_horarios') + '#secao-eventos')

@horarios_bp.post('/horarios/excluir_evento/<int:id>')
@login_required
def excluir_evento(id):
    with closing(get_db()) as conn, conn:
        removido = conn.execute('DELETE FROM eventos WHERE id=?', (id,)).rowcount
    if not removido:
        return 'Evento não encontrado.', 404
    registrar_acao_admin('excluir_evento', {'evento_id': id})
    return redirect(url_for('horarios.ver_horarios') + '#secao-eventos')
@horarios_bp.route('/horarios/salvar_funcionario', methods=['POST'])
@login_required
def salvar_funcionario():
    nome = request.form.get('nome', '').strip()
    prioridade = request.form.get('prioridade', '')
    equipe = request.form.get('equipe_sabado', '')
    tipo = request.form.get('tipo_sabado', '')
    nascimento = request.form.get('data_nascimento', '').strip()
    if nascimento:
        try:
            if validar_data(nascimento) > date.today():
                raise ValueError
        except ValueError:
            return 'Informe uma data de nascimento válida, que não seja futura.', 400
    try:
        func_id = int(request.form['id']) if request.form.get('id') else None
        cargo = int(request.form.get('cargo_id', ''))
        jornada = int(request.form.get('jornada_id', ''))
        ativo = int(request.form.get('ativo', '1'))
    except ValueError:
        return 'Informe cargo, jornada e funcionário válidos.', 400
    if (not nome or len(nome) > 150 or prioridade not in {'P1', 'P2', 'P3', 'P4', 'P5'}
            or equipe not in EQUIPES or tipo not in TIPOS_SABADO or ativo not in (0, 1)
            or (func_id is not None and func_id <= 0)):
        return 'Revise os dados do funcionário.', 400
    with closing(get_db()) as conn, conn:
        if func_id and not conn.execute('SELECT 1 FROM funcionarios WHERE id = ?', (func_id,)).fetchone():
            return 'Funcionário não encontrado.', 404
        if not conn.execute('SELECT 1 FROM cargos WHERE id = ?', (cargo,)).fetchone():
            return 'Cargo inválido.', 400
        if not conn.execute("SELECT 1 FROM jornadas WHERE id = ? AND tipo = 'Semana'", (jornada,)).fetchone():
            return 'Selecione uma jornada da semana.', 400
        foto_url = None
        foto = request.files.get('foto')
        if foto and foto.filename:
            if not extensao_permitida(foto.filename):
                return 'Formato de foto inválido.', 400
            foto.seek(0, os.SEEK_END)
            tamanho = foto.tell()
            foto.seek(0)
            if tamanho > MAX_FOTO_BYTES:
                return 'Foto maior que o limite permitido.', 400
            nome_foto = f"{datetime.now():%Y%m%d%H%M%S%f}_{secure_filename(foto.filename)}"
            foto.save(os.path.join(UPLOAD_FOLDER, nome_foto))
            foto_url = f'/static/fotos/{nome_foto}'
        participa_domingo = 1 if request.form.get('participa_sobreaviso_domingo') in ('1', 'true', 'on') else 0
        valores = (nome, prioridade, cargo, jornada, equipe, int(tipo == 'apoio'),
                   int(tipo == 'sobreaviso'), int(tipo == 'nenhum'), ativo, nascimento or None, participa_domingo)
        if func_id:
            conn.execute('''UPDATE funcionarios SET nome=?, prioridade=?, cargo_id=?, jornada_id=?,
                equipe_sabado=?, eh_apoiador_sabado=?, eh_sobreaviso=?, nao_trabalha_sabado=?, ativo=?,
                data_nascimento=?, participa_sobreaviso_domingo=?, foto_url=COALESCE(?, foto_url) WHERE id=?''', (*valores, foto_url, func_id))
            acao = 'atualizar_funcionario'
        else:
            conn.execute('''INSERT INTO funcionarios (nome, prioridade, cargo_id, jornada_id,
                equipe_sabado, eh_apoiador_sabado, eh_sobreaviso, nao_trabalha_sabado, ativo, data_nascimento, participa_sobreaviso_domingo, foto_url)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''', (*valores, foto_url or ''))
            acao = 'criar_funcionario'
    
    # Auditoria: criação/atualização de funcionário (Opção 3)
    registrar_acao_admin(acao, {
        'funcionario_id': func_id,
        'nome': nome,
        'prioridade': prioridade,
        'equipe_sabado': equipe,
        'tipo_sabado': tipo,
        'ativo': ativo,
        'participa_sobreaviso_domingo': participa_domingo,
    })
    
    return redirect(url_for('horarios.ver_horarios') + '#secao-equipe')


@horarios_bp.route('/horarios/editar_funcionario/<int:id>')
@login_required
def editar_funcionario(id):
    with closing(get_db()) as conn:
        funcionario = conn.execute('SELECT * FROM funcionarios WHERE id = ?', (id,)).fetchone()
        if not funcionario:
            return 'Funcionário não encontrado.', 404
        cargos = conn.execute('SELECT id, nome FROM cargos ORDER BY nome').fetchall()
        jornadas = conn.execute("SELECT id, descricao, tipo FROM jornadas WHERE tipo = 'Semana' ORDER BY descricao").fetchall()
    return render_template('editar_funcionario.html', funcionario=dict(funcionario), cargos=cargos, jornadas=jornadas)

@horarios_bp.route('/horarios/novo_funcionario')
@login_required
def novo_funcionario():
    with closing(get_db()) as conn:
        cargos = conn.execute('SELECT id, nome FROM cargos ORDER BY nome').fetchall()
        jornadas = conn.execute("SELECT id, descricao, tipo FROM jornadas WHERE tipo = 'Semana' ORDER BY descricao").fetchall()
    return render_template('editar_funcionario.html', funcionario={}, cargos=cargos, jornadas=jornadas, novo=True)

@horarios_bp.route('/horarios/modelo_sabado', methods=['POST'])
@login_required
def modelo_sabado():
    data = request.form.get("data", "")
    acao = request.form.get("acao")
    try:
        dia = date.fromisoformat(data)
        if dia.isoformat() != data or dia.weekday() != 5:
            raise ValueError
    except ValueError:
        abort(400)
    try:
        with closing(get_db()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            if acao in ("geral_4h", "geral_5x2"):
                sabado_5x2.definir_modelo(conn, "geral", acao[6:])
            elif acao == "salvar":
                turnos = {k[6:]: v for k, v in request.form.items() if k.startswith("turno_")}
                sabado_5x2.salvar(conn, data, turnos)
            elif acao == "restaurar":
                conn.execute("UPDATE modelo_sabado SET turnos='{}' WHERE chave=?", (data,))
            elif acao in ("4h", "5x2"):
                sabado_5x2.definir_modelo(conn, data, acao)
                if acao == "5x2" and not sabado_5x2.montar(conn, data):
                    raise ValueError("Confira o período em /escala e se o 5x2 está ativo.")
            else:
                abort(400)
        registrar_acao_admin("modelo_sabado", {"data": data, "acao": acao})
        flash("Escala de sábado atualizada.")
    except ValueError as erro:
        flash(str(erro))
    return redirect(url_for("horarios.ver_horarios", data_filtro_sabado=data, _anchor="secao-escala-sabado"))


@horarios_bp.route('/horarios/gerar_sugestao_sabado', methods=['POST'])
@login_required
def gerar_sugestao_sabado():
    data_sabado = request.form.get('data_sabado')
    if not data_sabado:
        return redirect('/horarios#secao-escala-sabado')

    try:
        dt = datetime.strptime(data_sabado, '%Y-%m-%d')
        if dt.weekday() != 5:
            flash(f"A data selecionada ({dt.strftime('%d/%m/%Y')}) não é um Sábado!")
            return redirect('/horarios#secao-escala-sabado')
    except ValueError:
        flash("Data inválida informada!")
        return redirect('/horarios#secao-escala-sabado')

    with closing(get_db()) as conn, conn:
        cursor = conn.cursor()

        cursor.execute("""
            SELECT funcionario_id FROM ausencias 
            WHERE ? BETWEEN data_inicio AND data_fim
        """, (data_sabado,))
        ausentes = [row[0] for row in cursor.fetchall()]

        if cursor.execute('SELECT 1 FROM trocas_sabado WHERE data_sabado = ? AND aplicada = 1', (data_sabado,)).fetchone():
            flash('Este sábado tem trocas ou ajustes registrados. Edite a escala para preservar essas alterações.')
            return redirect(url_for('horarios.ver_horarios', data_filtro_sabado=data_sabado))
        cursor.execute("DELETE FROM escala_sabado WHERE data_sabado = ?", (data_sabado,))

        cursor.execute("SELECT cor_equipe FROM escala_sabado ORDER BY id DESC LIMIT 1")
        ultimo = cursor.fetchone()
        cor_principal = 'Verde' if (ultimo and ultimo[0] == 'Amarela') else 'Amarela'
        cor_oposta = 'Amarela' if cor_principal == 'Verde' else 'Verde'

        turnos = [
            "07:30 - 11:30",
            "08:00 - 12:00",
            "08:00 - 12:00",
            "09:00 - 13:00",
            "10:00 - 14:00",
            "13:00 - 17:00",
            "14:00 - 18:00"
        ]

        cursor.execute("""
            SELECT f.id, f.nome 
            FROM funcionarios f
            LEFT JOIN cargos c ON f.cargo_id = c.id
            WHERE f.ativo = 1 AND f.nao_trabalha_sabado = 0
              AND f.equipe_sabado = ? 
              AND (c.nome LIKE '%Suporte%' OR f.cargo_id IS NULL)
              AND f.eh_apoiador_sabado = 0 
              AND f.eh_sobreaviso = 0
        """, (cor_principal,))
        tecnicos_principais = [t for t in cursor.fetchall() if t[0] not in ausentes]

        tecnicos_suporte = list(tecnicos_principais)
        if len(tecnicos_suporte) < len(turnos):
            cursor.execute("""
                SELECT f.id, f.nome 
                FROM funcionarios f
                LEFT JOIN cargos c ON f.cargo_id = c.id
                WHERE f.ativo = 1 AND f.nao_trabalha_sabado = 0
                  AND f.equipe_sabado = ? 
                  AND (c.nome LIKE '%Suporte%' OR f.cargo_id IS NULL)
                  AND f.eh_apoiador_sabado = 0 
                  AND f.eh_sobreaviso = 0
            """, (cor_oposta,))
            tecnicos_opostos = [t for t in cursor.fetchall() if t[0] not in ausentes]
            
            for tec in tecnicos_opostos:
                if len(tecnicos_suporte) < len(turnos):
                    tecnicos_suporte.append(tec)

        for idx, turno in enumerate(turnos):
            if idx < len(tecnicos_suporte):
                tec_id = tecnicos_suporte[idx][0]
                obs = 'Atendimento Rodízio' if idx < len(tecnicos_principais) else f'Atendimento Rodízio (Apoio Eq. {cor_oposta})'
                cursor.execute("""
                    INSERT INTO escala_sabado (data_sabado, cor_equipe, funcionario_id, horario, observacao)
                    VALUES (?, ?, ?, ?, ?)
                """, (data_sabado, cor_principal, tec_id, turno, obs))

        cursor.execute("""
            SELECT id FROM funcionarios 
            WHERE ativo = 1 AND nao_trabalha_sabado = 0 AND equipe_sabado = ? AND eh_apoiador_sabado = 1
        """, (cor_principal,))
        for ap in cursor.fetchall():
            if ap[0] not in ausentes:
                cursor.execute("""
                    INSERT INTO escala_sabado (data_sabado, cor_equipe, funcionario_id, horario, observacao)
                    VALUES (?, ?, ?, '08:00 - 12:00', 'Apoio Fixo (Dev/Com/Fin)')
                """, (data_sabado, cor_principal, ap[0]))

        cursor.execute("""
            SELECT id FROM funcionarios 
            WHERE ativo = 1 AND nao_trabalha_sabado = 0 AND equipe_sabado = ? AND eh_sobreaviso = 1
        """, (cor_principal,))
        for sb in cursor.fetchall():
            if sb[0] not in ausentes:
                cursor.execute("""
                    INSERT INTO escala_sabado (data_sabado, cor_equipe, funcionario_id, horario, observacao)
                    VALUES (?, ?, ?, 'Sobreaviso', 'Sobreaviso Oficial da Equipe')
                """, (data_sabado, cor_principal, sb[0]))
        conn.commit()

    return redirect(url_for('horarios.ver_horarios', data_filtro_sabado=data_sabado) + '#secao-escala-sabado')

@horarios_bp.route('/horarios/adicionar_item_escala', methods=['POST'])
@login_required
def adicionar_item_escala():
    data_sabado = request.form.get('data_sabado')
    funcionario_id = request.form.get('funcionario_id')
    horario = request.form.get('horario')
    tipo_sabado = request.form.get('tipo_sabado', 'rodizio')
    observacao = request.form.get('observacao', '')

    try:
        if validar_data(data_sabado).weekday() != 5:
            raise ValueError('Selecione um sábado.')
        funcionario_id = int(funcionario_id)
        if horario not in FAIXAS_SABADO or len(observacao) > 500:
            raise ValueError('Horário ou observação inválidos.')
        with closing(get_db()) as conn:
            validar_participante_sabado(conn, funcionario_id)
    except (ValueError, TypeError) as erro:
        return jsonify(erro=str(erro)), 400

    # Define a observação padrão caso não tenha sido preenchida manualmente
    if not observacao:
        if tipo_sabado == 'apoio':
            observacao = 'Apoio Fixo (Dev/Com/Fin)'
        elif tipo_sabado == 'sobreaviso':
            observacao = 'Sobreaviso Oficial da Equipe'
        else:
            observacao = 'Atendimento Rodízio'

    with closing(get_db()) as conn, conn:
        cursor = conn.cursor()
        cursor.execute("SELECT cor_equipe FROM escala_sabado WHERE data_sabado = ? LIMIT 1", (data_sabado,))
        row = cursor.fetchone()
        cor_equipe = row[0] if row else 'Verde'

        cursor.execute("""
            INSERT INTO escala_sabado (data_sabado, cor_equipe, funcionario_id, horario, observacao)
            VALUES (?, ?, ?, ?, ?)
        """, (data_sabado, cor_equipe, funcionario_id, horario, observacao))
        conn.commit()

    return redirect(url_for('horarios.ver_horarios', data_filtro_sabado=data_sabado) + '#secao-escala-sabado')

@horarios_bp.route('/horarios/editar_item_escala/<int:id>', methods=['GET', 'POST'])
@login_required
def editar_item_escala(id):
    with closing(get_db()) as conn, conn:
        cursor = conn.cursor()
        if request.method == 'POST':
            try:
                data_sabado = ajustar_escala(conn, id, int(request.form.get('funcionario_id', '')),
                    request.form.get('horario'), request.form.get('observacao', ''), session['user_id'])
            except ValueError as erro:
                return jsonify(erro=str(erro)), 400
            return redirect(url_for('horarios.ver_horarios', data_filtro_sabado=data_sabado,
                                    data_cobertura=data_sabado) + '#secao-escala-sabado')

        cursor.execute("SELECT id, data_sabado, funcionario_id, horario, observacao FROM escala_sabado WHERE id = ?", (id,))
        item = cursor.fetchone()
        if not item:
            return redirect('/horarios#secao-escala-sabado')
            
        cursor.execute("SELECT id, nome FROM funcionarios WHERE ativo = 1 AND nao_trabalha_sabado = 0 ORDER BY nome")
        funcs = cursor.fetchall()

    item_id, d_sabado, f_id, h_faixa, obs = item
    faixas = ["07:30 - 11:30", "08:00 - 12:00", "09:00 - 13:00", "10:00 - 14:00", "13:00 - 17:00", "14:00 - 18:00", "Sobreaviso"]

    opts_funcs = "".join([f'<option value="{f[0]}" {"selected" if f[0]==f_id else ""}>{escape(f[1])}</option>' for f in funcs])
    opts_faixas = "".join([f'<option value="{fx}" {"selected" if fx==h_faixa else ""}>{fx}</option>' for fx in faixas])

    return f"""
    <link rel="stylesheet" href="/static/ui.css">
    <script src="/static/ui.js" defer></script>
    <div style="max-width: 450px; margin: 50px auto; font-family: sans-serif; padding: 20px; border: 1px solid #ccc; border-radius: 8px; background: white;">
        <h3>✏️ Editar Item da Escala</h3>
        <form method="POST" style="display: grid; gap: 12px;">
            <input type="hidden" name="csrf_token" value="{csrf_token()}">
            <input type="hidden" name="data_sabado" value="{d_sabado}">
            <div>
                <label style="font-size: 0.85em;">Técnico / Colaborador:</label>
                <select name="funcionario_id" required style="width: 100%; padding: 8px;">
                    {opts_funcs}
                </select>
            </div>
            <div>
                <label style="font-size: 0.85em;">Horário / Turno:</label>
                <select name="horario" required style="width: 100%; padding: 8px;">
                    {opts_faixas}
                </select>
            </div>
            <div>
                <label style="font-size: 0.85em;">Observação:</label>
                <input type="text" name="observacao" value="{escape(obs or '')}" style="width: 100%; padding: 8px;">
            </div>
            <button type="submit" class="btn btn-primary">Salvar Alteração</button>
            <a href="/horarios?data_filtro_sabado={d_sabado}#secao-escala-sabado" class="btn btn-secondary" style="text-align: center;">Cancelar</a>
        </form>
    </div>
    """

@horarios_bp.route('/horarios/atualizar_horario_escala', methods=['POST'])
@login_required
def atualizar_horario_escala():
    dados = request.get_json(silent=True)
    if not isinstance(dados, dict):
        return jsonify(success=False, erro='Dados inválidos.'), 400
    try:
        escala_id = int(dados.get('id', ''))
        with closing(get_db()) as conn, conn:
            data = ajustar_escala(conn, escala_id, None, dados.get('horario'), None, session['user_id'])
    except (ValueError, TypeError) as erro:
        return jsonify(success=False, erro=str(erro)), 400
    return jsonify(success=True, data=data)

@horarios_bp.route('/horarios/salvar_ausencia', methods=['POST'])
@login_required
def salvar_ausencia():
    ausencia_id = request.form.get('id')
    # Aceita um ou vários funcionario_id (lançamento coletivo). Clientes antigos enviam só um.
    funcionario_ids = [v.strip() for v in request.form.getlist('funcionario_id') if v.strip()]
    motivo = request.form.get('motivo', '').strip()
    data_inicio = request.form.get('data_inicio', '').strip()
    data_fim = request.form.get('data_fim', '').strip()
    hora_inicio = request.form.get('hora_inicio', '').strip()
    hora_fim = request.form.get('hora_fim', '').strip()

    destino_padrao = url_for('horarios.ver_horarios') + '#secao-ausencias'
    destino_voltar = destino_redirect_seguro(request.referrer, destino_padrao)

    if not funcionario_ids or not motivo or not data_inicio or not data_fim:
        flash("Preencha todos os campos obrigatórios (Técnico, Motivo, Data Início e Data Fim).", "danger")
        return redirect(destino_voltar)
    if ausencia_id and len(funcionario_ids) != 1:
        flash("A edição de uma ausência aceita apenas um funcionário.", "danger")
        return redirect(destino_voltar)

    try:
        ids = list(dict.fromkeys(int(v) for v in funcionario_ids))
        f_id = ids[0]
        d_in = validar_data(data_inicio)
        d_fim = validar_data(data_fim)
        if d_in > d_fim:
            flash("A data de início não pode ser posterior à data de término.", "danger")
            return redirect(destino_voltar)
        if hora_inicio and hora_fim and d_in == d_fim and hora_inicio >= hora_fim:
            flash("A hora de início deve ser anterior à hora de término.", "danger")
            return redirect(destino_voltar)
    except ValueError as ve:
        flash(f"Dados inválidos: {str(ve)}", "danger")
        return redirect(destino_voltar)

    try:
        with closing(get_db()) as conn, conn:
            nomes = {}
            for i in ids:
                linha = conn.execute("SELECT nome FROM funcionarios WHERE id = ?", (i,)).fetchone()
                if not linha:
                    flash("Funcionário selecionado não existe.", "danger")
                    return redirect(destino_voltar)
                nomes[i] = linha['nome']
            func = {'nome': nomes[f_id]}

            if ausencia_id:
                conn.execute("""
                    UPDATE ausencias 
                    SET funcionario_id=?, motivo=?, data_inicio=?, data_fim=?, hora_inicio=?, hora_fim=?
                    WHERE id=?
                """, (f_id, motivo, data_inicio, data_fim, hora_inicio, hora_fim, ausencia_id))
                acao = 'atualizar_ausencia'
                msg = f"Ausência de {func['nome']} atualizada com sucesso!"
            else:
                # Todos os INSERTs ficam na mesma transação: ou grava para todos, ou para nenhum.
                criadas = []
                cursor = conn.cursor()
                for i in ids:
                    cursor.execute("""
                        INSERT INTO ausencias (funcionario_id, motivo, data_inicio, data_fim, hora_inicio, hora_fim)
                        VALUES (?, ?, ?, ?, ?, ?)
                    """, (i, motivo, data_inicio, data_fim, hora_inicio, hora_fim))
                    criadas.append((cursor.lastrowid, i))
                ausencia_id = criadas[0][0]
                acao = 'criar_ausencia'
                if len(ids) == 1:
                    msg = f"Ausência de {func['nome']} ({motivo}) cadastrada com sucesso!"
                else:
                    msg = f"Ausência ({motivo}) cadastrada para {len(ids)} funcionários: {', '.join(nomes[i] for i in ids)}."
            conn.commit()

        for aus_id, fid in (criadas if acao == 'criar_ausencia' else [(ausencia_id, f_id)]):
            registrar_acao_admin(acao, {
                'ausencia_id': aus_id,
                'funcionario_id': fid,
                'motivo': motivo,
                'data_inicio': data_inicio,
                'data_fim': data_fim,
            })
        flash(msg, "success")
    except Exception as e:
        flash(f"Erro ao salvar ausência: {str(e)}", "danger")

    return redirect(url_for('horarios.ver_horarios') + '#secao-ausencias')

@horarios_bp.route('/horarios/editar_ausencia/<int:id>')
@login_required
def editar_ausencia(id):
    with closing(get_db()) as conn:
        aus = conn.execute("""
            SELECT id, funcionario_id, motivo, data_inicio, data_fim, hora_inicio, hora_fim 
            FROM ausencias WHERE id = ?
        """, (id,)).fetchone()
        funcs = conn.execute("SELECT id, nome FROM funcionarios WHERE ativo = 1 ORDER BY nome").fetchall()

    if not aus:
        return redirect('/horarios#secao-ausencias')

    a_id, f_id, motivo, d_in, d_fim, h_in, h_fim = aus
    opts_funcs = "".join([f'<option value="{f[0]}" {"selected" if f[0]==f_id else ""}>{escape(f[1])}</option>' for f in funcs])

    menu_html = render_template('menu_navegacao.html')

    return f"""<!doctype html>
<html lang="pt-BR">
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <meta name="csrf-token" content="{csrf_token()}">
    <title>Editar Ausência — InfoMonitor</title>
    <link rel="icon" href="/static/favicon.ico" type="image/x-icon">
    <link rel="stylesheet" href="/static/ui.css?v=layout-20261207-1">
    <link rel="stylesheet" href="/static/menu_navegacao.css?v=menu-20261217-1">
    <script src="/static/csrf.js"></script>
    <script src="/static/ui.js?v=menu-20261023-1" defer></script>
</head>
<body>
<header class="barra-site">
    {menu_html}
</header>
<main id="conteudo-principal" class="container" style="max-width: 860px; width: 100%; box-sizing: border-box; margin: 16px auto 32px auto; padding: 0 var(--space-4);">
    <div class="nav-bar d-flex justify-between align-center flex-wrap gap-2" style="margin-bottom: var(--space-4);">
        <div class="d-flex align-center gap-2">
            <h2 style="margin: 0; font-size: var(--font-size-lg);">✏️ Editar Ausência / Licença</h2>
        </div>
        <div>
            <a href="/horarios#secao-ausencias" class="btn btn-secondary">⬅️ Voltar às Ausências</a>
        </div>
    </div>
    <div class="card edicao-ausencia-card" style="max-width: 560px; width: 100%; box-sizing: border-box; margin: 0 auto; padding: 20px;">
        <form action="/horarios/salvar_ausencia" method="POST" style="display: flex; flex-direction: column; gap: 12px; width: 100%; box-sizing: border-box;">
            <input type="hidden" name="csrf_token" value="{csrf_token()}">
            <input type="hidden" name="id" value="{a_id}">
            
            <div style="width: 100%;">
                <label style="font-size: 0.85em; font-weight: 600; display: block; margin-bottom: 4px;">Técnico:</label>
                <select name="funcionario_id" required style="width: 100%; box-sizing: border-box; padding: 8px;">
                    {opts_funcs}
                </select>
            </div>

            <div style="width: 100%;">
                <label style="font-size: 0.85em; font-weight: 600; display: block; margin-bottom: 4px;">Motivo:</label>
                <input type="text" name="motivo" value="{escape(motivo)}" required style="width: 100%; box-sizing: border-box; padding: 8px;">
            </div>

            <div style="display: flex; flex-wrap: wrap; gap: 10px; width: 100%;">
                <div style="flex: 1 1 140px; min-width: 0;">
                    <label style="font-size: 0.85em; font-weight: 600; display: block; margin-bottom: 4px;">Data Início:</label>
                    <input type="date" name="data_inicio" value="{d_in}" required style="width: 100%; box-sizing: border-box; padding: 8px;">
                </div>
                <div style="flex: 1 1 140px; min-width: 0;">
                    <label style="font-size: 0.85em; font-weight: 600; display: block; margin-bottom: 4px;">Hora Início (Opcional):</label>
                    <input type="time" name="hora_inicio" value="{h_in or ''}" style="width: 100%; box-sizing: border-box; padding: 8px;">
                </div>
            </div>

            <div style="display: flex; flex-wrap: wrap; gap: 10px; width: 100%;">
                <div style="flex: 1 1 140px; min-width: 0;">
                    <label style="font-size: 0.85em; font-weight: 600; display: block; margin-bottom: 4px;">Data Fim:</label>
                    <input type="date" name="data_fim" value="{d_fim}" required style="width: 100%; box-sizing: border-box; padding: 8px;">
                </div>
                <div style="flex: 1 1 140px; min-width: 0;">
                    <label style="font-size: 0.85em; font-weight: 600; display: block; margin-bottom: 4px;">Hora Fim (Opcional):</label>
                    <input type="time" name="hora_fim" value="{h_fim or ''}" style="width: 100%; box-sizing: border-box; padding: 8px;">
                </div>
            </div>

            <div class="d-flex gap-2 flex-wrap" style="margin-top: 8px;">
                <button type="submit" class="btn btn-primary">Salvar Ausência</button>
                <a href="/horarios#secao-ausencias" class="btn btn-secondary" style="text-align: center;">Cancelar</a>
            </div>
        </form>
    </div>
</main>
</body>
</html>
"""

@horarios_bp.route('/horarios/excluir_ausencia/<int:id>', methods=['POST'])
@login_required
def excluir_ausencia(id):
    destino = destino_redirect_seguro(request.referrer, url_for('horarios.ver_horarios') + '#secao-ausencias')
    try:
        with closing(get_db()) as conn, conn:
            ausencia = conn.execute("SELECT funcionario_id, motivo, data_inicio, data_fim FROM ausencias WHERE id = ?", (id,)).fetchone()
            if not ausencia:
                flash("Ausência não encontrada ou já excluída.", "warning")
                return redirect(destino)

            conn.execute("DELETE FROM ausencias WHERE id = ?", (id,))
            conn.commit()

        registrar_acao_admin('excluir_ausencia', {
            'ausencia_id': id,
            'funcionario_id': ausencia['funcionario_id'],
            'motivo': ausencia['motivo'],
            'data_inicio': ausencia['data_inicio'],
            'data_fim': ausencia['data_fim'],
        })
        flash(f"Ausência ({ausencia['motivo']}) excluída com sucesso!", "success")
    except Exception as e:
        flash(f"Erro ao excluir ausência: {str(e)}", "danger")

    return redirect(destino)

DIAS_SEMANA_PT = {
    0: 'Segunda-feira',
    1: 'Terça-feira',
    2: 'Quarta-feira',
    3: 'Quinta-feira',
    4: 'Sexta-feira',
    5: 'Sábado',
    6: 'Domingo',
}

def sanitizar_texto_excel(valor):
    if valor is None:
        return ''
    s = str(valor)
    if s and s[0] in ('=', '+', '-', '@'):
        return "'" + s
    return s

def gerar_planilha_ausencias(conn, ausencia_inicio=None, ausencia_fim=None, ausencia_motivo=None):
    """Gera planilha Excel (.xlsx) contendo as ausências diárias expandidas e formatadas."""
    ausencia_inicio = (ausencia_inicio or '').strip()
    ausencia_fim = (ausencia_fim or '').strip()
    ausencia_motivo = (ausencia_motivo or '').strip()

    filtro_ausencias = bool(ausencia_inicio or ausencia_fim or ausencia_motivo)
    cursor = conn.cursor()

    if filtro_ausencias:
        limite_inicio = ausencia_inicio or '0001-01-01'
        limite_fim = ausencia_fim or '9999-12-31'
        cursor.execute("""
            SELECT a.id, f.nome, a.motivo, a.data_inicio, a.data_fim, a.hora_inicio, a.hora_fim
            FROM ausencias a
            JOIN funcionarios f ON f.id = a.funcionario_id
            WHERE a.data_fim >= ? AND a.data_inicio <= ? AND (? = '' OR a.motivo = ?)
            ORDER BY a.data_inicio ASC, f.nome ASC
        """, (limite_inicio, limite_fim, ausencia_motivo, ausencia_motivo))
    else:
        hoje_iso = date.today().isoformat()
        cursor.execute("""
            SELECT a.id, f.nome, a.motivo, a.data_inicio, a.data_fim, a.hora_inicio, a.hora_fim
            FROM ausencias a
            JOIN funcionarios f ON f.id = a.funcionario_id
            WHERE a.data_fim >= ?
            ORDER BY a.data_inicio ASC, f.nome ASC
        """, (hoje_iso,))

    registros = cursor.fetchall()
    registros.extend(linhas_folga(conn, ausencia_inicio, ausencia_fim, ausencia_motivo))

    if filtro_ausencias:
        recorte_inicio = ausencia_inicio or '0001-01-01'
        recorte_fim = ausencia_fim or '9999-12-31'
    else:
        recorte_inicio = date.today().isoformat()
        recorte_fim = '9999-12-31'

    linhas_expandidas = []
    for reg in registros:
        a_id = reg[0]
        f_nome = reg[1]
        motivo = reg[2]
        dt_in_str = reg[3]
        dt_fim_str = reg[4]
        h_in = (reg[5] or '').strip()
        h_out = (reg[6] or '').strip()

        start_str = dt_in_str if a_id is None else max(dt_in_str, recorte_inicio)
        end_str = min(dt_fim_str, recorte_fim)
        if start_str > end_str:
            continue

        d_cur = date.fromisoformat(start_str)
        d_fim = date.fromisoformat(end_str)

        if h_in and h_out:
            horario_txt = f"{h_in} - {h_out}"
        else:
            horario_txt = "Dia Inteiro"

        while d_cur <= d_fim:
            linhas_expandidas.append((d_cur, f_nome, motivo, horario_txt, a_id))
            if d_cur == d_fim:
                break
            d_cur += timedelta(days=1)

    linhas_expandidas.sort(key=lambda item: (item[0], item[1].lower(), item[4]))

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Ausências"
    ws.views.sheetView[0].showGridLines = True

    cabecalho = ["Data", "Dia da semana", "Funcionário", "Motivo", "Horário"]
    fonte_cabecalho = Font(name='Segoe UI', size=11, bold=True, color='FFFFFF')
    fill_cabecalho = PatternFill(start_color='1F4E79', end_color='1F4E79', fill_type='solid')
    borda_fina = Border(
        left=Side(style='thin', color='CBD5E1'),
        right=Side(style='thin', color='CBD5E1'),
        top=Side(style='thin', color='CBD5E1'),
        bottom=Side(style='thin', color='CBD5E1')
    )
    alinhamento_centro = Alignment(horizontal='center', vertical='center')
    alinhamento_esquerda = Alignment(horizontal='left', vertical='center')
    fonte_dados = Font(name='Segoe UI', size=10, color='1E293B')

    for col_idx, texto in enumerate(cabecalho, 1):
        cell = ws.cell(row=1, column=col_idx, value=texto)
        cell.font = fonte_cabecalho
        cell.fill = fill_cabecalho
        cell.alignment = alinhamento_centro
        cell.border = borda_fina
    ws.row_dimensions[1].height = 24
    ws.freeze_panes = 'A2'

    linha_idx = 1
    for d_obj, f_nome, motivo, horario_txt, _ in linhas_expandidas:
        linha_idx += 1
        dia_semana_txt = DIAS_SEMANA_PT.get(d_obj.weekday(), '')
        nome_limpo = sanitizar_texto_excel(f_nome)
        motivo_limpo = sanitizar_texto_excel(motivo)

        c1 = ws.cell(row=linha_idx, column=1, value=d_obj)
        c1.number_format = 'dd/mm/yyyy'
        c1.font = fonte_dados
        c1.alignment = alinhamento_centro
        c1.border = borda_fina

        c2 = ws.cell(row=linha_idx, column=2, value=dia_semana_txt)
        c2.font = fonte_dados
        c2.alignment = alinhamento_centro
        c2.border = borda_fina

        c3 = ws.cell(row=linha_idx, column=3, value=nome_limpo)
        c3.font = fonte_dados
        c3.alignment = alinhamento_esquerda
        c3.border = borda_fina

        c4 = ws.cell(row=linha_idx, column=4, value=motivo_limpo)
        c4.font = fonte_dados
        c4.alignment = alinhamento_esquerda
        c4.border = borda_fina

        c5 = ws.cell(row=linha_idx, column=5, value=horario_txt)
        c5.font = fonte_dados
        c5.alignment = alinhamento_centro
        c5.border = borda_fina

        ws.row_dimensions[linha_idx].height = 20

    max_col_letra = get_column_letter(len(cabecalho))
    ws.auto_filter.ref = f"A1:{max_col_letra}{max(linha_idx, 1)}"

    for col in ws.columns:
        col_letter = get_column_letter(col[0].column)
        max_len = 0
        for cell in col:
            val = str(cell.value or '')
            if len(val) > max_len:
                max_len = len(val)
        ws.column_dimensions[col_letter].width = min(max(max_len + 4, 12), 40)

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf

@horarios_bp.route('/horarios/exportar_ausencias')
@login_required
def exportar_ausencias():
    ausencia_inicio = request.args.get('ausencia_inicio', '').strip()
    ausencia_fim = request.args.get('ausencia_fim', '').strip()
    ausencia_motivo = request.args.get('ausencia_motivo', '').strip()

    try:
        for valor in (ausencia_inicio, ausencia_fim):
            if valor:
                validar_data(valor)
        if ausencia_inicio and ausencia_fim and ausencia_inicio > ausencia_fim:
            raise ValueError()
    except ValueError:
        return 'Informe um período válido.', 400

    try:
        with closing(get_db()) as conn:
            buffer = gerar_planilha_ausencias(
                conn,
                ausencia_inicio=ausencia_inicio,
                ausencia_fim=ausencia_fim,
                ausencia_motivo=ausencia_motivo
            )
    except Exception:
        logging.getLogger(__name__).exception('Falha ao exportar ausências')
        return 'Não foi possível exportar as ausências no momento.', 500

    nome_arquivo = f"ausencias_dia_a_dia_{date.today():%Y%m%d}.xlsx"
    return send_file(
        buffer,
        as_attachment=True,
        download_name=nome_arquivo,
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    )

@horarios_bp.route('/horarios/excluir_dia_inteiro/<data_sabado>', methods=['POST'])
@login_required
def excluir_dia_inteiro(data_sabado):
    try:
        with closing(get_db()) as conn, conn:
            count = conn.execute("SELECT COUNT(*) FROM escala_sabado WHERE data_sabado = ?", (data_sabado,)).fetchone()[0]
            conn.execute("DELETE FROM escala_sabado WHERE data_sabado = ?", (data_sabado,))
            conn.commit()

        registrar_acao_admin('excluir_dia_inteiro_escala', {
            'data_sabado': data_sabado,
            'escalas_excluidas': count,
        })
        flash(f"Escala do dia {data_sabado} excluída ({count} registros removidos).", "success")
    except Exception as e:
        flash(f"Erro ao excluir dia da escala: {str(e)}", "danger")

    return redirect(url_for('horarios.ver_horarios', data_filtro_sabado=data_sabado) + '#secao-escala-sabado')

@horarios_bp.route('/horarios/novo_cargo', methods=['POST'])
@login_required
def novo_cargo():
    nome = request.form.get('nome_cargo', '').strip()
    if not nome:
        flash("Informe o nome do cargo.", "warning")
        return redirect('/horarios#secao-cargos-jornadas')
    try:
        with closing(get_db()) as conn, conn:
            cursor = conn.cursor()
            try:
                cursor.execute("INSERT INTO cargos (nome) VALUES (?)", (nome,))
                conn.commit()
                flash(f"Cargo '{nome}' cadastrado com sucesso!", "success")
            except sqlite3.IntegrityError:
                flash(f"O cargo '{nome}' já existe.", "warning")
    except Exception as e:
        flash(f"Erro ao cadastrar cargo: {str(e)}", "danger")
    return redirect('/horarios#secao-cargos-jornadas')

@horarios_bp.route('/horarios/excluir_cargo/<int:id>', methods=['POST'])
@login_required
def excluir_cargo(id):
    try:
        with closing(get_db()) as conn, conn:
            em_uso = conn.execute("SELECT COUNT(*) FROM funcionarios WHERE cargo_id = ?", (id,)).fetchone()[0]
            if em_uso > 0:
                flash(f"Não é possível excluir este cargo: há {em_uso} funcionário(s) vinculado(s) a ele.", "danger")
                return redirect('/horarios#secao-cargos-jornadas')

            cargo = conn.execute("SELECT nome FROM cargos WHERE id = ?", (id,)).fetchone()
            if not cargo:
                flash("Cargo não encontrado.", "warning")
                return redirect('/horarios#secao-cargos-jornadas')

            conn.execute("DELETE FROM cargos WHERE id = ?", (id,))
            conn.commit()

        registrar_acao_admin('excluir_cargo', {
            'cargo_id': id,
            'nome': cargo['nome'],
        })
        flash(f"Cargo '{cargo['nome']}' excluído com sucesso!", "success")
    except Exception as e:
        flash(f"Erro ao excluir cargo: {str(e)}", "danger")

    return redirect('/horarios#secao-cargos-jornadas')

@horarios_bp.route('/horarios/nova_jornada', methods=['POST'])
@login_required
def nova_jornada():
    descricao = request.form.get('descricao', '').strip()
    tipo = request.form.get('tipo', 'Semana').strip()
    m_in = request.form.get('m_in', '').strip()
    m_out = request.form.get('m_out', '').strip()
    almoco_in = request.form.get('almoco_in', '').strip()
    almoco_out = request.form.get('almoco_out', '').strip()
    tarde_in = request.form.get('tarde_in', '').strip()
    tarde_out = request.form.get('tarde_out', '').strip()

    if not descricao or not m_in or not m_out:
        flash("Preencha descrição, início e fim da manhã.", "warning")
        return redirect('/horarios#secao-cargos-jornadas')

    try:
        with closing(get_db()) as conn, conn:
            conn.execute("""
                INSERT INTO jornadas (descricao, tipo, manha_inicio, manha_fim, almoco_inicio, almoco_fim, tarde_inicio, tarde_fim)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (descricao, tipo, m_in, m_out, almoco_in, almoco_out, tarde_in, tarde_out))
            conn.commit()
        flash(f"Jornada '{descricao}' cadastrada com sucesso!", "success")
    except Exception as e:
        flash(f"Erro ao cadastrar jornada: {str(e)}", "danger")
    return redirect('/horarios#secao-cargos-jornadas')

@horarios_bp.route('/horarios/excluir_jornada/<int:id>', methods=['POST'])
@login_required
def excluir_jornada(id):
    try:
        with closing(get_db()) as conn, conn:
            em_uso = conn.execute("SELECT COUNT(*) FROM funcionarios WHERE jornada_id = ?", (id,)).fetchone()[0]
            if em_uso > 0:
                flash(f"Não é possível excluir esta jornada: há {em_uso} funcionário(s) vinculado(s) a ela.", "danger")
                return redirect('/horarios#secao-cargos-jornadas')

            jornada = conn.execute("SELECT descricao, tipo FROM jornadas WHERE id = ?", (id,)).fetchone()
            if not jornada:
                flash("Jornada não encontrada.", "warning")
                return redirect('/horarios#secao-cargos-jornadas')

            conn.execute("DELETE FROM jornadas WHERE id = ?", (id,))
            conn.commit()

        registrar_acao_admin('excluir_jornada', {
            'jornada_id': id,
            'descricao': jornada['descricao'],
            'tipo': jornada['tipo'],
        })
        flash(f"Jornada '{jornada['descricao']}' excluída com sucesso!", "success")
    except Exception as e:
        flash(f"Erro ao excluir jornada: {str(e)}", "danger")

    return redirect('/horarios#secao-cargos-jornadas')

@horarios_bp.route('/horarios/registrar_troca', methods=['POST'])
@login_required
def registrar_troca():
    data = request.form.get('data_sabado', '')
    motivo = request.form.get('motivo', '').strip()
    try:
        titular = int(request.form.get('substituido_id', ''))
        substituto = int(request.form.get('substituto_id', ''))
        if len(motivo) > 500:
            raise ValueError('O motivo deve ter até 500 caracteres.')
        with closing(get_db()) as conn, conn:
            conn.execute('BEGIN IMMEDIATE')
            aplicar_troca(conn, data, titular, substituto, motivo, session['user_id'])
    except ValueError as erro:
        return jsonify(erro=str(erro)), 400
    
    # Auditoria: registro de troca (Opção 3)
    registrar_acao_admin('registrar_troca', {
        'data_sabado': data,
        'titular_id': titular,
        'substituto_id': substituto,
        'motivo': motivo,
    })
    
    return redirect(url_for('horarios.ver_horarios', data_cobertura=data, data_trocas=data,
                            data_filtro_sabado=data if validar_data(data).weekday() == 5 else '') + '#secao-trocas')

@horarios_bp.route('/horarios/excluir_funcionario/<int:id>', methods=['POST'])
@login_required
def excluir_funcionario(id):
    try:
        with closing(get_db()) as conn, conn:
            funcionario = conn.execute("SELECT nome FROM funcionarios WHERE id = ?", (id,)).fetchone()
            if not funcionario:
                flash("Funcionário não encontrado.", "warning")
                return redirect('/horarios#secao-equipe')

            cursor = conn.cursor()
            cursor.execute("DELETE FROM escala_sabado WHERE funcionario_id = ?", (id,))
            cursor.execute("DELETE FROM ausencias WHERE funcionario_id = ?", (id,))
            cursor.execute("DELETE FROM substituicoes_periodo WHERE titular_id = ? OR substituto_id = ?", (id, id))
            cursor.execute("DELETE FROM trocas_sabado WHERE funcionario_substituido_id = ? OR funcionario_substituto_id = ?", (id, id))
            cursor.execute("DELETE FROM jornadas_dia WHERE funcionario_id = ?", (id,))
            cursor.execute("DELETE FROM ajustes_jornada WHERE funcionario_id = ?", (id,))
            cursor.execute("DELETE FROM funcionarios WHERE id = ?", (id,))
            conn.commit()

        registrar_acao_admin('excluir_funcionario', {
            'funcionario_id': id,
            'nome': funcionario['nome'],
        })
        flash(f"Funcionário '{funcionario['nome']}' excluído com sucesso!", "success")
    except Exception as e:
        flash(f"Erro ao excluir funcionário: {str(e)}", "danger")

    return redirect('/horarios#secao-equipe')

@horarios_bp.route('/horarios/excluir_escala_sabado/<int:id>', methods=['POST'])
@login_required
def excluir_escala_sabado(id):
    destino = destino_redirect_seguro(request.referrer, url_for('horarios.ver_horarios') + '#secao-escala-sabado')
    try:
        with closing(get_db()) as conn, conn:
            escala = conn.execute("SELECT data_sabado, funcionario_id, horario FROM escala_sabado WHERE id = ?", (id,)).fetchone()
            if not escala:
                flash("Item da escala não encontrado.", "warning")
                return redirect(destino)

            conn.execute("DELETE FROM escala_sabado WHERE id = ?", (id,))
            conn.commit()

        registrar_acao_admin('excluir_escala_sabado', {
            'escala_id': id,
            'data_sabado': escala['data_sabado'],
            'funcionario_id': escala['funcionario_id'],
            'horario': escala['horario'],
        })
        flash("Item da escala de sábado excluído com sucesso!", "success")
    except Exception as e:
        flash(f"Erro ao excluir item da escala: {str(e)}", "danger")

    return redirect(destino)


@horarios_bp.route('/horarios/gerar_sugestao_domingo', methods=['POST'])
@login_required
def gerar_sugestao_domingo():
    if not pode_editar_horarios():
        flash("Acesso não autorizado.", "danger")
        return redirect('/horarios#secao-escala-domingo')

    data_inicio = request.form.get('data_inicio_gerar', '').strip()
    qtd = request.form.get('qtd_domingos', '4')

    if not data_inicio:
        flash("Informe a data de início para o rodízio.", "warning")
        return redirect('/horarios#secao-escala-domingo')

    try:
        dt = validar_data(data_inicio)
        if dt.weekday() != 6:
            flash(f"A data selecionada ({dt.strftime('%d/%m/%Y')}) não é um domingo!", "warning")
            return redirect('/horarios#secao-escala-domingo')

        with closing(get_db()) as conn, conn:
            autor = session.get('usuario') or str(session.get('user_id', 'sistema'))
            total = gerar_rodizio_domingo(conn, data_inicio, qtd, autor)

        registrar_acao_admin('gerar_rodizio_domingo', {
            'data_inicio': data_inicio,
            'qtd_domingos': qtd,
            'total_gerado': total,
        })
        flash(f"Rodízio de Sobreaviso para TEF gerado com sucesso para {total} domingo(s)!", "success")
    except ValueError as ve:
        flash(f"Não foi possível gerar rodízio: {str(ve)}", "warning")
    except Exception as e:
        flash(f"Erro ao gerar rodízio de domingo: {str(e)}", "danger")

    return redirect('/horarios#secao-escala-domingo')


@horarios_bp.route('/horarios/adicionar_item_escala_domingo', methods=['POST'])
@login_required
def adicionar_item_escala_domingo():
    if not pode_editar_horarios():
        flash("Acesso não autorizado.", "danger")
        return redirect('/horarios#secao-escala-domingo')

    data_domingo = request.form.get('data_domingo', '').strip()
    funcionario_id = request.form.get('funcionario_id', '').strip()
    observacao = (request.form.get('observacao') or 'Sobreaviso TEF').strip()

    if not data_domingo or not funcionario_id:
        flash("Selecione o domingo e o funcionário para a escala.", "warning")
        return redirect('/horarios#secao-escala-domingo')

    try:
        dt = validar_data(data_domingo)
        if dt.weekday() != 6:
            flash(f"A data selecionada ({dt.strftime('%d/%m/%Y')}) não é um domingo!", "warning")
            return redirect('/horarios#secao-escala-domingo')

        f_id = int(funcionario_id)
        autor = session.get('usuario') or str(session.get('user_id', 'sistema'))

        with closing(get_db()) as conn, conn:
            existe = conn.execute("SELECT id FROM escala_domingo WHERE data_domingo = ?", (data_domingo,)).fetchone()
            if existe:
                conn.execute("""
                    UPDATE escala_domingo
                    SET funcionario_id = ?, horario = 'Sobreaviso TEF', observacao = ?, registrado_por = ?
                    WHERE id = ?
                """, (f_id, observacao, autor, existe[0]))
            else:
                conn.execute("""
                    INSERT INTO escala_domingo (data_domingo, funcionario_id, horario, observacao, registrado_por)
                    VALUES (?, ?, 'Sobreaviso TEF', ?, ?)
                """, (data_domingo, f_id, observacao, autor))

        registrar_acao_admin('adicionar_item_escala_domingo', {
            'data_domingo': data_domingo,
            'funcionario_id': f_id,
            'observacao': observacao,
        })
        flash("Plantão de Sobreaviso de domingo registrado com sucesso!", "success")
    except Exception as e:
        flash(f"Erro ao registrar escala de domingo: {str(e)}", "danger")

    return redirect('/horarios#secao-escala-domingo')


@horarios_bp.route('/horarios/excluir_escala_domingo/<int:id>', methods=['POST'])
@login_required
def excluir_escala_domingo(id):
    if not pode_editar_horarios():
        flash("Acesso não autorizado.", "danger")
        return redirect('/horarios#secao-escala-domingo')

    destino = destino_redirect_seguro(request.referrer, url_for('horarios.ver_horarios') + '#secao-escala-domingo')
    try:
        with closing(get_db()) as conn, conn:
            escala = conn.execute("SELECT data_domingo, funcionario_id, horario FROM escala_domingo WHERE id = ?", (id,)).fetchone()
            if not escala:
                flash("Item da escala de domingo não encontrado.", "warning")
                return redirect(destino)

            conn.execute("DELETE FROM escala_domingo WHERE id = ?", (id,))
            conn.commit()

        registrar_acao_admin('excluir_escala_domingo', {
            'escala_id': id,
            'data_domingo': escala['data_domingo'],
            'funcionario_id': escala['funcionario_id'],
            'horario': escala['horario'],
        })
        flash("Plantão do domingo excluído com sucesso!", "success")
    except Exception as e:
        flash(f"Erro ao excluir escala de domingo: {str(e)}", "danger")

    return redirect(destino)


def _obter_opcoes_funcionarios_domingo(conn, f_id_selecionado):
    cursor = conn.cursor()
    cursor.execute("""
        SELECT id, nome
        FROM funcionarios
        WHERE ativo = 1 AND participa_sobreaviso_domingo = 1
        ORDER BY prioridade ASC, nome ASC
    """)
    elegiveis = cursor.fetchall()

    opts = []
    encontrado = False
    f_id_sel_int = None
    try:
        if f_id_selecionado is not None and str(f_id_selecionado).strip():
            f_id_sel_int = int(f_id_selecionado)
    except (ValueError, TypeError):
        f_id_sel_int = None

    for f in elegiveis:
        sel = 'selected' if (f_id_sel_int is not None and f[0] == f_id_sel_int) else ''
        if sel:
            encontrado = True
        opts.append(f'<option value="{f[0]}" {sel}>{escape(f[1])}</option>')

    if f_id_sel_int is not None and not encontrado:
        cursor.execute("SELECT id, nome FROM funcionarios WHERE id = ?", (f_id_sel_int,))
        func_atual = cursor.fetchone()
        if func_atual:
            opts.insert(0, f'<option value="{func_atual[0]}" selected>{escape(func_atual[1])} (Sem habilitação — selecione outro funcionário)</option>')

    return "".join(opts)


def _render_form_editar_escala_domingo(item_id, data_domingo, funcionario_id, observacao, erro_msg=None, status_code=200):
    with closing(get_db()) as conn:
        opts_funcs = _obter_opcoes_funcionarios_domingo(conn, funcionario_id)

    erro_html = ""
    if erro_msg:
        erro_html = f'<div class="alert alert-danger" style="margin-bottom: 15px; padding: 10px 14px; border-radius: 6px; background: #fde8e8; border: 1px solid #f8b4b4; color: #9b1c1c; font-size: 0.9rem;">{escape(erro_msg)}</div>'

    val_data = escape(str(data_domingo or ''))
    val_obs = escape(str(observacao if observacao is not None else 'Sobreaviso TEF'))

    html = f"""<!doctype html>
<html lang="pt-BR">
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <meta name="csrf-token" content="{csrf_token()}">
    <title>Editar Plantão de Domingo — InfoMonitor</title>
    <link rel="icon" href="/static/favicon.ico" type="image/x-icon">
    <link rel="stylesheet" href="/static/ui.css">
    <link rel="stylesheet" href="/static/menu_navegacao.css?v=menu-20261217-1">
    <script src="/static/csrf.js"></script>
    <script src="/static/ui.js" defer></script>
</head>
<body style="background: var(--cor-fundo, #f4f6f9); min-height: 100vh; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; padding: 20px;">
    <div style="max-width: 500px; margin: 40px auto; background: var(--cor-superficie, #ffffff); border: 1px solid var(--cor-borda, #e2e8f0); border-radius: 8px; padding: 24px; box-shadow: 0 4px 6px -1px rgba(0, 0, 0, 0.1);">
        <h3 style="margin-top: 0; margin-bottom: 16px; color: #d35400; font-size: 1.2rem; display: flex; align-items: center; gap: 8px;">
            ✏️ Editar Plantão de Domingo (TEF)
        </h3>
        {erro_html}
        <form method="POST" action="/horarios/editar_item_escala_domingo/{item_id}" style="display: grid; gap: 14px;">
            <input type="hidden" name="csrf_token" value="{csrf_token()}">
            <div>
                <label style="display: block; font-size: 0.85em; font-weight: 600; margin-bottom: 6px;">Domingo:</label>
                <input type="date" name="data_domingo" value="{val_data}" required class="form-control" style="width: 100%; padding: 8px; border: 1px solid #cbd5e1; border-radius: 6px;">
            </div>
            <div>
                <label style="display: block; font-size: 0.85em; font-weight: 600; margin-bottom: 6px;">Técnico / Colaborador (Sobreaviso TEF):</label>
                <select name="funcionario_id" required class="form-select" style="width: 100%; padding: 8px; border: 1px solid #cbd5e1; border-radius: 6px;">
                    {opts_funcs}
                </select>
            </div>
            <div>
                <label style="display: block; font-size: 0.85em; font-weight: 600; margin-bottom: 6px;">Observação (Opcional, máx. 500 caracteres):</label>
                <input type="text" name="observacao" value="{val_obs}" maxlength="500" class="form-control" style="width: 100%; padding: 8px; border: 1px solid #cbd5e1; border-radius: 6px;">
            </div>
            <div style="display: flex; gap: 10px; margin-top: 8px;">
                <button type="submit" class="btn btn-primary" style="flex: 1;">Salvar Alteração</button>
                <a href="/horarios?data_inicio_domingo={val_data}&data_fim_domingo={val_data}#secao-escala-domingo" class="btn btn-secondary" style="flex: 1; text-align: center; text-decoration: none;">Cancelar</a>
            </div>
        </form>
    </div>
</body>
</html>"""
    return html, status_code


@horarios_bp.route('/horarios/editar_item_escala_domingo/<int:id>', methods=['GET', 'POST'])
@login_required
def editar_item_escala_domingo(id):
    if not pode_editar_horarios():
        flash("Acesso não autorizado.", "danger")
        return redirect('/horarios#secao-escala-domingo')

    with closing(get_db()) as conn:
        item = conn.execute(
            "SELECT id, data_domingo, funcionario_id, horario, observacao FROM escala_domingo WHERE id = ?",
            (id,)
        ).fetchone()

    if not item:
        abort(404)

    if request.method == 'GET':
        return _render_form_editar_escala_domingo(
            item['id'], item['data_domingo'], item['funcionario_id'], item['observacao'] or 'Sobreaviso TEF'
        )

    # POST
    nova_data = request.form.get('data_domingo', '').strip()
    funcionario_id_raw = request.form.get('funcionario_id', '').strip()
    nova_obs = request.form.get('observacao', '').strip()
    if not nova_obs:
        nova_obs = 'Sobreaviso TEF'

    try:
        dt = validar_data(nova_data)
        if dt.weekday() != 6:
            return _render_form_editar_escala_domingo(
                id, nova_data, funcionario_id_raw, nova_obs,
                f"A data selecionada ({dt.strftime('%d/%m/%Y')}) não é um domingo!", 400
            )
    except Exception:
        return _render_form_editar_escala_domingo(
            id, nova_data, funcionario_id_raw, nova_obs,
            "Data inválida informada.", 400
        )

    try:
        f_id = int(funcionario_id_raw)
    except (ValueError, TypeError):
        return _render_form_editar_escala_domingo(
            id, nova_data, funcionario_id_raw, nova_obs,
            "Selecione um funcionário válido.", 400
        )

    with closing(get_db()) as conn:
        func = conn.execute(
            "SELECT id, ativo, participa_sobreaviso_domingo FROM funcionarios WHERE id = ?",
            (f_id,)
        ).fetchone()
    if not func or not func['ativo'] or not func['participa_sobreaviso_domingo']:
        return _render_form_editar_escala_domingo(
            id, nova_data, f_id, nova_obs,
            "O funcionário deve estar ativo e participar do Sobreaviso TEF.", 400
        )

    if len(nova_obs) > 500:
        return _render_form_editar_escala_domingo(
            id, nova_data, f_id, nova_obs,
            "A observação deve ter no máximo 500 caracteres.", 400
        )

    # Transação atômica BEGIN IMMEDIATE
    with closing(get_db()) as conn:
        conn.execute("BEGIN IMMEDIATE")
        item_atual = conn.execute(
            "SELECT id, data_domingo, funcionario_id, horario, observacao, registrado_por FROM escala_domingo WHERE id = ?",
            (id,)
        ).fetchone()
        if not item_atual:
            conn.rollback()
            abort(404)

        ocupado = conn.execute(
            "SELECT id FROM escala_domingo WHERE data_domingo = ? AND id != ?",
            (nova_data, id)
        ).fetchone()
        if ocupado:
            conn.rollback()
            return _render_form_editar_escala_domingo(
                id, nova_data, f_id, nova_obs,
                "Já existe um plantão de domingo cadastrado para esta data.", 409
            )

        autor = session.get('usuario') or str(session.get('user_id', 'sistema'))
        horario_preservado = item_atual['horario'] or 'Sobreaviso TEF'

        conn.execute("""
            UPDATE escala_domingo
            SET data_domingo = ?, funcionario_id = ?, observacao = ?, registrado_por = ?
            WHERE id = ?
        """, (nova_data, f_id, nova_obs, autor, id))
        conn.commit()

    # Auditoria após commit
    registrar_acao_admin('editar_item_escala_domingo', {
        'escala_id': id,
        'antes': {
            'data_domingo': item_atual['data_domingo'],
            'funcionario_id': item_atual['funcionario_id'],
            'horario': item_atual['horario'],
            'observacao': item_atual['observacao'],
            'registrado_por': item_atual['registrado_por'],
        },
        'depois': {
            'data_domingo': nova_data,
            'funcionario_id': f_id,
            'horario': horario_preservado,
            'observacao': nova_obs,
            'registrado_por': autor,
        }
    })

    flash("Plantão de Sobreaviso de domingo atualizado com sucesso!", "success")
    return redirect(url_for('horarios.ver_horarios', data_inicio_domingo=nova_data, data_fim_domingo=nova_data) + '#secao-escala-domingo')


@horarios_bp.route('/horarios/login', methods=['GET', 'POST'])
def login():
    # FIX: login por senha única fixa removido. Agora usa o mesmo login de usuário do painel de bancos.
    return redirect(url_for('bancos.admin_login', next='/horarios'))

@horarios_bp.route('/horarios/logout', methods=['POST'])
def logout():
    user_id = session.get('user_id')
    user_nome = session.get('user_nome')
    session.clear()
    if user_id and user_nome:
        from seguranca import registrar_logout
        registrar_logout(user_id, user_nome)
    return redirect(url_for('horarios.ver_horarios'))


@horarios_bp.route('/horarios/substituicao_periodo', methods=['POST'])
@login_required
def salvar_substituicao_periodo():
    try:
        titular = int(request.form.get('titular_id', ''))
        substituto = int(request.form.get('substituto_id', ''))
    except ValueError:
        return 'Selecione dois funcionários válidos.', 400
    try:
        with closing(get_db()) as conn, conn:
            conn.execute('BEGIN IMMEDIATE')
            registrar_substituicao(conn, titular, substituto,
                request.form.get('data_inicio', ''), request.form.get('data_fim', ''),
                request.form.get('motivo', '').strip(), session['user_id'])
    except ValueError as erro:
        return str(erro), 400
    
    # Auditoria: substituição de período (Opção 3)
    registrar_acao_admin('salvar_substituicao_periodo', {
        'titular_id': titular,
        'substituto_id': substituto,
        'data_inicio': request.form.get('data_inicio', ''),
        'data_fim': request.form.get('data_fim', ''),
        'motivo': request.form.get('motivo', '').strip(),
    })
    
    return redirect('/horarios#secao-trocas')


@horarios_bp.route('/horarios/ajuste_jornada', methods=['POST'])
@login_required
def salvar_ajuste_jornada():
    destino = url_for('horarios.ver_horarios') + '#secao-ajustes-jornada'
    campos = {c: request.form.get(c, '').strip() for c in
              ('data_inicio', 'data_fim', 'entrada', 'saida', 'almoco_inicio', 'almoco_fim', 'motivo')}
    try:
        funcionario_id = int(request.form.get('funcionario_id', ''))
    except ValueError:
        flash('Selecione um funcionário válido.', 'danger')
        return redirect(destino)
    try:
        with closing(get_db()) as conn, conn:
            conn.execute('BEGIN IMMEDIATE')
            ajuste_id, dias, com_ausencia = registrar_ajuste_jornada(
                conn, funcionario_id, campos['data_inicio'], campos['data_fim'], campos['entrada'],
                campos['saida'], campos['almoco_inicio'], campos['almoco_fim'], campos['motivo'],
                session['user_id'])
    except ValueError as erro:
        flash(str(erro), 'danger')
        return redirect(destino)
    registrar_acao_admin('criar_ajuste_jornada', {'ajuste_id': ajuste_id, 'funcionario_id': funcionario_id, **campos})
    msg = f'Ajuste temporário salvo para {len(dias)} dia(s) útil(eis).'
    if com_ausencia:
        msg += (' Há ausência registrada em ' + ', '.join(f'{d[8:10]}/{d[5:7]}' for d in com_ausencia)
                + '; nesses dias a ausência prevalece.')
    flash(msg, 'warning' if com_ausencia else 'success')
    return redirect(destino)


@horarios_bp.route('/horarios/excluir_ajuste_jornada/<int:id>', methods=['POST'])
@login_required
def excluir_ajuste_jornada(id):
    with closing(get_db()) as conn, conn:
        conn.execute('BEGIN IMMEDIATE')
        removido = remover_ajuste_jornada(conn, id)
    if not removido:
        flash('Ajuste de jornada não encontrado.', 'warning')
    else:
        registrar_acao_admin('excluir_ajuste_jornada', {'ajuste_id': id, 'funcionario_id': removido['funcionario_id'],
                                                         'data_inicio': removido['data_inicio'],
                                                         'data_fim': removido['data_fim'], 'motivo': removido['motivo']})
        flash(f"Ajuste de jornada de {removido['nome'] or 'funcionário'} removido.", 'success')
    return redirect(url_for('horarios.ver_horarios') + '#secao-ajustes-jornada')


@horarios_bp.route('/horarios/excluir_substituicao/<int:id>', methods=['POST'])
@login_required
def excluir_substituicao_periodo(id):
    with closing(get_db()) as conn, conn:
        # Busca info da substituição para auditoria
        substituicao = conn.execute("SELECT titular_id, substituto_id, data_inicio, data_fim, motivo FROM substituicoes_periodo WHERE id = ?", (id,)).fetchone()
        conn.execute('DELETE FROM substituicoes_periodo WHERE id = ?', (id,))
    
    # Auditoria: exclusão de substituição de período (Opção 3)
    if substituicao:
        registrar_acao_admin('excluir_substituicao_periodo', {
            'substituicao_id': id,
            'titular_id': substituicao['titular_id'],
            'substituto_id': substituicao['substituto_id'],
            'data_inicio': substituicao['data_inicio'],
            'data_fim': substituicao['data_fim'],
            'motivo': substituicao['motivo'],
        })
    
    return redirect('/horarios#secao-trocas')
