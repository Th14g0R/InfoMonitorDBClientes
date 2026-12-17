"""Configuração das integrações externas (painel NPX, API NPX e central PBX).

Contrato:
- configurar_integracoes(bp, conectar) é chamada depois de configurar_agentes.
- GET  /admin/integracoes          -> render_template('integracoes.html', estados=...)
- POST /admin/integracoes/<tipo>   -> form: acao (testar|salvar|reconectar), usuario, segredo, chave
                                      resposta JSON {ok, mensagem}
- Tipos: painel (usuario=e-mail, segredo=senha), npx (segredo=token), pbx (segredo=token, chave=key).
- Só o Master ativo, confirmado no banco a cada requisição. O CSRF é o global do app.
- Segredos cifrados com Fernet. A chave fica fora do banco: arquivo apontado por
  INTEGRACOES_KEY_PATH (fora do repositório) ou a variável INTEGRACOES_FERNET_KEY.
- Sem registro salvo (ou sem chave), vale o .env, como hoje.
- Para aplicar um cliente novo, chama bp.aplicar_integracao(tipo, cliente), se existir.
- Segredos nunca voltam ao navegador, à auditoria ou aos logs.
"""

import json
import logging
import os
import threading
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path

from flask import abort, jsonify, render_template, request, session

from seguranca import registrar_acao_admin

LOGGER = logging.getLogger(__name__)

TIPOS = ('painel', 'npx', 'pbx')
ACOES = ('testar', 'salvar', 'reconectar')
TAM_MAX = 512
INTERVALO_TESTE = 3.0  # segundos entre testes/reconexões do mesmo tipo

# Variáveis do .env usadas como fallback, por tipo e campo.
ENV_CAMPOS = {
    'painel': {'usuario': 'NPX_PAINEL_EMAIL', 'segredo': 'NPX_PAINEL_SENHA'},
    'npx': {'segredo': 'NPX_API_TOKEN'},
    'pbx': {'segredo': 'PBX_API_TOKEN', 'chave': 'PBX_API_KEY'},
}
CAMPOS_OBRIGATORIOS = {
    'painel': ('usuario', 'segredo'),
    'npx': ('segredo',),
    'pbx': ('segredo', 'chave'),
}

SQL_TABELA = """
CREATE TABLE IF NOT EXISTS integracoes_credenciais (
    tipo TEXT PRIMARY KEY,
    dados_cifrados TEXT NOT NULL,
    atualizado_em TEXT NOT NULL,
    atualizado_por TEXT,
    ultima TEXT
)
"""


class ChaveIndisponivel(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# Criptografia
# ---------------------------------------------------------------------------

def _fernet():
    from cryptography.fernet import Fernet

    caminho = os.environ.get('INTEGRACOES_KEY_PATH', '').strip()
    if caminho:
        arquivo = Path(caminho).resolve()
        raiz = Path(__file__).resolve().parent
        try:
            arquivo.relative_to(raiz)
            raise ChaveIndisponivel('A chave das integrações não pode ficar dentro da pasta do sistema.')
        except ValueError:
            pass
        if not arquivo.is_file() or arquivo.stat().st_size > 1024:
            raise ChaveIndisponivel('Arquivo de chave das integrações inacessível ou inválido.')
        chave = arquivo.read_text(encoding='utf-8').strip()
    else:
        chave = os.environ.get('INTEGRACOES_FERNET_KEY', '').strip()
    if not chave:
        raise ChaveIndisponivel('Chave das integrações não configurada (INTEGRACOES_KEY_PATH ou INTEGRACOES_FERNET_KEY).')
    try:
        return Fernet(chave.encode('ascii'))
    except Exception:
        raise ChaveIndisponivel('Chave das integrações inválida.') from None


def _cifrar(tipo, dados):
    corpo = json.dumps({'tipo': tipo, 'dados': dados}, separators=(',', ':'))
    return _fernet().encrypt(corpo.encode('utf-8')).decode('ascii')


def _decifrar(tipo, texto):
    from cryptography.fernet import InvalidToken

    try:
        obj = json.loads(_fernet().decrypt(texto.encode('ascii')).decode('utf-8'))
    except InvalidToken:
        raise ChaveIndisponivel('Credencial salva não pode ser lida com a chave atual.') from None
    # O tipo dentro do conteúdo cifrado impede trocar linhas entre tipos no banco.
    if not isinstance(obj, dict) or obj.get('tipo') != tipo or not isinstance(obj.get('dados'), dict):
        raise ChaveIndisponivel('Credencial salva com conteúdo inválido.')
    return {k: str(v) for k, v in obj['dados'].items() if isinstance(v, str)}


# ---------------------------------------------------------------------------
# Clientes
# ---------------------------------------------------------------------------

def criar_cliente(tipo, dados):
    """Cria um cliente novo (temporário) com as URLs fixas do ambiente."""
    if tipo == 'painel':
        from agentes_npx import ClientePainelNpx
        return ClientePainelNpx(email=dados.get('usuario', ''), senha=dados.get('segredo', ''))
    if tipo == 'npx':
        from agentes_npx import ClienteNpx
        return ClienteNpx(token=dados.get('segredo', ''))
    if tipo == 'pbx':
        from pbx_monitor import ClientePbx
        return ClientePbx(token=dados.get('segredo', ''), key=dados.get('chave', ''))
    raise ValueError(tipo)


def testar_cliente(tipo, cliente):
    """Faz uma chamada leve de leitura. Levanta RuntimeError com mensagem segura em caso de falha."""
    if not cliente.configurado:
        raise RuntimeError('Integração incompleta ou com URL inválida no ambiente.')
    if tipo == 'painel':
        cliente.autenticar(forcar=True)
    elif tipo == 'npx':
        resposta = cliente.get('/call_center_reports/report_pause_details?per_page=1')
        if (not isinstance(resposta, dict) or resposta.get('error')
                or not isinstance(resposta.get('report_data'), list)):
            raise RuntimeError('A API NPX não retornou o relatório esperado. Confira o token e as permissões.')
    elif tipo == 'pbx':
        cliente.listar_dispositivos()


def _mensagem_segura(erro, dados):
    if isinstance(erro, RuntimeError):
        texto = str(erro)
        for valor in sorted((v for v in dados.values() if v), key=len, reverse=True):
            texto = texto.replace(valor, '***')
        return texto[:200] or 'Falha ao validar a integração.'
    return 'Falha de comunicação ao validar a integração.'


# ---------------------------------------------------------------------------
# Rotas
# ---------------------------------------------------------------------------

def configurar_integracoes(bp, conectar):
    trava_carga = threading.Lock()
    estado_carga = {'feito': False}
    ultimo_teste = {}
    trava_teste = threading.Lock()
    operacoes = {tipo: threading.Lock() for tipo in TIPOS}

    def garantir_tabela(conn):
        conn.execute(SQL_TABELA)

    def usuario_master():
        uid = session.get('user_id')
        if not session.get('logged_in') or not uid:
            return None
        try:
            with closing(conectar()) as conn:
                linha = conn.execute(
                    'SELECT id, nome, ativo, eh_master FROM usuarios WHERE id = ?', (uid,)).fetchone()
        except Exception:
            LOGGER.warning('Falha ao confirmar usuário Master nas integrações.')
            return None
        if not linha or not linha['ativo'] or not linha['eh_master']:
            return None
        return linha

    def ler_salvo(tipo):
        """Retorna (linha, dados|None, erro|None)."""
        with closing(conectar()) as conn:
            garantir_tabela(conn)
            linha = conn.execute(
                'SELECT tipo, dados_cifrados, atualizado_em, atualizado_por, ultima '
                'FROM integracoes_credenciais WHERE tipo = ?', (tipo,)).fetchone()
        if not linha:
            return None, None, None
        try:
            return linha, _decifrar(tipo, linha['dados_cifrados']), None
        except ChaveIndisponivel as erro:
            return linha, None, str(erro)

    def dados_env(tipo):
        return {campo: os.environ.get(var, '').strip() for campo, var in ENV_CAMPOS[tipo].items()}

    def completo(tipo, dados):
        return all((dados or {}).get(c) for c in CAMPOS_OBRIGATORIOS[tipo])

    def efetivos(tipo):
        """Dados em uso: banco legível tem prioridade, senão .env. Retorna (dados, origem)."""
        try:
            _linha, salvo, _erro = ler_salvo(tipo)
        except Exception:
            salvo = None
        if salvo and completo(tipo, salvo):
            return salvo, 'banco'
        env = dados_env(tipo)
        if completo(tipo, env):
            return env, 'env'
        return {}, 'nenhuma'

    def estado(tipo):
        try:
            linha, salvo, erro = ler_salvo(tipo)
        except Exception:
            linha, salvo, erro = None, None, 'Falha ao ler o banco.'
        if salvo and completo(tipo, salvo):
            origem = 'banco'
        elif completo(tipo, dados_env(tipo)):
            origem = 'env'
        else:
            origem = 'nenhuma'
        ultima = ''
        if linha:
            ultima = linha['ultima'] or f"Salvo em {linha['atualizado_em']}"
        if erro:
            ultima = (ultima + ' | ' if ultima else '') + erro
        return {'configurado': origem != 'nenhuma', 'ultima': ultima, 'origem': origem}

    def gravar(tipo, dados, autor, ultima):
        cifrado = _cifrar(tipo, dados)
        agora = datetime.now().strftime('%d/%m/%Y %H:%M')
        with closing(conectar()) as conn:
            garantir_tabela(conn)
            conn.execute('BEGIN IMMEDIATE')
            try:
                conn.execute(
                    'INSERT INTO integracoes_credenciais (tipo, dados_cifrados, atualizado_em, atualizado_por, ultima) '
                    'VALUES (?, ?, ?, ?, ?) ON CONFLICT(tipo) DO UPDATE SET dados_cifrados = excluded.dados_cifrados, '
                    'atualizado_em = excluded.atualizado_em, atualizado_por = excluded.atualizado_por, '
                    'ultima = excluded.ultima',
                    (tipo, cifrado, agora, autor, ultima))
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def anotar(tipo, ultima):
        try:
            with closing(conectar()) as conn:
                garantir_tabela(conn)
                conn.execute('UPDATE integracoes_credenciais SET ultima = ? WHERE tipo = ?', (ultima, tipo))
                conn.commit()
        except Exception:
            LOGGER.warning('Falha ao registrar o último resultado da integração %s.', tipo)

    def aplicar(tipo, cliente):
        aplicador = getattr(bp, 'aplicar_integracao', None)
        if not callable(aplicador):
            return False
        aplicador(tipo, cliente)
        return True

    def ler_formulario(tipo):
        dados = {}
        for campo in ('usuario', 'segredo', 'chave'):
            valor = (request.form.get(campo) or '').strip()
            if len(valor) > TAM_MAX or any(ord(ch) < 32 or ord(ch) == 127 for ch in valor):
                raise ValueError(f'Campo {campo} inválido.')
            if campo in ('segredo', 'chave') and any(ch.isspace() for ch in valor) and tipo != 'painel':
                raise ValueError('Token e chave não podem conter espaços.')
            dados[campo] = valor
        permitidos = {'usuario', 'segredo', 'chave'} & set(CAMPOS_OBRIGATORIOS[tipo])
        dados = {k: v for k, v in dados.items() if k in permitidos}
        if tipo == 'painel' and dados.get('usuario') and ('@' not in dados['usuario'] or ' ' in dados['usuario']):
            raise ValueError('Informe um e-mail válido para o painel.')
        return dados

    def mesclar(tipo, novos):
        """Campos em branco mantêm o valor em uso (os segredos nunca são reexibidos)."""
        atuais, _origem = efetivos(tipo)
        return {c: (novos.get(c) or atuais.get(c, '')) for c in CAMPOS_OBRIGATORIOS[tipo]}

    def limitar(tipo):
        with trava_teste:
            agora = time.monotonic()
            if agora - ultimo_teste.get(tipo, -999.0) < INTERVALO_TESTE:
                return False
            ultimo_teste[tipo] = agora
            return True

    def carregar_salvos():
        if estado_carga['feito']:
            return
        with trava_carga:
            if estado_carga['feito']:
                return
            for tipo in TIPOS:
                try:
                    _linha, salvo, erro = ler_salvo(tipo)
                    if erro:
                        LOGGER.warning('Integração %s salva não pôde ser lida; usando o .env.', tipo)
                        continue
                    if salvo and completo(tipo, salvo):
                        aplicar(tipo, criar_cliente(tipo, salvo))
                except Exception as erro:
                    LOGGER.warning('Falha ao carregar a integração %s salva: %s', tipo, type(erro).__name__)
            estado_carga['feito'] = True

    @bp.before_app_request
    def _carregar_integracoes_salvas():
        if not estado_carga['feito']:
            carregar_salvos()

    def pagina_integracoes():
        if not usuario_master():
            abort(403)
        return render_template('integracoes.html', estados={t: estado(t) for t in TIPOS})

    def acao_integracao(tipo):
        mestre = usuario_master()
        if not mestre:
            return jsonify(ok=False, mensagem='Apenas o usuário Master pode alterar integrações.'), 403
        if tipo not in TIPOS:
            return jsonify(ok=False, mensagem='Integração desconhecida.'), 404
        acao = (request.form.get('acao') or '').strip()
        if acao not in ACOES:
            return jsonify(ok=False, mensagem='Ação inválida.'), 400
        if not operacoes[tipo].acquire(blocking=False):
            return jsonify(ok=False, mensagem='Já há uma validação em andamento.'), 409
        try:
            return executar(tipo, acao, mestre['nome'] or str(mestre['id']))
        finally:
            operacoes[tipo].release()

    def executar(tipo, acao, autor):

        if acao == 'reconectar':
            dados, origem = efetivos(tipo)
        else:
            try:
                novos = ler_formulario(tipo)
            except ValueError as erro:
                return jsonify(ok=False, mensagem=str(erro)), 400
            dados, origem = mesclar(tipo, novos), 'formulario'
        if not completo(tipo, dados):
            return jsonify(ok=False, mensagem='Preencha todos os campos da integração.'), 400
        if not limitar(tipo):
            return jsonify(ok=False, mensagem='Aguarde alguns segundos antes de tentar de novo.'), 429

        agora = datetime.now().strftime('%d/%m/%Y %H:%M')
        try:
            cliente = criar_cliente(tipo, dados)
            testar_cliente(tipo, cliente)
        except Exception as erro:
            mensagem = _mensagem_segura(erro, dados)
            registrar_acao_admin(f'integracao_{acao}', {'tipo': tipo, 'ok': False})
            if acao == 'reconectar':
                anotar(tipo, f'Falha em {agora}')
            return jsonify(ok=False, mensagem=mensagem), 400

        if acao == 'testar':
            registrar_acao_admin('integracao_testar', {'tipo': tipo, 'ok': True})
            return jsonify(ok=True, mensagem='Conexão validada. Nada foi salvo.')

        if acao == 'salvar':
            try:
                gravar(tipo, dados, autor, f'Salvo em {agora} por {autor}')
            except ChaveIndisponivel as erro:
                registrar_acao_admin('integracao_salvar', {'tipo': tipo, 'ok': False, 'motivo': 'chave'})
                return jsonify(ok=False, mensagem=str(erro)), 500
            except Exception:
                LOGGER.exception('Falha ao salvar a integração %s.', tipo)
                registrar_acao_admin('integracao_salvar', {'tipo': tipo, 'ok': False})
                return jsonify(ok=False, mensagem='Falha ao salvar a integração.'), 500

        try:
            aplicado = aplicar(tipo, cliente)
        except Exception as erro:
            LOGGER.warning('Falha ao aplicar a integração %s: %s', tipo, type(erro).__name__)
            aplicado = False
        registrar_acao_admin(f'integracao_{acao}', {
            'tipo': tipo, 'ok': True, 'aplicado': aplicado, 'origem': origem})
        if acao == 'reconectar':
            anotar(tipo, f'Reconectado em {agora} por {autor}')
            mensagem = 'Integração reconectada.' if aplicado else 'Conexão validada, mas não foi possível aplicar agora.'
        else:
            mensagem = 'Integração salva e aplicada.' if aplicado else 'Integração salva. Será aplicada após reiniciar o serviço.'
        return jsonify(ok=aplicado, mensagem=mensagem, estado=estado(tipo))

    bp.add_url_rule('/admin/integracoes', 'integracoes', pagina_integracoes, methods=['GET'])
    bp.add_url_rule('/admin/integracoes/<tipo>', 'integracoes_acao', acao_integracao, methods=['POST'])
    bp.integracoes_estado = estado
    bp.integracoes_carregar = carregar_salvos
