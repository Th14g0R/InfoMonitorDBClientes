import io
import gc
import json
import re
import shlex
import sqlite3
import threading
from contextlib import closing, ExitStack
from datetime import date, datetime, timedelta
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from flask import Flask, render_template_string
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit
from werkzeug.security import generate_password_hash


class _No:
    def __init__(self, tag, attrs, pai=None):
        self.tag, self.attrs, self.pai, self.filhos, self.textos = tag, dict(attrs), pai, [], []

    def descendentes(self):
        for filho in self.filhos:
            yield filho
            yield from filho.descendentes()

    def texto(self):
        partes = list(self.textos) + [f.texto() for f in self.filhos]
        return ' '.join(' '.join(partes).split())

    def ancestrais(self):
        no = self.pai
        while no is not None:
            yield no
            no = no.pai


class _Dom(HTMLParser):
    """Árvore mínima do HTML para testar o menu pelo comportamento, sem depender de classes ou espaços."""
    VAZIOS = {'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'source', 'track', 'wbr'}

    def __init__(self, html):
        super().__init__()
        self.raiz = self.atual = _No('#doc', {})
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        no = _No(tag, attrs, self.atual)
        self.atual.filhos.append(no)
        if tag not in self.VAZIOS:
            self.atual = no

    def handle_startendtag(self, tag, attrs):
        self.atual.filhos.append(_No(tag, attrs, self.atual))

    def handle_endtag(self, tag):
        no = self.atual
        while no is not self.raiz and no.tag != tag:
            no = no.pai
        if no is not self.raiz:
            self.atual = no.pai

    def handle_data(self, data):
        if data.strip():
            self.atual.textos.append(data)


def _menus(html):
    """Menus comuns: <nav> que contém a lista de Bancos."""
    raiz = _Dom(html).raiz
    return [no for no in raiz.descendentes() if no.tag == 'nav' and any(
        d.tag == 'select' and d.attrs.get('aria-label') == 'Bancos' for d in no.descendentes())]


def _menu_unico(teste, html):
    menus = _menus(html)
    teste.assertEqual(len(menus), 1, 'a página deve ter exatamente um menu comum')
    return menus[0]


def _submenu(menu, rotulo):
    """Retorna o <details> cujo <summary> tem o rótulo, ou None."""
    for no in menu.descendentes():
        if no.tag == 'summary' and no.texto() == rotulo:
            return no.pai
    return None


def _links(no):
    return [d for d in no.descendentes() if d.tag == 'a']


def _conta(menu):
    for no in menu.descendentes():
        if no.tag == 'a' and urlsplit(no.attrs.get('href', '')).path == '/admin/login':
            return no
        if no.tag == 'form' and no.attrs.get('action') == '/admin/logout':
            return next(a for a in no.ancestrais() if a.tag == 'details')
    return None


def _atualizar(menu):
    return next((no for no in menu.descendentes()
                 if no.attrs.get('aria-label') == 'Atualizar dados do servidor'), None)


class SegurancaTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.original_dir = Path.cwd()
        cls.temp = tempfile.TemporaryDirectory(dir=cls.original_dir, prefix='.test-security-')
        cls.env = patch.dict(os.environ, {
            'SECRET_KEY': 'test-only-' + 'a' * 64,
            'SERVIDORES_CONFIG': '{}', 'ADMIN_MASTER_EMAIL': '',
            'ADMIN_MASTER_PASSWORD': '', 'SESSION_COOKIE_SECURE': '0',
            'PUBLIC_HORARIOS': '0',
        })
        cls.env.start()
        os.chdir(cls.temp.name)
        # Import blueprints directly: do not load the production .env or start jobs.
        with patch('apscheduler.schedulers.background.BackgroundScheduler.start'):
            import bancos
            import horarios
        import seguranca
        cls.bancos, cls.horarios, cls.security = bancos, horarios, seguranca
        cls.app = Flask(__name__)
        seguranca.aplicar_config_flask(cls.app)
        cls.app.config['TESTING'] = True
        cls.app.register_blueprint(bancos.bancos_bp)
        cls.app.register_blueprint(horarios.horarios_bp)
        cls.password = 'test-only-password'
        with closing(bancos.get_db_connection()) as conn, conn:
            cls.user_id = conn.execute(
                'INSERT INTO usuarios (nome, email, senha_hash, eh_master, ativo) VALUES (?, ?, ?, 1, 1)',
                ('Teste', 'test@example.invalid', generate_password_hash(cls.password)),
            ).lastrowid

    @classmethod
    def tearDownClass(cls):
        os.chdir(cls.original_dir)
        cls.env.stop()
        gc.collect()
        cls.temp.cleanup()

    def setUp(self):
        with self.security._rate_limit_lock:
            self.security._rate_limit_store.clear()
        self.client = self.app.test_client()
        response = self.client.get('/admin/login')
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'name="csrf_token"', response.data)
        with self.client.session_transaction() as session:
            self.token = session['_csrf_token']
            session.update(logged_in=True, user_id=self.user_id, eh_master=True)

    def test_certificados_publico_e_acoes_protegidas(self):
        visitante = self.app.test_client()
        response = visitante.get('/certificados')
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('Verificar todos', response.text)
        self.assertIn('Verificar todos', self.client.get('/certificados').text)
        self.assertEqual(self.client.post('/admin/certificados/verificar').status_code, 400)
        self.assertEqual(self.client.post('/admin/certificados/verificar-um').status_code, 400)
        with patch('certificados.MonitorCertificados.verificar', return_value='Concluído') as verificar:
            response = self.client.post('/admin/certificados/verificar', data={'csrf_token': self.token})
            self.assertEqual(response.status_code, 302)
            verificar.assert_called_once_with(manual=True)
        with patch('certificados.MonitorCertificados.verificar_um', return_value='Verificação de info-api.infobrasilsistemas.com.br concluída: Válido.') as verificar_um:
            response_um = self.client.post('/admin/certificados/verificar-um', data={'csrf_token': self.token, 'dominio': 'info-api.infobrasilsistemas.com.br'})
            self.assertEqual(response_um.status_code, 302)
            verificar_um.assert_called_once_with('info-api.infobrasilsistemas.com.br')

    def test_cnpj_publico_e_api_validacao(self):
        visitante = self.app.test_client()
        resp = visitante.get('/cnpj')
        self.assertEqual(resp.status_code, 200)
        self.assertIn('Consulta CNPJ Pro', resp.text)
        self.assertIn('Receita Federal', resp.text)

        resp2 = visitante.get('/consulta-cnpj')
        self.assertEqual(resp2.status_code, 200)
        self.assertIn('Consulta CNPJ Pro', resp2.text)

        resp3 = visitante.get('/api/cnpj/123')
        self.assertEqual(resp3.status_code, 400)
        self.assertIn('erro', resp3.get_json())

    def test_certificados_permissao_concedida_e_revogada(self):
        with closing(self.bancos.get_db_connection()) as conn, conn:
            uid = conn.execute('INSERT INTO usuarios(nome,email,senha_hash,ativo) VALUES (?,?,?,1)',
                               ('Certificados', 'certificados@example.invalid', generate_password_hash(self.password))).lastrowid
        try:
            usuario = self.app.test_client()
            usuario.get('/admin/login')
            with usuario.session_transaction() as sessao:
                token = sessao['_csrf_token']
                sessao.update(logged_in=True, user_id=uid)
            for permitido in (True, False):
                resposta = self.client.post('/admin/usuarios/permissoes', json={'user_id': uid, 'perm_certificados': permitido}, headers={'X-CSRF-Token': self.token})
                self.assertEqual(resposta.status_code, 200)
                with patch('certificados.MonitorCertificados.verificar', return_value='Concluído') as verificar, \
                     patch('certificados.MonitorCertificados.verificar_um', return_value='Concluído') as verificar_um:
                    resposta = usuario.post('/admin/certificados/verificar', data={'csrf_token': token})
                    self.assertEqual(resposta.status_code, 302 if permitido else 403)
                    self.assertEqual(verificar.call_count, int(permitido))

                    resposta_um = usuario.post('/admin/certificados/verificar-um', data={'csrf_token': token, 'dominio': 'info-api.infobrasilsistemas.com.br'})
                    self.assertEqual(resposta_um.status_code, 302 if permitido else 403)
                    self.assertEqual(verificar_um.call_count, int(permitido))
        finally:
            with closing(self.bancos.get_db_connection()) as conn, conn:
                conn.execute('DELETE FROM usuarios WHERE id=?', (uid,))

    def test_agentes_permissao_concedida_e_revogada(self):
        with closing(self.bancos.get_db_connection()) as conn, conn:
            uid = conn.execute('INSERT INTO usuarios(nome,email,senha_hash,ativo) VALUES (?,?,?,1)',
                               ('AgentePerm', 'agente-perm@example.invalid', generate_password_hash(self.password))).lastrowid
        try:
            usuario = self.app.test_client()
            usuario.get('/admin/login')
            with usuario.session_transaction() as sessao:
                token = sessao['_csrf_token']
                sessao.update(logged_in=True, user_id=uid)
            layout_valido = {'cols': 1, 'c1': ['InfoBrasil_Suporte'], 'c2': [], 'ord': {'col': 'status', 'dir': 1}, 'limite': 10}
            for permitido in (True, False):
                resposta = self.client.post('/admin/usuarios/permissoes', json={'user_id': uid, 'perm_agentes': permitido}, headers={'X-CSRF-Token': self.token})
                self.assertEqual(resposta.status_code, 200)
                resposta_layout = usuario.post('/admin/agentes/layout', json=layout_valido, headers={'X-CSRF-Token': token})
                self.assertEqual(resposta_layout.status_code, 200 if permitido else 403)
        finally:
            with closing(self.bancos.get_db_connection()) as conn, conn:
                conn.execute('DELETE FROM usuarios WHERE id=?', (uid,))

    def test_certificados_remover_seguranca_completa(self):
        # 1. Sem GET (405 Method Not Allowed)
        self.assertEqual(self.client.get('/certificados/remover').status_code, 405)

        # 2. Sem CSRF (400)
        resp_sem_csrf = self.client.post('/certificados/remover', data={'subdominio': 'info-api.infobrasilsistemas.com.br'})
        self.assertEqual(resp_sem_csrf.status_code, 400)

        # 3. Sem login (visitante anônimo com CSRF token de visitante)
        visitante = self.app.test_client()
        visitante.get('/admin/login')
        with visitante.session_transaction() as sess:
            v_token = sess['_csrf_token']
        resp_sem_login = visitante.post('/certificados/remover', data={
            'subdominio': 'info-api.infobrasilsistemas.com.br',
            'csrf_token': v_token
        })
        self.assertEqual(resp_sem_login.status_code, 302)
        self.assertIn('/admin/login', resp_sem_login.headers.get('Location', ''))

        # 4. Sem permissão (usuário logado sem perm_certificados)
        with closing(self.bancos.get_db_connection()) as conn, conn:
            uid = conn.execute('INSERT INTO usuarios(nome,email,senha_hash,ativo,perm_certificados) VALUES (?,?,?,1,0)',
                               ('Usuario Sem Perm', 'semperm_cert@example.invalid', generate_password_hash(self.password))).lastrowid
        try:
            usuario = self.app.test_client()
            usuario.get('/admin/login')
            with usuario.session_transaction() as sess:
                u_token = sess['_csrf_token']
                sess.update(logged_in=True, user_id=uid, eh_master=False)
            resp_403 = usuario.post('/certificados/remover', data={
                'subdominio': 'info-api.infobrasilsistemas.com.br',
                'csrf_token': u_token
            })
            self.assertEqual(resp_403.status_code, 403)
        finally:
            with closing(self.bancos.get_db_connection()) as conn, conn:
                conn.execute('DELETE FROM usuarios WHERE id=?', (uid,))

        # 5. Subdomínio inexistente (com usuário Master logado e CSRF válido)
        resp_inexistente = self.client.post('/certificados/remover', data={
            'subdominio': 'fantasma-inexistente.infobrasilsistemas.com.br',
            'csrf_token': self.token
        }, follow_redirects=False)
        self.assertEqual(resp_inexistente.status_code, 302)
        self.assertEqual(resp_inexistente.headers.get('Location'), '/certificados')

        # 6. Remoção com sucesso
        with closing(self.bancos.get_db_connection()) as conn, conn:
            conn.execute("INSERT OR IGNORE INTO certificados(dominio) VALUES ('remover-teste.infobrasilsistemas.com.br')")
            self.assertIsNotNone(conn.execute("SELECT 1 FROM certificados WHERE dominio = 'remover-teste.infobrasilsistemas.com.br'").fetchone())

        with patch('certificados.registrar_acao_admin') as mock_audit:
            resp_ok = self.client.post('/certificados/remover', data={
                'subdominio': 'remover-teste.infobrasilsistemas.com.br',
                'csrf_token': self.token
            }, follow_redirects=True)
            self.assertEqual(resp_ok.status_code, 200)
            self.assertIn('removido com sucesso', resp_ok.text)
            mock_audit.assert_called_once()
            self.assertEqual(mock_audit.call_args[0][0], 'remover_subdominio_certificado')

        with closing(self.bancos.get_db_connection()) as conn:
            self.assertIsNone(conn.execute("SELECT 1 FROM certificados WHERE dominio = 'remover-teste.infobrasilsistemas.com.br'").fetchone())

    def test_orfaos_timeout_e_registro_detalhado_sem_vazar_credenciais(self):
        arquivo_conf = MagicMock()
        arquivo_conf.__enter__.return_value.read.return_value = b'db = /opt/infobrasil/db.fdb\n'
        sftp = MagicMock()
        sftp.open.return_value = arquivo_conf
        sftp.stat.return_value = MagicMock(st_size=100, st_mtime=1)
        ssh = MagicMock()
        ssh.open_sftp.return_value = sftp

        # Simula timeout de find no paramiko
        ssh.exec_command.side_effect = TimeoutError('tempo esgotado no socket remoto com senha-ultra-secreta')
        info = {'ip': '10.0.0.1', 'porta_fb': 3050, 'usuario': 'root', 'senha': 'senha-ultra-secreta'}

        self.bancos.limpar_cache_global()
        with patch.object(self.bancos, 'conectar_ssh', return_value=ssh), \
                self.assertLogs(self.bancos.LOGGER, level='WARNING') as logs:
            dados, _, orfaos = self.bancos.obter_dados_servidor_linux(
                'DB01', info, modo_busca_unificada=True, varrer_orfaos=True
            )

        # Usuário recebe mensagem sanitizada
        self.assertEqual(dados[0]['erro'], 'Falha na conexão ou coleta SSH.')
        self.assertEqual(orfaos, [])

        # Log do servidor contém o tipo do erro e detalhe, mas NUNCA a senha
        log_texto = '\n'.join(logs.output)
        self.assertIn('DB01', log_texto)
        self.assertIn('TimeoutError', log_texto)
        self.assertNotIn('senha-ultra-secreta', log_texto)
        self.assertIn('***', log_texto)

    def test_orfaos_find_usa_diretorio_base_e_timeout_configurado(self):
        arquivo_conf = MagicMock()
        arquivo_conf.__enter__.return_value.read.return_value = b'db = /opt/infobrasil/3.0/db.fdb\n'
        sftp = MagicMock()
        sftp.open.return_value = arquivo_conf
        sftp.stat.return_value = MagicMock(st_size=100, st_mtime=1)
        stdout = MagicMock()
        stdout.read.return_value = b''
        stdout.channel.recv_exit_status.return_value = 0
        stderr = MagicMock()
        stderr.read.return_value = b''
        ssh = MagicMock()
        ssh.open_sftp.return_value = sftp
        ssh.exec_command.return_value = (MagicMock(), stdout, stderr)
        info = {'ip': 'localhost', 'porta_fb': 3050}

        self.bancos.limpar_cache_global()
        with patch.object(self.bancos, 'conectar_ssh', return_value=ssh), \
                patch.dict('os.environ', {'TIMEOUT_FIND_ORFAOS': '45'}):
            self.bancos.obter_dados_servidor_linux(
                'DB05', info, modo_busca_unificada=True, varrer_orfaos=True
            )

        # DB05 deve usar /opt/infobrasil/3.0 e timeout 45
        ssh.exec_command.assert_called_once()
        cmd_chamado = ssh.exec_command.call_args[0][0]
        timeout_chamado = ssh.exec_command.call_args[1].get('timeout')
        self.assertIn('/opt/infobrasil/3.0', cmd_chamado)
        self.assertEqual(timeout_chamado, 45)

    def test_orfaos_find_poda_caminho_exato_lost_found_e_salva_historico(self):
        arquivo_conf = MagicMock()
        arquivo_conf.__enter__.return_value.read.return_value = b'db = /opt/infobrasil/db.fdb\n'
        sftp = MagicMock()
        sftp.open.return_value = arquivo_conf
        sftp.stat.return_value = MagicMock(st_size=1000, st_mtime=1)
        stdout = MagicMock()
        stdout.read.return_value = b'/opt/infobrasil/orfao.fdb\n'
        stdout.channel.recv_exit_status.return_value = 0
        stderr = MagicMock()
        stderr.read.return_value = b''
        ssh = MagicMock()
        ssh.open_sftp.return_value = sftp
        ssh.exec_command.return_value = (MagicMock(), stdout, stderr)
        info = {'ip': 'localhost', 'porta_fb': 3050}

        # 1. Valida que DB01 poda exatamente /opt/infobrasil/lost+found
        self.bancos.limpar_cache_global()
        with patch.object(self.bancos, 'conectar_ssh', return_value=ssh):
            dados, total_bytes, orfaos = self.bancos.obter_dados_servidor_linux(
                'DB01', info, modo_busca_unificada=True, varrer_orfaos=True
            )
        ssh.exec_command.assert_called_once()
        cmd_db01 = ssh.exec_command.call_args[0][0]
        self.assertIn(f"-path {shlex.quote('/opt/infobrasil/lost+found')} -prune -o", cmd_db01)
        self.assertTrue(cmd_db01.endswith('-print'))
        self.assertNotIn('erro', dados[0])
        self.assertEqual(len(orfaos), 1)

        # 2. Valida que DB05 poda o caminho exato sob seu diretório base
        ssh.exec_command.reset_mock()
        self.bancos.limpar_cache_global()
        with patch.object(self.bancos, 'conectar_ssh', return_value=ssh):
            self.bancos.obter_dados_servidor_linux(
                'DB05', info, modo_busca_unificada=True, varrer_orfaos=True
            )
        ssh.exec_command.assert_called_once()
        cmd_db05 = ssh.exec_command.call_args[0][0]
        self.assertIn(f"-path {shlex.quote('/opt/infobrasil/3.0/lost+found')} -prune -o", cmd_db05)

        # 3. Valida que salvar_historico_diario persiste o servidor com sucesso quando a varredura é podada
        caminho_db = str(Path(self.temp.name) / 'historico-poda.db')
        with patch.dict(self.bancos.SERVIDORES, {'DB01': info}, clear=True), \
                patch.object(self.bancos, 'DB_HISTORICO', caminho_db), \
                patch.object(self.bancos, 'conectar_ssh', return_value=ssh):
            self.bancos.init_db_historico()
            self.bancos.salvar_historico_diario()
        with closing(sqlite3.connect(caminho_db)) as conn:
            registros = conn.execute(
                'SELECT servidor, total_bytes, qtd_bancos FROM historico_servidores WHERE servidor = ?',
                ('DB01',)
            ).fetchall()
        self.assertEqual(len(registros), 1)
        self.assertEqual(registros[0][0], 'DB01')
        self.assertEqual(registros[0][1], 2000)  # 1000 do banco + 1000 do orfao
        self.assertEqual(registros[0][2], 1)

        # 4. Regressão: erro real fora de lost+found (exit_status != 0) continua sendo rejeitado e não salva snapshot parcial
        stdout_falha = MagicMock()
        stdout_falha.read.return_value = b''
        stdout_falha.channel.recv_exit_status.return_value = 1
        stderr_falha = MagicMock()
        stderr_falha.read.return_value = b"find: '/opt/infobrasil/outro_diretorio': Permission denied"
        ssh_falha = MagicMock()
        ssh_falha.open_sftp.return_value = sftp
        ssh_falha.exec_command.return_value = (MagicMock(), stdout_falha, stderr_falha)

        caminho_db_falha = str(Path(self.temp.name) / 'historico-falha-preservada.db')
        self.bancos.limpar_cache_global()
        with patch.dict(self.bancos.SERVIDORES, {'DB01': info}, clear=True), \
                patch.object(self.bancos, 'DB_HISTORICO', caminho_db_falha), \
                patch.object(self.bancos, 'conectar_ssh', return_value=ssh_falha):
            self.bancos.init_db_historico()
            self.bancos.salvar_historico_diario()
        with closing(sqlite3.connect(caminho_db_falha)) as conn:
            qtd_falha = conn.execute('SELECT COUNT(*) FROM historico_servidores').fetchone()[0]
        self.assertEqual(qtd_falha, 0)

    def test_csrf_missing_invalid_and_foreign_session(self):
        for token in (None, 'invalid', 'á', 'b' * 64):
            with self.subTest(token=token):
                data = {} if token is None else {'csrf_token': token}
                self.assertEqual(self.client.post('/admin/logout', data=data).status_code, 400)
        other = self.app.test_client()
        self.assertEqual(other.post('/admin/logout', data={'csrf_token': self.token}).status_code, 400)

    def test_eventos_com_participantes_cadastrado_e_externo(self):
        with closing(self.horarios.get_db()) as conn, conn:
            funcionario_id = conn.execute("INSERT INTO funcionarios (nome, foto_url, ativo) VALUES ('Participante interno', '/static/fotos/interno.jpg', 1)").lastrowid
            segundo_id = conn.execute("INSERT INTO funcionarios (nome, ativo) VALUES ('Segundo interno', 1)").lastrowid
        response = self.client.post('/horarios/salvar_evento', data={
            'csrf_token': self.token, 'data_evento': '2030-05-10',
            'nome': 'Treinamento', 'observacao': 'Sala principal', 'local': 'Auditório',
            'hora_inicio': '09:00', 'hora_fim': '11:30'
        })
        self.assertEqual(response.status_code, 302)
        with closing(self.horarios.get_db()) as conn:
            evento_id = conn.execute("SELECT id FROM eventos WHERE nome='Treinamento'").fetchone()[0]
        edicao = self.client.get(f'/horarios/editar_evento/{evento_id}')
        self.assertEqual(edicao.status_code, 200)
        self.assertIn('Editar evento', edicao.text)
        response = self.client.post(f'/horarios/editar_evento/{evento_id}', data={
            'csrf_token': self.token, 'data_evento': '2030-05-11', 'nome': 'Treinamento atualizado',
            'observacao': 'Sala principal', 'local': 'Auditório 2',
            'hora_inicio': '10:00', 'hora_fim': '12:00'
        })
        self.assertEqual(response.status_code, 302)
        for participante in ({'funcionario_ids': [funcionario_id, segundo_id]},
                             {'nome_externo': 'Convidado externo', 'genero': 'feminino'}):
            response = self.client.post('/horarios/adicionar_participante_evento', data={
                'csrf_token': self.token, 'evento_id': evento_id, **participante
            })
            self.assertEqual(response.status_code, 302)
        pagina = self.client.get('/horarios?evento_data=2030-05-11')
        self.assertIn('Treinamento atualizado', pagina.text)
        self.assertIn('Participante interno', pagina.text)
        self.assertIn('Segundo interno', pagina.text)
        self.assertIn('Convidado externo', pagina.text)
        self.assertIn('3 participantes', pagina.text)
        self.assertIn('Auditório 2', pagina.text)
        self.assertIn('10:00–12:00', pagina.text)
        self.assertIn('/static/fotos/interno.jpg', pagina.text)
        self.assertIn('/static/avatar-feminino.svg', pagina.text)
        self.assertIn('Convidado', pagina.text)
        self.assertEqual(self.client.post('/horarios/adicionar_participante_evento', data={
            'csrf_token': self.token, 'evento_id': evento_id, 'nome_externo': 'Convidado externo'
        }).status_code, 409)
        self.assertEqual(self.client.post(f'/horarios/excluir_evento/{evento_id}', data={'csrf_token': self.token}).status_code, 302)
        with closing(self.horarios.get_db()) as conn, conn:
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM evento_participantes WHERE evento_id=?', (evento_id,)).fetchone()[0], 0)
            conn.execute('DELETE FROM funcionarios WHERE id IN (?,?)', (funcionario_id, segundo_id))

    def test_feriados_impactam_cobertura_diaria(self):
        with closing(self.horarios.get_db()) as conn, conn:
            func_id = conn.execute("INSERT INTO funcionarios (nome, ativo) VALUES ('Plantonista Feriado', 1)").lastrowid
        # 1. Feriado sem expediente
        resp = self.client.post('/horarios/salvar_evento', data={
            'csrf_token': self.token, 'data_evento': '2032-04-14',
            'nome': 'Feriado Tiradentes Teste', 'tipo': 'feriado_sem_expediente'
        })
        self.assertEqual(resp.status_code, 302)
        cobertura_folga = self.horarios.calcular_cobertura_diaria('2032-04-14')
        self.assertTrue(all(c['sem_expediente'] for c in cobertura_folga))
        self.assertTrue(all(c['alerta'] == 'folga' for c in cobertura_folga))
        self.assertTrue(all(c['quantidade'] == 0 for c in cobertura_folga))
        pagina_folga = self.client.get('/horarios?data_cobertura=2032-04-14')
        self.assertIn('Feriado (Sem Expediente)', pagina_folga.text)
        self.assertIn('FOLGA', pagina_folga.text)

        # 2. Feriado escala reduzida
        resp = self.client.post('/horarios/salvar_evento', data={
            'csrf_token': self.token, 'data_evento': '2032-04-15',
            'nome': 'Plantão Reduzido Teste', 'tipo': 'feriado_escala_reduzida',
            'hora_inicio': '08:00', 'hora_fim': '12:00'
        })
        self.assertEqual(resp.status_code, 302)
        with closing(self.horarios.get_db()) as conn:
            ev_id = conn.execute("SELECT id FROM eventos WHERE nome='Plantão Reduzido Teste'").fetchone()[0]
        self.client.post('/horarios/adicionar_participante_evento', data={
            'csrf_token': self.token, 'evento_id': ev_id, 'funcionario_ids': [func_id]
        })
        cobertura_plantao = self.horarios.calcular_cobertura_diaria('2032-04-15')
        slot_8h = next(c for c in cobertura_plantao if c['faixa'].startswith('08:00'))
        self.assertEqual(slot_8h['quantidade'], 1)
        self.assertEqual(slot_8h['atendentes'][0]['nome'], 'Plantonista Feriado')
        pagina_plantao = self.client.get('/horarios?data_cobertura=2032-04-15')
        self.assertIn('Feriado em Escala Reduzida', pagina_plantao.text)

        with closing(self.horarios.get_db()) as conn, conn:
            conn.execute("DELETE FROM eventos WHERE nome IN ('Feriado Tiradentes Teste', 'Plantão Reduzido Teste')")
            conn.execute("DELETE FROM funcionarios WHERE id = ?", (func_id,))

    def test_eventos_filtram_e_paginam_tres_por_vez(self):
        prefixo = date.today().strftime('%Y-%m-')
        with closing(self.horarios.get_db()) as conn, conn:
            conn.executemany('INSERT INTO eventos (data_evento, nome) VALUES (?, ?)', [
                (prefixo + '01', 'Evento pagina 1A'), (prefixo + '02', 'Evento pagina 1B'),
                (prefixo + '03', 'Evento pagina 1C'), (prefixo + '04', 'Evento pagina 2'),
                ('2040-01-01', 'Evento fora do mes'),
            ])
        primeira = self.client.get('/horarios')
        self.assertEqual(primeira.text.count('class="evento-card '), 3)
        self.assertRegex(primeira.text, r'pagina-equipe-(verde|amarela|nenhuma)')
        self.assertNotIn('Evento fora do mes', primeira.text)
        segunda = self.client.get('/horarios?pagina_eventos=2')
        self.assertIn('Evento pagina 2', segunda.text)
        dia = self.client.get('/horarios?evento_data=' + prefixo + '02')
        self.assertIn('Evento pagina 1B', dia.text)
        self.assertNotIn('Evento pagina 1A', dia.text)
        self.assertIn('Evento fora do mes', self.client.get('/horarios?evento_data=2040-01-01').text)
        periodo = self.client.get('/horarios?evento_inicio=' + prefixo + '02&evento_fim=' + prefixo + '03')
        self.assertEqual(periodo.text.count('class="evento-card '), 2)
        self.assertEqual(self.client.get('/horarios?evento_inicio=2040-01-03&evento_fim=2040-01-02').status_code, 400)
        with closing(self.horarios.get_db()) as conn, conn:
            conn.execute("DELETE FROM eventos WHERE nome LIKE 'Evento pagina %' OR nome='Evento fora do mes'")
    def test_filtro_ausencias_e_aniversario(self):
        with closing(self.horarios.get_db()) as conn, conn:
            pessoa = conn.execute("INSERT INTO funcionarios (nome, data_nascimento) VALUES ('Filtro teste', '1987-12-17')").lastrowid
            conn.execute("INSERT INTO ausencias (funcionario_id, motivo, data_inicio, data_fim) VALUES (?, 'Motivo exato teste', '2001-01-01', '2001-01-31')", (pessoa,))
        resposta = self.client.get('/horarios')
        self.assertEqual(resposta.status_code, 200)
        self.assertIn('Aniversário ↕', resposta.text)
        self.assertIn('>17/12</td>', resposta.text)
        self.assertNotIn('>01/01/2001</td>', resposta.text)
        resposta = self.client.get('/horarios', query_string={'ausencia_motivo': 'Motivo exato teste'})
        self.assertIn('>01/01/2001</td>', resposta.text)
        resposta = self.client.get('/horarios?ausencia_inicio=2001-01-15&ausencia_fim=2001-01-20')
        self.assertIn('>01/01/2001</td>', resposta.text)
        self.assertEqual(self.client.get('/horarios?ausencia_inicio=invalid').status_code, 400)
        with closing(self.horarios.get_db()) as conn, conn:
            conn.execute('DELETE FROM ausencias WHERE funcionario_id = ?', (pessoa,))
            conn.execute('DELETE FROM funcionarios WHERE id = ?', (pessoa,))

    def test_nascimento_cadastro_edicao_e_cobertura(self):
        with closing(self.horarios.get_db()) as conn:
            cargo = conn.execute('SELECT id FROM cargos LIMIT 1').fetchone()[0]
            jornada = conn.execute("SELECT id FROM jornadas WHERE tipo = 'Semana' LIMIT 1").fetchone()[0]
        dados = dict(csrf_token=self.token, nome='Aniversariante teste', prioridade='P2',
                     cargo_id=cargo, jornada_id=jornada, equipe_sabado='Verde', tipo_sabado='nenhum',
                     data_nascimento='2000-09-17')
        for invalida in ('2000-02-30', '9999-01-01', '17/09/2000'):
            self.assertEqual(self.client.post('/horarios/salvar_funcionario',
                data={**dados, 'data_nascimento': invalida}).status_code, 400)
        self.assertEqual(self.client.post('/horarios/salvar_funcionario', data=dados).status_code, 302)
        with closing(self.horarios.get_db()) as conn:
            pessoa = conn.execute('SELECT id, data_nascimento FROM funcionarios WHERE nome = ?',
                                  (dados['nome'],)).fetchone()
        self.assertEqual(pessoa['data_nascimento'], '2000-09-17')
        for dia, esperado in (('2026-09-17', True), ('2026-09-18', False)):
            presentes = [at for slot in self.horarios.calcular_cobertura_diaria(dia)
                         for at in slot['atendentes'] if at['nome'] == dados['nome']]
            self.assertTrue(presentes)
            self.assertTrue(all(at['aniversariante'] == esperado for at in presentes))
        pagina = self.client.get('/horarios?data_cobertura=2026-09-17').get_data(as_text=True)
        self.assertIn('foto-cobertura aniversariante', pagina)
        self.assertIn('id="foto-ampliada"', pagina)
        self.assertIn('2000-09-17', self.client.get(
            f"/horarios/editar_funcionario/{pessoa['id']}").get_data(as_text=True))
        self.assertEqual(self.client.post('/horarios/salvar_funcionario',
            data={**dados, 'id': pessoa['id'], 'data_nascimento': ''}).status_code, 302)
        with closing(self.horarios.get_db()) as conn:
            self.assertIsNone(conn.execute('SELECT data_nascimento FROM funcionarios WHERE id = ?',
                                          (pessoa['id'],)).fetchone()[0])

    def test_csrf_form_and_json(self):
        response = self.client.post('/horarios/novo_cargo', data={
            'csrf_token': self.token, 'nome_cargo': 'Teste CSRF',
        })
        self.assertEqual(response.status_code, 302)
        with closing(self.bancos.get_db_connection()) as conn, conn:
            pessoa = conn.execute("INSERT INTO funcionarios (nome, ativo) VALUES ('Teste CSRF', 1)").lastrowid
            escala = conn.execute("INSERT INTO escala_sabado (data_sabado, cor_equipe, funcionario_id, horario) VALUES ('2026-09-19', 'Verde', ?, '09:00 - 13:00')", (pessoa,)).lastrowid
        response = self.client.post('/horarios/atualizar_horario_escala',
                                    json={'id': escala, 'horario': '08:00 - 12:00'},
                                    headers={'X-CSRF-Token': self.token})
        self.assertEqual(response.status_code, 200)

    def test_mutations_reject_get(self):
        paths = ['/admin/logout', '/admin/usuarios/toggle/1', '/admin/usuarios/reset-senha/1',
                 '/horarios/logout', '/horarios/excluir_dia_inteiro/2030-01-01']
        paths += ['/horarios/excluir_' + name + '/1' for name in
                  ('ausencia', 'cargo', 'jornada', 'funcionario', 'escala_sabado')]
        for path in paths:
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 405)

    def test_authorization_still_required_with_csrf(self):
        with self.client.session_transaction() as session:
            session.pop('logged_in')
        response = self.client.post('/horarios/excluir_cargo/1', data={'csrf_token': self.token})
        self.assertIn(response.status_code, (302, 403))

    def test_templates_compile_and_include_csrf(self):
        with self.app.test_request_context():
            for module in (self.bancos, self.horarios):
                for name, value in vars(module).items():
                    if name.startswith('HTML_') and isinstance(value, str):
                        with self.subTest(template=name):
                            self.app.jinja_env.from_string(value)
                            if '</head>' in value:
                                self.assertIn('name="csrf-token"', value)
            html = render_template_string(self.bancos.HTML_LOGIN)
            self.assertNotIn('{{ csrf_token()', html)

    def test_confirmacao_de_acao_admin_mascara_senha(self):
        html = self.bancos.HTML_ADMIN
        self.assertIn('type="password" id="senhaConfirmacaoAcao"', html)
        self.assertIn('autocomplete="current-password"', html)
        self.assertNotIn("prompt('Confirme sua senha", html)

    def test_menus_usam_rotulos_e_aviso_de_permissao(self):
        visitante = self.app.test_client()
        with self._dados_simulados():
            for caminho in ('/todos', '/horarios'):
                with self.subTest(caminho=caminho):
                    html = visitante.get(caminho).get_data(as_text=True)
                    menu = _menu_unico(self, html)
                    for antigo in ('Servidores Firebird', 'Área de Gestão', 'Visualização', '🔑 Login',
                                   'ReformaTributária', 'Sair da Edição'):
                        self.assertNotIn(antigo, menu.texto())
        usuario_id = self._criar_usuario_sem_permissao()
        try:
            cliente = self._cliente_logado(usuario_id)
            with self._dados_simulados():
                gerenciar = _submenu(_menu_unico(self, cliente.get('/todos').text), 'Gerenciar')
            self.assertIsNotNone(gerenciar)
            botoes = [no for no in gerenciar.descendentes() if no.tag == 'button']
            self.assertEqual(len(botoes), 6)
            for botao in botoes:
                self.assertIn('disabled', botao.attrs)
                self.assertNotIn('onclick', botao.attrs)
                self.assertIn('(sem permissão)', botao.attrs['aria-label'])
            self.assertFalse(any(urlsplit(a.attrs.get('href', '')).path.startswith('/admin')
                                 for a in _links(gerenciar)))
        finally:
            self._remover_usuario(usuario_id)

    # --- Menu de navegação comum (templates/menu_navegacao.html) ---------------------------

    def _dados_simulados(self):
        banco = dict(alias='cliente-teste', servidor='DB01', porta='3050', arquivo_existe=True,
                     tamanho_bytes=1024, tamanho_str='1 KB', cname_string='dbteste.example.invalid:3050/cliente',
                     status_inatividade={'status': 'normal'}, timestamp=1, data_criacao='01/09/2026', lojas=[])
        status = dict(erro=None, clientes=[], total_ok=0, total_erro=0, total_atrasado=0, ultima_atualizacao=None)
        stack = ExitStack()
        stack.enter_context(patch.dict(self.bancos.SERVIDORES, {'DB01': dict(rotulo='DB01')}))
        stack.enter_context(patch.object(self.bancos, 'obter_metricas_servidores', return_value=[]))
        stack.enter_context(patch.object(self.bancos, 'obter_dados_servidor_linux', return_value=([banco], 1024, [])))
        stack.enter_context(patch.object(self.bancos, 'buscar_em_todos_servidores', return_value=([banco], 1024, [])))
        stack.enter_context(patch.object(self.bancos, 'obter_status_backups_ftp', return_value=status))
        return stack

    def _criar_usuario_sem_permissao(self, nome='Sem permissão menu'):
        """Usuário ativo, não master e sem permissões; o nome exibido vem do banco."""
        with closing(self.bancos.get_db_connection()) as conn, conn:
            return conn.execute(
                'INSERT INTO usuarios (nome, email, senha_hash, eh_master, ativo) VALUES (?, ?, ?, 0, 1)',
                (nome, f'menu-{os.urandom(4).hex()}@example.invalid', generate_password_hash(self.password)),
            ).lastrowid

    def _remover_usuario(self, usuario_id):
        with closing(self.bancos.get_db_connection()) as conn, conn:
            conn.execute('DELETE FROM usuarios WHERE id = ?', (usuario_id,))

    def _cliente_logado(self, usuario_id, nome='Sem permissão menu', master=False):
        cliente = self.app.test_client()
        cliente.get('/admin/login')
        with cliente.session_transaction() as sessao:
            sessao.update(logged_in=True, user_id=usuario_id, user_nome=nome, eh_master=master)
        return cliente

    def _paginas_com_menu(self):
        with closing(self.horarios.get_db()) as conn, conn:
            evento = conn.execute("INSERT INTO eventos (data_evento, nome) VALUES ('2030-01-02', 'Evento menu')").lastrowid
            funcionario = conn.execute("INSERT INTO funcionarios (nome, ativo) VALUES ('Pessoa menu', 1)").lastrowid
            ausencia = conn.execute("INSERT INTO ausencias (funcionario_id, motivo, data_inicio, data_fim) "
                                    "VALUES (?, 'Férias', '2030-01-02', '2030-01-03')", (funcionario,)).lastrowid
        self.addCleanup(self._apagar_evento_funcionario, evento, funcionario, ausencia)
        publicas = ['/', '/servidor/DB01', '/todos', '/inativos', '/orfaos', '/historico', '/backups-ftp',
                    '/horarios', '/certificados', '/cnpj', '/admin/login', '/admin/esqueci-senha',
                    '/admin/register', '/admin/redefinir-senha/token-invalido']
        logadas = ['/admin', '/admin/importar-lojas', '/admin/atualizar-lojas-info',
                   f'/horarios/editar_evento/{evento}', f'/horarios/editar_funcionario/{funcionario}',
                   f'/horarios/editar_ausencia/{ausencia}']
        return publicas, logadas

    def _apagar_evento_funcionario(self, evento, funcionario, ausencia):
        with closing(self.horarios.get_db()) as conn, conn:
            conn.execute('DELETE FROM ausencias WHERE id = ?', (ausencia,))
            conn.execute('DELETE FROM eventos WHERE id = ?', (evento,))
            conn.execute('DELETE FROM funcionarios WHERE id = ?', (funcionario,))

    def test_menu_comum_unico_com_um_tema_em_todas_as_paginas(self):
        publicas, logadas = self._paginas_com_menu()
        publicas.extend(['/agentes', '/escala', '/rtc'])
        logadas.append('/horarios/novo_funcionario')
        visitante = self.app.test_client()
        casos = [(visitante, caminho) for caminho in publicas] + \
                [(self.client, caminho) for caminho in publicas + logadas]
        with self._dados_simulados():
            for cliente, caminho in casos:
                logado = cliente is self.client
                with self.subTest(caminho=caminho, logado=logado):
                    resposta = cliente.get(caminho)
                    self.assertEqual(resposta.status_code, 200)
                    html = resposta.get_data(as_text=True)
                    menu = _menu_unico(self, html)
                    self.assertEqual(menu.pai.tag, 'header')
                    self.assertIn('barra-site', menu.pai.attrs.get('class', '').split())
                    self.assertEqual(menu.pai.pai.tag, 'body')
                    self.assertIn('menu_navegacao.css?v=menu-20261217-1', html)
                    nos = list(_Dom(html).raiz.descendentes())
                    self.assertEqual(sum(no.attrs.get('id') == 'theme-toggle' for no in nos), 1)
                    self.assertFalse(any('dataset.theme' in no.attrs.get('onclick', '') for no in nos),
                                     'tema deve ser controlado só pelo ui.js')
                    folhas = [urlsplit(no.attrs.get('href', '')).path for no in nos
                              if no.tag == 'link' and no.attrs.get('rel') == 'stylesheet']
                    self.assertIn('/static/ui.css', folhas)
                    self.assertEqual(folhas.count('/static/menu_navegacao.css'), 1)
                    self.assertLess(folhas.index('/static/ui.css'), folhas.index('/static/menu_navegacao.css'))
                    self.assertTrue(any(no.tag == 'script' and urlsplit(no.attrs.get('src', '')).path == '/static/ui.js'
                                        for no in nos))
                    self.assertEqual(_submenu(menu, 'Gerenciar') is not None, logado)
                    if any('marcarSemCnpjIgnorados' in no.attrs.get('onclick', '') for no in menu.descendentes()):
                        # A ação do Gerenciar faz POST via ui.js: a página precisa fornecer o token CSRF.
                        self.assertTrue(any(no.tag == 'meta' and no.attrs.get('name') == 'csrf-token'
                                            and no.attrs.get('content') for no in nos))
                        self.assertTrue(any(no.tag == 'script' and urlsplit(no.attrs.get('src', '')).path == '/static/csrf.js'
                                            for no in nos))

    def test_acao_ignorar_sem_cnpj_do_menu_usa_contrato_do_endpoint(self):
        js = (Path(self.original_dir) / 'static' / 'ui.js').read_text(encoding='utf-8')
        cabecalhos = set(re.findall(r"X-CSRF[-\w]*", js))
        self.assertLessEqual(cabecalhos, {'X-CSRF-Token'}, 'o servidor só aceita X-CSRF-Token')
        resposta = self.client.post('/admin/lojas/ignorar-sem-cnpj', json={}, headers={'X-CSRF-Token': self.token})
        chaves = set(resposta.get_json())
        usadas = set(re.findall(r"\bdata\.(\w+)", js))
        self.assertIn('sucesso', chaves & usadas, 'ui.js deve decidir pelo campo sucesso do endpoint')
        self.assertIn('mensagem', chaves & usadas)
        self.assertEqual(self.client.post('/admin/lojas/ignorar-sem-cnpj', json={}).status_code, 400)

    def test_menu_ordem_e_grupo_direito(self):
        visitante = self.app.test_client()
        with self._dados_simulados():
            for cliente, logado in ((visitante, False), (self.client, True)):
                with self.subTest(logado=logado):
                    menu = _menu_unico(self, cliente.get('/todos').text)
                    nos = list(menu.descendentes())
                    bancos = next(no for no in nos if no.tag == 'select')
                    horarios = next(no for no in nos if no.tag == 'a' and no.attrs.get('href') == '/horarios'
                                    and 'Horários' in no.texto() and not any(a.tag == 'details' for a in no.ancestrais()))
                    transcritor = next(no for no in nos if no.tag == 'a' and ':8501' in no.attrs.get('href', '')
                                       and not any(a.tag == 'details' for a in no.ancestrais()))
                    atualizar, tema, conta = _atualizar(menu), next(no for no in nos if no.attrs.get('id') == 'theme-toggle'), _conta(menu)
                    sequencia = [bancos, _submenu(menu, 'Consultas'), _submenu(menu, 'Links'), horarios, transcritor]
                    if logado:
                        sequencia.append(_submenu(menu, 'Gerenciar'))
                    sequencia += [atualizar, tema, conta]
                    self.assertNotIn(None, sequencia)
                    posicoes = [nos.index(no) for no in sequencia]
                    self.assertEqual(posicoes, sorted(posicoes))
                    self.assertNotIn('Visualização', menu.texto())
                    self.assertEqual(bancos.attrs.get('title'), 'Bancos')
                    grupo = next(a for a in atualizar.ancestrais() if tema in a.descendentes() and conta in a.descendentes())
                    self.assertIsNot(grupo, menu, 'Atualizar, Tema e Conta devem ficar agrupados')
                    self.assertNotIn(bancos, list(grupo.descendentes()))

    def test_menu_links_externos_em_nova_aba(self):
        with self._dados_simulados():
            menu = _menu_unico(self, self.app.test_client().get('/todos').text)
        links = _submenu(menu, 'Links')
        consultas = _submenu(menu, 'Consultas')
        self.assertIsNotNone(links)
        self.assertEqual(links.tag, consultas.tag)
        anchors = _links(links)
        for rotulo in ('TEF-SiTEF', 'SmartPOS', 'Downloads', 'Reforma Tributária', 'API Infobrasil'):
            with self.subTest(rotulo=rotulo):
                link = next((a for a in anchors if rotulo in a.texto()), None)
                self.assertIsNotNone(link)
                self.assertEqual(link.attrs.get('target'), '_blank')
                self.assertIn('noopener', link.attrs.get('rel', '').split())
                self.assertEqual(sum(a.attrs.get('href') == link.attrs['href'] for a in _links(menu)), 1)

    def test_menu_atualizar_so_icone_preserva_filtros(self):
        with self._dados_simulados():
            menu = _menu_unico(self, self.app.test_client().get(
                '/todos?busca=cliente&ordem=tamanho&filtro=sem_lojas').text)
        atualizar = _atualizar(menu)
        self.assertIsNotNone(atualizar)
        self.assertEqual(atualizar.texto(), '↻')
        self.assertEqual(atualizar.attrs.get('title'), 'Atualizar dados do servidor')
        consulta = parse_qs(urlsplit(atualizar.attrs.get('href', '')).query)
        self.assertEqual(consulta.get('atualizar'), ['1'])
        self.assertEqual(consulta.get('busca'), ['cliente'])
        self.assertEqual(consulta.get('ordem'), ['tamanho'])
        self.assertEqual(consulta.get('filtro'), ['sem_lojas'])

    def test_menu_conta_deslogado_e_logado(self):
        with self._dados_simulados():
            menu = _menu_unico(self, self.app.test_client().get('/todos').text)
            conta = _conta(menu)
            self.assertEqual(conta.tag, 'a')
            self.assertEqual(conta.attrs.get('title'), 'Entrar')
            self.assertEqual(conta.attrs.get('aria-label'), 'Entrar')
            self.assertEqual(conta.texto(), '', 'deslogado mostra só o ícone de perfil')
            self.assertTrue(any(no.tag == 'svg' for no in conta.descendentes()))
            self.assertFalse(any(no.tag == 'form' for no in menu.descendentes()))

            menu = _menu_unico(self, self.client.get('/todos').text)
        conta = _conta(menu)
        self.assertEqual(conta.tag, 'details')
        self.assertIn(self.bancos.nome_para_assinatura('Teste'), conta.texto())
        self.assertFalse(any(urlsplit(a.attrs.get('href', '')).path == '/admin/login' for a in _links(menu)))
        sair = next(no for no in conta.descendentes() if no.tag == 'form')
        self.assertEqual(sair.attrs.get('method', '').upper(), 'POST')
        self.assertTrue(any(no.attrs.get('name') == 'csrf_token' and no.attrs.get('value')
                            for no in sair.descendentes()))

    def test_menu_gerenciar_so_acoes_administrativas(self):
        with self._dados_simulados():
            menu = _menu_unico(self, self.client.get('/todos').text)
        gerenciar = _submenu(menu, 'Gerenciar')
        self.assertIsNotNone(gerenciar)
        hrefs_gerenciar = {a.attrs.get('href') for a in _links(gerenciar)}
        self.assertTrue(any(urlsplit(h).path == '/admin' for h in hrefs_gerenciar))
        self.assertIn('/admin/importar-lojas', hrefs_gerenciar)
        publicos = {a.attrs.get('href') for a in _links(menu) if gerenciar not in a.ancestrais()}
        self.assertFalse(hrefs_gerenciar & publicos, 'Gerenciar não pode repetir links públicos')
        self.assertFalse(any(urlsplit(h).netloc for h in hrefs_gerenciar), 'sem links externos em Gerenciar')
        self.assertFalse(any('relatorio-clientes-lojas' in h for h in hrefs_gerenciar))

    def test_menu_permissao_lida_do_banco_e_nome_escapado(self):
        nome = '<img src=x onerror=alert(1)>'
        usuario_id = self._criar_usuario_sem_permissao(nome)
        try:
            cliente = self._cliente_logado(usuario_id, nome=nome)
            with self._dados_simulados():
                html = cliente.get('/horarios').text
                self.assertFalse(any('onerror' in no.attrs for no in _Dom(html).raiz.descendentes()),
                                 'nome do usuário deve ser escapado')
                self.assertIn('&lt;img', html)
                gerenciar = _submenu(_menu_unico(self, html), 'Gerenciar')
                self.assertFalse(any(urlsplit(a.attrs.get('href', '')).path.startswith('/admin')
                                     for a in _links(gerenciar)))
                with closing(self.bancos.get_db_connection()) as conn, conn:
                    conn.execute('UPDATE usuarios SET perm_gestao_bancos = 1 WHERE id = ?', (usuario_id,))
                gerenciar = _submenu(_menu_unico(self, cliente.get('/horarios').text), 'Gerenciar')
                self.assertTrue(any(urlsplit(a.attrs.get('href', '')).path == '/admin' for a in _links(gerenciar)))
                with closing(self.bancos.get_db_connection()) as conn, conn:
                    conn.execute('UPDATE usuarios SET ativo = 0, perm_gestao_bancos = 1 WHERE id = ?', (usuario_id,))
                resposta = cliente.get('/horarios')
                if resposta.status_code == 200:
                    gerenciar = _submenu(_menu_unico(self, resposta.text), 'Gerenciar')
                    self.assertFalse(gerenciar and any(urlsplit(a.attrs.get('href', '')).path == '/admin'
                                                       for a in _links(gerenciar)))
        finally:
            self._remover_usuario(usuario_id)

    def test_menu_horarios_mantem_usuario_sem_permissao_na_pagina(self):
        with closing(self.horarios.get_db()) as conn, conn:
            usuario_id = conn.execute(
                'INSERT INTO usuarios (nome, email, senha_hash, eh_master, ativo, perm_gestao_bancos, perm_horarios) '
                'VALUES (?, ?, ?, 0, 1, 0, 0)',
                ('Sem permissão', 'sem-permissao@example.invalid', generate_password_hash(self.password)),
            ).lastrowid
        try:
            with self.client.session_transaction() as session:
                session.update(logged_in=True, user_id=usuario_id, eh_master=False)
            resposta = self.client.get('/horarios')
            self.assertEqual(resposta.status_code, 200)
            self.assertIn('aria-label="Gestão de bancos (sem permissão)"', resposta.text)
            self.assertIn('aria-label="Gestão de horários (sem permissão)"', resposta.text)
        finally:
            with closing(self.horarios.get_db()) as conn, conn:
                conn.execute('DELETE FROM usuarios WHERE id = ?', (usuario_id,))

    def test_modais_de_exclusao_admin_nao_dependem_do_bootstrap(self):
        html = self.bancos.HTML_ADMIN
        self.assertNotIn('class="modal fade"', html)
        self.assertNotIn('data-bs-toggle="modal"', html)
        self.assertIn('class="app-modal" id="modalExcluir', html)
        self.assertIn("onclick=\"openModal('modalExcluir", html)

    def test_historico_cria_indice_composto(self):
        caminho = str(Path(self.temp.name) / 'historico-indice.db')
        with patch.object(self.bancos, 'DB_HISTORICO', caminho):
            self.bancos.init_db_historico()
        with closing(sqlite3.connect(caminho)) as conn:
            indices = conn.execute("PRAGMA index_list('historico_servidores')").fetchall()
            nomes = {indice[1] for indice in indices}
            self.assertIn('idx_historico_servidor_data', nomes)
            colunas = conn.execute(
                "PRAGMA index_xinfo('idx_historico_servidor_data')"
            ).fetchall()
        self.assertEqual([(coluna[2], coluna[3]) for coluna in colunas[:2]], [
            ('servidor', 0), ('data', 1)
        ])

    def test_historico_tem_scroll_graficos_otimizados_e_chart_condicional(self):
        with closing(sqlite3.connect(self.bancos.DB_HISTORICO)) as conn, conn:
            conn.execute('DELETE FROM historico_servidores')
            conn.executemany(
                'INSERT INTO historico_servidores (data, servidor, total_bytes, qtd_bancos) VALUES (?, ?, ?, ?)',
                [('2026-09-21', 'DB01', 1024 ** 3, 1),
                 ('2026-09-22', 'DB01', 2 * 1024 ** 3, 2)],
            )
        with patch.dict(self.bancos.SERVIDORES, {'DB01': {}}, clear=True):
            pagina = self.client.get('/historico?servidores=DB01').get_data(as_text=True)
        self.assertIn('class="historico-scroll" role="region"', pagina)
        self.assertIn('/static/vendor/chart.js/chart.umd.min.js', pagina)
        self.assertNotIn('cdn.jsdelivr.net/npm/chart.js', pagina)
        self.assertIn('id="chart-historico-linha"', pagina)
        self.assertIn('id="chart-historico-area"', pagina)
        self.assertIn('role="img" aria-label="Evolução do consumo', pagina)
        self.assertIn('Seu navegador não suporta gráficos em canvas.', pagina)
        self.assertIn('animation: false', pagina)
        self.assertIn('normalized: true', pagina)
        self.assertIn('maxTicksLimit: 12', pagina)
        self.assertIn("stack: 'espaco-servidores'", pagina)

        with patch.dict(self.bancos.SERVIDORES, {}, clear=True):
            pagina_comum = self.client.get('/inativos').get_data(as_text=True)
        self.assertNotIn('chart.umd.min.js', pagina_comum)

    def test_historico_limita_somente_tabela_e_avisa_total(self):
        registros = [
            ((date(2025, 1, 1) + timedelta(days=i)).isoformat(),
             'DB01', (i + 1) * 1024 ** 3, 1)
            for i in range(1201)
        ]
        with closing(sqlite3.connect(self.bancos.DB_HISTORICO)) as conn, conn:
            conn.execute('DELETE FROM historico_servidores')
            conn.executemany(
                'INSERT OR REPLACE INTO historico_servidores (data, servidor, total_bytes, qtd_bancos) VALUES (?, ?, ?, ?)',
                registros,
            )
        with patch.dict(self.bancos.SERVIDORES, {'DB01': {}}, clear=True):
            pagina = self.client.get('/historico?servidores=DB01').get_data(as_text=True)
        self.assertIn('Exibindo 500 de 1201 registros.', pagina)
        self.assertIn('selecione um período menor', pagina)
        self.assertIn('Gráfico amostrado: 1000 de 1201 datas', pagina)
        match = re.search(r'const dadosHistorico = (\{.*\});', pagina)
        self.assertIsNotNone(match)
        grafico = json.loads(match.group(1))
        self.assertEqual(len(grafico['labels']), 1000)
        self.assertEqual(grafico['labels'][0], registros[0][0])
        self.assertEqual(grafico['labels'][-1], registros[-1][0])
        self.assertTrue(all(len(dataset['data']) == 1000 for dataset in grafico['datasets']))
        self.assertEqual(pagina.count('<td><strong>'), 500)

    def test_coleta_sem_servidores_e_limite_de_oito_threads(self):
        with patch.dict(self.bancos.SERVIDORES, {}, clear=True):
            self.assertEqual(self.bancos.buscar_em_todos_servidores(), ([], 0, []))
            self.assertEqual(self.bancos.obter_metricas_servidores(), [])

        servidores = {f'DB{i:02d}': {'ip': 'localhost'} for i in range(9)}
        executor_real = self.bancos.ThreadPoolExecutor
        with patch.dict(self.bancos.SERVIDORES, servidores, clear=True), \
                patch.object(self.bancos, 'obter_dados_servidor_linux', return_value=([], 0, [])), \
                patch.object(self.bancos, 'ThreadPoolExecutor', wraps=executor_real) as executor:
            self.bancos.buscar_em_todos_servidores()
        executor.assert_called_once_with(max_workers=8)

        self.bancos.limpar_cache_global()
        with patch.dict(self.bancos.SERVIDORES, servidores, clear=True), \
                patch.object(self.bancos, 'obter_dados_servidor_linux', return_value=([], 0, [])), \
                patch.object(self.bancos, 'calcular_runway_disco', return_value={}), \
                patch.object(self.bancos, 'ThreadPoolExecutor', wraps=executor_real) as executor:
            self.bancos.obter_metricas_servidores(salvar_db=False)
        executor.assert_called_once_with(max_workers=8)

    def test_varredura_de_orfaos_so_quando_solicitada_e_cache_expresso(self):
        arquivo_conf = MagicMock()
        arquivo_conf.__enter__.return_value.read.return_value = b'db = /opt/infobrasil/db.fdb\n'
        stat = MagicMock(st_size=1024, st_mtime=1)
        sftp = MagicMock()
        sftp.open.return_value = arquivo_conf
        sftp.stat.return_value = stat
        ssh = MagicMock()
        ssh.open_sftp.return_value = sftp
        ssh.exec_command.return_value = (MagicMock(), MagicMock(), MagicMock())
        ssh.exec_command.return_value[1].read.return_value = b''
        ssh.exec_command.return_value[1].channel.recv_exit_status.return_value = 0
        ssh.exec_command.return_value[2].read.return_value = b''
        info = {'ip': 'localhost', 'porta_fb': 3050}

        self.bancos.limpar_cache_global()
        with patch.object(self.bancos, 'conectar_ssh', return_value=ssh):
            self.bancos.obter_dados_servidor_linux('DB01', info)
        ssh.exec_command.assert_not_called()
        self.assertFalse(self.bancos.CACHE_DADOS['bancos_por_servidor']['DB01']['orfaos_coletados'])

        ssh.reset_mock()
        with patch.object(self.bancos, 'conectar_ssh', return_value=ssh):
            self.bancos.obter_dados_servidor_linux('DB01', info, varrer_orfaos=True)
        ssh.exec_command.assert_called_once()
        self.assertTrue(self.bancos.CACHE_DADOS['bancos_por_servidor']['DB01']['orfaos_coletados'])

        ssh.reset_mock()
        with patch.object(self.bancos, 'conectar_ssh', return_value=ssh):
            self.bancos.obter_dados_servidor_linux('DB01', info, varrer_orfaos=True)
        ssh.exec_command.assert_not_called()

        # Uma atualização comum forçada não pode descartar a lista rica já coletada.
        with patch.object(self.bancos, 'conectar_ssh', return_value=ssh):
            self.bancos.obter_dados_servidor_linux('DB01', info, forcar_atualizacao=True)
        cache = self.bancos.CACHE_DADOS['bancos_por_servidor']['DB01']
        self.assertTrue(cache['orfaos_coletados'])

    def test_cache_concorrente_descarta_coleta_anterior_a_atualizacao(self):
        iniciou = threading.Event()
        liberar = threading.Event()
        arquivo_conf = MagicMock()
        arquivo_conf.__enter__.return_value.read.return_value = b'db = /opt/infobrasil/db.fdb\n'
        sftp = MagicMock()
        sftp.stat.return_value = MagicMock(st_size=1024, st_mtime=1)
        def abrir(*_args, **_kwargs):
            iniciou.set()
            liberar.wait(2)
            return arquivo_conf
        sftp.open.side_effect = abrir
        ssh = MagicMock()
        ssh.open_sftp.return_value = sftp
        info = {'ip': 'localhost', 'porta_fb': 3050}

        self.bancos.limpar_cache_global()
        with patch.object(self.bancos, 'conectar_ssh', return_value=ssh):
            thread = threading.Thread(
                target=self.bancos.obter_dados_servidor_linux,
                args=('DB01', info), daemon=True
            )
            thread.start()
            self.assertTrue(iniciou.wait(1))
            geracao_nova = self.bancos.limpar_cache_global()
            liberar.set()
            thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(self.bancos.CACHE_DADOS['generation'], geracao_nova)
        self.assertNotIn('DB01', self.bancos.CACHE_DADOS['bancos_por_servidor'])

        # A primeira leitura após invalidar precisa abrir uma conexão e gravar a geração nova.
        sftp.open.side_effect = None
        sftp.open.return_value = arquivo_conf
        with patch.object(self.bancos, 'conectar_ssh', return_value=ssh) as conectar:
            dados, _, _ = self.bancos.obter_dados_servidor_linux('DB01', info)
        conectar.assert_called_once()
        self.assertEqual(dados[0]['alias'], 'db')
        self.assertIn('DB01', self.bancos.CACHE_DADOS['bancos_por_servidor'])

    def test_cache_de_orfaos_tem_frescor_independente_e_fast_path_sem_lock(self):
        self.bancos.limpar_cache_global()
        self.bancos.CACHE_DADOS['ttl_segundos'] = 100
        self.bancos.CACHE_DADOS['bancos_por_servidor']['DB01'] = {
            'dados': [{'alias': 'db', 'eh_inativo': False}], 'bytes': 10,
            'orfaos': [{'caminho': '/opt/infobrasil/orfao.fdb'}],
            'orfaos_coletados': True, 'timestamp': 200, 'orfaos_timestamp': 100,
        }
        with patch.object(self.bancos.time, 'time', return_value=250), \
                patch.object(self.bancos, '_lock_servidor', side_effect=AssertionError('lock desnecessario')):
            dados, total, orfaos = self.bancos.obter_dados_servidor_linux('DB01', {})
        self.assertEqual((dados[0]['alias'], total, orfaos), ('db', 10, []))
        with patch.object(self.bancos.time, 'time', return_value=250):
            self.assertIsNone(self.bancos._obter_resultado_cache_servidor(
                'DB01', None, False, False, True
            ))
        self.bancos.CACHE_DADOS['ttl_segundos'] = 600

    def test_falha_na_varredura_nao_cacheia_orfaos_nem_grava_snapshot_parcial(self):
        arquivo_conf = MagicMock()
        arquivo_conf.__enter__.return_value.read.return_value = b'db = /opt/infobrasil/db.fdb\n'
        sftp = MagicMock()
        sftp.open.return_value = arquivo_conf
        sftp.stat.return_value = MagicMock(st_size=100, st_mtime=1)
        stdout = MagicMock()
        stdout.read.return_value = b''
        stdout.channel.recv_exit_status.return_value = 1
        stderr = MagicMock()
        stderr.read.return_value = b'permission denied'
        ssh = MagicMock()
        ssh.open_sftp.return_value = sftp
        ssh.exec_command.return_value = (MagicMock(), stdout, stderr)
        info = {'ip': 'localhost', 'porta_fb': 3050}
        self.bancos.limpar_cache_global()
        with patch.object(self.bancos, 'conectar_ssh', return_value=ssh):
            dados, _, orfaos = self.bancos.obter_dados_servidor_linux(
                'DB01', info, modo_busca_unificada=True, varrer_orfaos=True
            )
        self.assertIn('erro', dados[0])
        self.assertEqual(orfaos, [])
        self.assertNotIn('DB01', self.bancos.CACHE_DADOS['bancos_por_servidor'])

        for nome, saida, efeito_stat in (
            ('decode', b'\xff', None),
            ('banco_configurado', b'', [
                MagicMock(st_size=100, st_mtime=1),
                OSError('stat do banco falhou'),
            ]),
            ('stat', b'/opt/infobrasil/orfao.fdb\n', [
                MagicMock(st_size=100, st_mtime=1),
                MagicMock(st_size=100, st_mtime=1),
                OSError('stat falhou'),
            ]),
        ):
            with self.subTest(falha=nome):
                self.bancos.limpar_cache_global()
                stdout.read.return_value = saida
                stdout.channel.recv_exit_status.return_value = 0
                sftp.stat.side_effect = efeito_stat
                with patch.object(self.bancos, 'conectar_ssh', return_value=ssh):
                    resultado, _, _ = self.bancos.obter_dados_servidor_linux(
                        'DB01', info, modo_busca_unificada=True, varrer_orfaos=True
                    )
                self.assertIn('erro', resultado[0])
                self.assertNotIn('DB01', self.bancos.CACHE_DADOS['bancos_por_servidor'])
        sftp.stat.side_effect = None

        caminho = str(Path(self.temp.name) / 'snapshot-incompleto.db')
        with patch.dict(self.bancos.SERVIDORES, {'DB01': info}, clear=True), \
                patch.object(self.bancos, 'DB_HISTORICO', caminho), \
                patch.object(self.bancos, 'obter_dados_servidor_linux', return_value=(dados, 100, [])):
            self.bancos.init_db_historico()
            self.bancos.salvar_historico_diario()
        with closing(sqlite3.connect(caminho)) as conn:
            quantidade = conn.execute('SELECT COUNT(*) FROM historico_servidores').fetchone()[0]
        self.assertEqual(quantidade, 0)

    def test_snapshot_historico_faz_uma_coleta_ssh_por_servidor(self):
        bancos = [
            {'arquivo_existe': True, 'eh_inativo': False},
            {'arquivo_existe': True, 'eh_inativo': True},
        ]
        orfaos = [{'tamanho_bytes': 25}]
        info = {'ip': 'localhost', 'porta_fb': 3050}
        with patch.dict(self.bancos.SERVIDORES, {'DB01': info}, clear=True), \
                patch.object(self.bancos, 'obter_dados_servidor_linux', return_value=(bancos, 100, orfaos)) as coletar:
            self.assertEqual(
                self.bancos.calcular_espaco_total_incluindo_sombra('DB01', info, True), 125
            )
        coletar.assert_called_once_with(
            'DB01', info, modo_busca_unificada=True,
            varrer_orfaos=True, forcar_atualizacao=True
        )

        caminho = str(Path(self.temp.name) / 'snapshot-historico.db')
        with patch.dict(self.bancos.SERVIDORES, {'DB01': info}, clear=True), \
                patch.object(self.bancos, 'DB_HISTORICO', caminho), \
                patch.object(self.bancos, 'obter_dados_servidor_linux', return_value=(bancos, 100, orfaos)) as coletar:
            self.bancos.init_db_historico()
            self.bancos.salvar_historico_diario()
        coletar.assert_called_once()
        with closing(sqlite3.connect(caminho)) as conn:
            total, quantidade = conn.execute(
                'SELECT total_bytes, qtd_bancos FROM historico_servidores WHERE servidor = ?',
                ('DB01',)
            ).fetchone()
        self.assertEqual((total, quantidade), (125, 1))

    def test_alias_e_caminho_remotos_nao_entram_em_javascript_ou_innerhtml(self):
        html_publico = self.bancos.HTML_LAYOUT
        html_admin = self.bancos.HTML_ADMIN
        self.assertNotIn("toggleDetalhes('{{ banco.alias }}')", html_publico)
        self.assertNotIn("copiarString('{{ banco.cname_string }}'", html_publico)
        self.assertIn('onclick="toggleDetalhes(this)"', html_publico)
        self.assertIn('data-cname="{{ banco.cname_string }}"', html_publico)
        self.assertNotIn("confirm('Inativar o alias {{ b.alias }}?')", html_admin)
        self.assertNotIn('${originalAlias}', html_admin)
        self.assertNotIn('${originalCaminho}', html_admin)
        self.assertIn('textContent = originalAlias', html_admin)
        self.assertIn('textContent = originalCaminho', html_admin)

    def test_lista_de_servidores_inicia_teste_de_todos_os_cnames(self):
        html = self.bancos.HTML_LAYOUT
        self.assertIn('data-host="{{ banco.cname_string }}"', html)
        self.assertIn('testarCnames();', html)
        self.assertIn('Novos Hospedados:', html)
        self.assertNotIn('Últimos Clientes Hospedados:', html)

    def test_admin_sem_servidores_responde_controladamente(self):
        with patch.dict(self.bancos.SERVIDORES, {}, clear=True), \
                patch.object(self.bancos, 'conectar_ssh') as conectar:
            resposta = self.client.get('/admin')
        self.assertEqual(resposta.status_code, 503)
        self.assertIn(b'Nenhum servidor', resposta.data)
        conectar.assert_not_called()

    def test_pagina_orfaos_exibe_falha_sem_falso_sucesso(self):
        erro = {
            'servidor': 'DB01', 'erro': 'Erro SSH: varredura incompleta',
            'arquivo_existe': False, 'tamanho_bytes': 0,
        }
        with patch.object(self.bancos, 'buscar_em_todos_servidores', return_value=([erro], 0, [])), \
                patch.object(self.bancos, 'obter_metricas_servidores', return_value=[]):
            resposta = self.client.get('/orfaos')
        self.assertEqual(resposta.status_code, 200)
        self.assertIn(b'N\xc3\xa3o foi poss\xc3\xadvel concluir a varredura', resposta.data)
        self.assertIn(b'DB01', resposta.data)
        self.assertIn(b'varredura incompleta', resposta.data)
        self.assertNotIn(b'Nenhum arquivo \xc3\xb3rf\xc3\xa3o', resposta.data)

    def test_cache_backups_respeita_geracao_e_timestamp_pos_io(self):
        iniciou = threading.Event()
        liberar = threading.Event()
        resposta_http = MagicMock()
        resposta_http.__enter__.return_value = resposta_http
        resposta_http.read.side_effect = lambda: (
            iniciou.set(), liberar.wait(2), b'ultima atualizacao: teste'
        )[-1]
        self.bancos.limpar_cache_global()
        with patch.object(self.bancos.urllib.request, 'urlopen', return_value=resposta_http), \
                patch.object(self.bancos, 'interpretar_status_backups', return_value={'clientes': []}):
            thread = threading.Thread(target=self.bancos.obter_status_backups_ftp, daemon=True)
            thread.start()
            self.assertTrue(iniciou.wait(1))
            self.bancos.limpar_cache_global()
            liberar.set()
            thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertIsNone(self.bancos.CACHE_DADOS['backups_ftp']['dados'])

        resposta_http.read.side_effect = None
        resposta_http.read.return_value = b'ok'
        with patch.object(self.bancos.urllib.request, 'urlopen', return_value=resposta_http), \
                patch.object(self.bancos, 'interpretar_status_backups', return_value={'clientes': []}), \
                patch.object(self.bancos.time, 'time', side_effect=[10, 20]):
            self.bancos.obter_status_backups_ftp()
        self.assertEqual(self.bancos.CACHE_DADOS['backups_ftp']['timestamp'], 20)

    def test_atualizacao_invalida_cache_uma_vez_sem_propagar_forcado(self):
        with patch.dict(self.bancos.SERVIDORES, {}, clear=True), \
                patch.object(self.bancos, 'limpar_cache_global', wraps=self.bancos.limpar_cache_global) as limpar, \
                patch.object(self.bancos, 'obter_metricas_servidores', return_value=[]) as metricas, \
                patch.object(self.bancos, 'buscar_em_todos_servidores', return_value=([], 0, [])) as buscar:
            resposta = self.client.get('/todos?atualizar=1')
        self.assertEqual(resposta.status_code, 200)
        limpar.assert_called_once_with()
        self.assertNotIn('forcar_atualizacao', metricas.call_args.kwargs)
        self.assertNotIn('forcar_atualizacao', buscar.call_args.kwargs)

    def test_backup_atrasado_aparece_no_filtro_e_totalizador(self):
        from backups import interpretar_status_backups
        status = interpretar_status_backups(
            '<font color="red">O cliente loja-teste possui o arquivo criado a 2 dias '
            '- status [ERRO] 2026-09-08 22:00:00.</font>')
        with patch.object(self.bancos, 'obter_status_backups_ftp', return_value=status):
            response = self.client.get('/backups-ftp?filtro=atrasado')
            self.assertEqual(response.status_code, 200)
            self.assertIn(b'card-cliente status-ATRASADO', response.data)
            self.assertIn(b'loja-teste', response.data)
            self.assertIn(b'<div class="valor">1</div>', response.data)
            response = self.client.get('/backups-ftp?filtro=sem_arquivo')
            self.assertNotIn(b'loja-teste', response.data)

    def test_job_alerta_backups_agendado_as_09h(self):
        job = self.bancos.scheduler.get_job('alerta_backups_diario')
        self.assertIsNotNone(job)
        self.assertEqual(str(job.trigger.timezone), 'America/Fortaleza')
        # Verifica campos de hora=9 e minuto=0
        campos = {f.name: str(f) for f in job.trigger.fields}
        self.assertEqual(campos.get('hour'), '9')
        self.assertEqual(campos.get('minute'), '0')

    def test_backups_ftp_pagina_renderiza_marcador_e_historico(self):
        from backups import interpretar_status_backups
        status = interpretar_status_backups('''
O cliente loja-ok possui o arquivo criado a menos de 1 dia - status [OK] 2026-10-12 22:00:00.
O cliente loja-critica esta a mais de 1 dia sem bkp - status ERRO 2026-10-09 10:00:00.
''')
        with patch.object(self.bancos, 'obter_status_backups_ftp', return_value=status):
            response = self.client.get('/backups-ftp')
            self.assertEqual(response.status_code, 200)
            self.assertIn(b'Alerta Di\xc3\xa1rio de Backups em Atraso', response.data)
            self.assertIn(b'suporte@infobrasilsistemas.com.br', response.data)
            self.assertIn(b'card-cliente status-ATRASADO critico', response.data)
            self.assertIn(b'Atraso Cr\xc3\xadtico', response.data)
            self.assertIn(b'Hist\xc3\xb3rico de Alertas de Backup Enviados', response.data)

    def test_executar_rotina_alerta_backups_limite_diario_e_criterio(self):
        agora = datetime.now(self.bancos.FUSO_LOCAL)
        hoje_teste = agora.strftime('%Y-%m-%d')
        ontem_str = (agora - timedelta(days=1)).strftime('%Y-%m-%d %H:%M:%S')
        quatro_dias_str = (agora - timedelta(days=4)).strftime('%Y-%m-%d %H:%M:%S')

        status_sem_criticos = {
            'clientes': [
                {'alias': 'ok1', 'status': 'OK', 'idade': 'menos de 1 dia', 'timestamp': ontem_str},
                {'alias': 'atrasado1', 'status': 'ATRASADO', 'idade': 'a mais de 1 dia', 'timestamp': ontem_str},
            ],
            'total_ok': 1, 'total_atrasado': 1, 'total_erro': 0, 'ultima_atualizacao': agora.strftime('%Y-%m-%d %H:%M:%S')
        }
        status_com_criticos = {
            'clientes': [
                {'alias': 'ok1', 'status': 'OK', 'idade': 'menos de 1 dia', 'timestamp': ontem_str},
                {'alias': 'critico1', 'status': 'ATRASADO', 'idade': 'a mais de 1 dia', 'timestamp': quatro_dias_str},
            ],
            'total_ok': 1, 'total_atrasado': 1, 'total_erro': 0, 'ultima_atualizacao': agora.strftime('%Y-%m-%d %H:%M:%S')
        }

        # Limpa envios anteriores do dia de teste no banco
        with closing(self.bancos.get_db_connection()) as conn, conn:
            conn.execute("DELETE FROM backups_alertas_emails WHERE data_referencia = ?", (hoje_teste,))

        with patch.object(self.bancos, 'obter_status_backups_ftp', return_value=status_sem_criticos), \
                patch.object(self.bancos, 'enviar_email_alerta_backups') as mock_envio:
            # 1. Sem clientes com >= 3 dias: não deve enviar e-mail
            sucesso, msg = self.bancos.executar_rotina_alerta_backups(forcar=False)
            self.assertFalse(sucesso)
            mock_envio.assert_not_called()

        with patch.object(self.bancos, 'obter_status_backups_ftp', return_value=status_com_criticos), \
                patch.object(self.bancos, 'enviar_email_alerta_backups', return_value=(True, 'ok')) as mock_envio:
            # 2. Com cliente com 4 dias (>= 3): envia e-mail
            sucesso, msg = self.bancos.executar_rotina_alerta_backups(forcar=False)
            self.assertTrue(sucesso)
            mock_envio.assert_called_once()
            args = mock_envio.call_args.kwargs
            self.assertEqual(args['destinatario'], 'suporte@infobrasilsistemas.com.br')
            self.assertEqual(args['assunto'], 'Alerta de backup em atraso')
            self.assertIn('critico1', args['corpo_html'])

            # 3. Segunda tentativa no mesmo dia: limite de 1 por dia deve bloquear envio duplicado
            mock_envio.reset_mock()
            sucesso2, msg2 = self.bancos.executar_rotina_alerta_backups(forcar=False)
            self.assertFalse(sucesso2)
            self.assertIn('já enviado hoje', msg2)
            mock_envio.assert_not_called()

            # 4. Disparo com forcar=True: permite envio manual mesmo que já enviado hoje
            sucesso3, msg3 = self.bancos.executar_rotina_alerta_backups(forcar=True, usuario_solicitante='Tester')
            self.assertTrue(sucesso3)
            mock_envio.assert_called_once()

    def test_rota_manual_disparar_alerta_seguranca(self):
        visitante = self.app.test_client()
        visitante.get('/backups-ftp')
        with visitante.session_transaction() as sess:
            token_visitante = sess['_csrf_token']

        # Sem CSRF: erro 400
        self.assertEqual(visitante.post('/admin/backups-ftp/disparar-alerta', data={'forcar': '1'}).status_code, 400)

        # Deslogado mas com CSRF: redireciona para login
        resp = visitante.post('/admin/backups-ftp/disparar-alerta', data={'csrf_token': token_visitante, 'forcar': '1'})
        self.assertEqual(resp.status_code, 302)
        self.assertIn('/admin/login', resp.headers['Location'])

        # Logado como Master: dispara com sucesso e redireciona para backups-ftp
        with patch.object(self.bancos, 'executar_rotina_alerta_backups', return_value=(True, 'Enviado')):
            resp_logado = self.client.post(
                '/admin/backups-ftp/disparar-alerta',
                data={'csrf_token': self.token, 'forcar': '1'}
            )
            self.assertEqual(resp_logado.status_code, 302)
            self.assertIn('/backups-ftp', resp_logado.headers['Location'])
            self.assertIn('msg_sucesso=Enviado', resp_logado.headers['Location'])

    def test_lojas_incompletas_helper_e_filtro(self):
        # 1. Helper
        self.assertTrue(self.bancos.loja_incompleta({'cod_info': '', 'cli_situacao': 'A', 'loj_codigo': '1'}))
        self.assertTrue(self.bancos.loja_incompleta({'cod_info': '123', 'cli_situacao': '', 'loj_codigo': '1'}))
        self.assertTrue(self.bancos.loja_incompleta({'cod_info': '123', 'cli_situacao': 'A', 'loj_codigo': ''}))
        self.assertFalse(self.bancos.loja_incompleta({'cod_info': '123', 'cli_situacao': 'A', 'loj_codigo': '1'}))
        # Se marcada para ignorar, não é considerada incompleta
        self.assertFalse(self.bancos.loja_incompleta({'cod_info': '', 'cli_situacao': '', 'loj_codigo': '1', 'ignorar_incompleto': 1}))
        self.assertFalse(self.bancos.loja_incompleta({'cod_info': '', 'cli_situacao': '', 'loj_codigo': '1', 'ignorar_incompleto': '1'}))

        # 2. Rota /todos?filtro=lojas_incompletas
        with patch.object(self.bancos, 'buscar_em_todos_servidores', return_value=([
            {'alias': 'cli_completo', 'arquivo_existe': True, 'tamanho_bytes': 1000, 'timestamp': 100, 'cname_string': '', 'status_inatividade': {'status': 'ok'}},
            {'alias': 'cli_incompleto', 'arquivo_existe': True, 'tamanho_bytes': 2000, 'timestamp': 200, 'cname_string': '', 'status_inatividade': {'status': 'ok'}},
            {'alias': 'cli_sem_loja', 'arquivo_existe': True, 'tamanho_bytes': 3000, 'timestamp': 300, 'cname_string': '', 'status_inatividade': {'status': 'ok'}},
        ], 6000, [])):
            with patch.object(self.bancos, 'carregar_lojas_clientes', return_value={
                'cli_completo': [{'id': 1, 'cod_info': '10', 'cli_situacao': 'A', 'loj_codigo': '1', 'loj_fantasia': 'F1', 'loj_nome': 'N1', 'loj_cnpj': '000', 'ignorar_incompleto': 0}],
                'cli_incompleto': [
                    {'id': 2, 'cod_info': '11', 'cli_situacao': 'A', 'loj_codigo': '1', 'loj_fantasia': 'F2', 'loj_nome': 'N2', 'loj_cnpj': '111', 'ignorar_incompleto': 0},
                    {'id': 3, 'cod_info': '', 'cli_situacao': '', 'loj_codigo': '2', 'loj_fantasia': 'F3', 'loj_nome': 'N3', 'loj_cnpj': '222', 'ignorar_incompleto': 0}
                ],
                'cli_sem_loja': []
            }):
                resp = self.client.get('/todos?filtro=lojas_incompletas')
                self.assertEqual(resp.status_code, 200)
                html = resp.data.decode('utf-8')
                self.assertIn('data-alias="cli_incompleto"', html)
                self.assertNotIn('data-alias="cli_completo"', html)
                self.assertNotIn('data-alias="cli_sem_loja"', html)
                self.assertIn('Lojas com dados incompletos', html)
                self.assertIn('icone-alerta-incompleto', html)
                self.assertNotIn('incompleta(s)</span>', html)
                self.assertNotIn('tag-pendente', html)

        # 3. Salvar loja marcando ignorar_incompleto
        with closing(self.bancos.get_db_connection()) as conn, conn:
            conn.execute("DELETE FROM clientes_lojas WHERE alias = 'teste_ignorar_alias'")
            cursor = conn.execute(
                "INSERT INTO clientes_lojas (alias, loj_codigo, loj_fantasia, loj_nome, loj_cnpj, cod_info, cli_situacao, ignorar_incompleto) "
                "VALUES ('teste_ignorar_alias', '1', 'Loja Teste', 'Razao', '', '', '', 0)"
            )
            loja_id = cursor.lastrowid

        # Salva marcando para ignorar via rota autenticada
        resp_salvar = self.client.post('/admin/cliente-loja/salvar', json={
            'id': str(loja_id),
            'alias': 'teste_ignorar_alias',
            'loj_codigo': '1',
            'loj_fantasia': 'Loja Teste Alterada',
            'loj_nome': 'Razao',
            'loj_cnpj': '',
            'cod_info': '',
            'cli_situacao': '',
            'ignorar_incompleto': 1
        }, headers={'X-CSRF-Token': self.token})
        self.assertEqual(resp_salvar.status_code, 200)

        with closing(self.bancos.get_db_connection()) as conn:
            linha = conn.execute("SELECT ignorar_incompleto, loj_fantasia FROM clientes_lojas WHERE id = ?", (loja_id,)).fetchone()
            self.assertEqual(linha['ignorar_incompleto'], 1)
            self.assertEqual(linha['loj_fantasia'], 'Loja Teste Alterada')

        with closing(self.bancos.get_db_connection()) as conn, conn:
            conn.execute("DELETE FROM clientes_lojas WHERE alias = 'teste_ignorar_alias'")

    def test_marcar_lojas_sem_cnpj_e_relatorio_clientes_lojas(self):
        # 1. Teste da função marcar_lojas_sem_cnpj_como_ignoradas()
        with closing(self.bancos.get_db_connection()) as conn, conn:
            conn.execute("DELETE FROM clientes_lojas WHERE alias LIKE 'teste_marcar_%'")
            conn.execute(
                "INSERT INTO clientes_lojas (alias, loj_codigo, loj_fantasia, loj_nome, loj_cnpj, cod_info, cli_situacao, ignorar_incompleto) "
                "VALUES ('teste_marcar_1', '1', 'F1', 'N1', '', '', '', 0)"
            )
            conn.execute(
                "INSERT INTO clientes_lojas (alias, loj_codigo, loj_fantasia, loj_nome, loj_cnpj, cod_info, cli_situacao, ignorar_incompleto) "
                "VALUES ('teste_marcar_2', '2', 'F2', 'N2', '   ', '', '', 0)"
            )
            conn.execute(
                "INSERT INTO clientes_lojas (alias, loj_codigo, loj_fantasia, loj_nome, loj_cnpj, cod_info, cli_situacao, ignorar_incompleto) "
                "VALUES ('teste_marcar_3', '3', 'F3', 'N3', '-', '', '', 0)"
            )
            conn.execute(
                "INSERT INTO clientes_lojas (alias, loj_codigo, loj_fantasia, loj_nome, loj_cnpj, cod_info, cli_situacao, ignorar_incompleto) "
                "VALUES ('teste_marcar_4', '4', 'F4', 'N4', '12345678000199', '', '', 0)"
            )

        afetadas = self.bancos.marcar_lojas_sem_cnpj_como_ignoradas()
        self.assertGreaterEqual(afetadas, 3)

        with closing(self.bancos.get_db_connection()) as conn:
            r1 = conn.execute("SELECT ignorar_incompleto FROM clientes_lojas WHERE alias = 'teste_marcar_1'").fetchone()
            r2 = conn.execute("SELECT ignorar_incompleto FROM clientes_lojas WHERE alias = 'teste_marcar_2'").fetchone()
            r3 = conn.execute("SELECT ignorar_incompleto FROM clientes_lojas WHERE alias = 'teste_marcar_3'").fetchone()
            r4 = conn.execute("SELECT ignorar_incompleto FROM clientes_lojas WHERE alias = 'teste_marcar_4'").fetchone()
            self.assertEqual(r1['ignorar_incompleto'], 1)
            self.assertEqual(r2['ignorar_incompleto'], 1)
            self.assertEqual(r3['ignorar_incompleto'], 1)
            self.assertEqual(r4['ignorar_incompleto'], 0)

        # 2. Teste da rota POST /admin/lojas/ignorar-sem-cnpj
        visitante = self.app.test_client()
        visitante.get('/admin/login')
        with visitante.session_transaction() as s:
            vis_token = s['_csrf_token']
        resp_unauth = visitante.post('/admin/lojas/ignorar-sem-cnpj', json={}, headers={'X-CSRF-Token': vis_token})
        self.assertEqual(resp_unauth.status_code, 401)

        # Usuário sem permissão
        usuario_sem_perm = self.app.test_client()
        with closing(self.bancos.get_db_connection()) as conn, conn:
            user_sem_perm_id = conn.execute(
                'INSERT INTO usuarios (nome, email, senha_hash, eh_master, ativo, perm_servidores) VALUES (?, ?, ?, 0, 1, 0)',
                ('Sem Perm', 'semperm@example.invalid', generate_password_hash(self.password)),
            ).lastrowid
        usuario_sem_perm.get('/admin/login')
        with usuario_sem_perm.session_transaction() as s:
            s_token = s['_csrf_token']
            s.update(logged_in=True, user_id=user_sem_perm_id, eh_master=False, perm_servidores=0)

        resp_proibido = usuario_sem_perm.post('/admin/lojas/ignorar-sem-cnpj', json={}, headers={'X-CSRF-Token': s_token})
        self.assertEqual(resp_proibido.status_code, 403)

        # Com permissão (self.client é master)
        resp_ok = self.client.post('/admin/lojas/ignorar-sem-cnpj', json={}, headers={'X-CSRF-Token': self.token})
        self.assertEqual(resp_ok.status_code, 200)
        dados_json = resp_ok.get_json()
        self.assertTrue(dados_json['sucesso'])
        self.assertIn('total', dados_json)

        # Limpeza
        with closing(self.bancos.get_db_connection()) as conn, conn:
            conn.execute("DELETE FROM clientes_lojas WHERE alias LIKE 'teste_marcar_%'")
            conn.execute("DELETE FROM usuarios WHERE id = ?", (user_sem_perm_id,))

        # 3. Teste da rota GET /relatorio-clientes-lojas
        with patch.object(self.bancos, 'buscar_em_todos_servidores', return_value=([
            {'servidor': 'DB01', 'alias': 'cli_rel_1', 'arquivo_existe': True, 'tamanho_bytes': 1048576, 'tamanho_str': '1.0 MB', 'timestamp': 100, 'data_str': '01/01/2026', 'data_criacao': '01/01/2026', 'cname_string': 'cname1', 'status_inatividade': {'status': 'ok'}},
        ], 1048576, [])):
            resp_relatorio = self.client.get('/relatorio-clientes-lojas')
            self.assertEqual(resp_relatorio.status_code, 200)
            self.assertEqual(
                resp_relatorio.content_type,
                'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
            )
            self.assertIn('attachment; filename=relatorio_clientes_lojas_', resp_relatorio.headers.get('Content-Disposition', ''))

            # Validação do arquivo Excel retornado
            import openpyxl
            wb = openpyxl.load_workbook(io.BytesIO(resp_relatorio.data))
            self.assertIn("Resumo Executivo", wb.sheetnames)
            self.assertIn("Clientes e Lojas", wb.sheetnames)

            ws_resumo = wb["Resumo Executivo"]
            self.assertIn("RELATÓRIO CONSOLIDADO", str(ws_resumo['A1'].value))
            self.assertIn("INDICADORES DE CLIENTES", str(ws_resumo['A4'].value))

            ws_detalhe = wb["Clientes e Lojas"]
            self.assertEqual(ws_detalhe['A1'].value, "Servidor")
            self.assertEqual(ws_detalhe['B1'].value, "Alias (Cliente)")




    def test_paths(self):
        base = '/opt/infobrasil'
        self.assertEqual(self.security.validar_caminho_banco(base + '/cliente/dados.fdb', base),
                         base + '/cliente/dados.fdb')
        for path in (None, '/tmp/dados.fdb', base + '2/dados.fdb', base + '/../dados.fdb',
                     base + '/x/../../dados.fdb', base + '/dados.txt', base + '/x\ndados.fdb'):
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.security.validar_caminho_banco(path, base)

    def test_bootstrap_does_not_promote_or_reactivate_existing_account(self):
        with closing(self.bancos.get_db_connection()) as conn, conn:
            conn.execute('INSERT INTO usuarios (nome, email, senha_hash, eh_master, ativo) VALUES (?, ?, ?, 0, 0)',
                         ('Existente', 'existing@example.invalid', 'unused'))
        with patch.dict(os.environ, {'ADMIN_MASTER_EMAIL': 'existing@example.invalid',
                                     'ADMIN_MASTER_PASSWORD': self.password}):
            self.bancos.init_db_sistema()
        with closing(self.bancos.get_db_connection()) as conn:
            user = conn.execute('SELECT eh_master, ativo FROM usuarios WHERE email = ?',
                                ('existing@example.invalid',)).fetchone()
        self.assertEqual(tuple(user), (0, 0))

    def test_upload_quotes_registered_path(self):
        destination = '/opt/infobrasil/$(touch unwanted)/dados.fdb'
        ssh = MagicMock()
        ssh.open_sftp.return_value.stat.side_effect = FileNotFoundError
        with patch.dict(self.bancos.SERVIDORES, {'test': {'ip': 'localhost'}}), \
                patch.object(self.bancos, 'caminho_do_alias_no_conf', return_value=destination), \
                patch.object(self.bancos, 'conectar_ssh', return_value=ssh):
            response = self.client.post('/admin/upload_banco', data={
                'csrf_token': self.token, 'servidor': 'test', 'alias': 'x',
                'senha_confirmacao': self.password,
                'arquivo_fdb': (io.BytesIO(b'test'), 'dados.fdb'),
            })
        self.assertEqual(response.status_code, 302)
        command = ssh.exec_command.call_args.args[0]
        self.assertEqual(shlex.split(command), [
            'mkdir', '-p', '--', '/opt/infobrasil/$(touch unwanted)',
            '&&', 'chmod', '775', '--', '/opt/infobrasil/$(touch unwanted)',
        ])

    def test_upload_rejects_changed_destination_before_ssh(self):
        with patch.dict(self.bancos.SERVIDORES, {'test': {}}), \
                patch.object(self.bancos, 'caminho_do_alias_no_conf', return_value='/opt/infobrasil/x/dados.fdb'), \
                patch.object(self.bancos, 'conectar_ssh') as ssh:
            # A configured server must be nonempty to pass the route's lookup.
            self.bancos.SERVIDORES['test'] = {'ip': 'localhost'}
            response = self.client.post('/admin/upload_banco', data={
                'csrf_token': self.token, 'servidor': 'test', 'alias': 'x',
                'senha_confirmacao': self.password,
                'caminho': '/opt/infobrasil/$(touch unwanted)/dados.fdb',
                'arquivo_fdb': (io.BytesIO(b'test'), 'dados.fdb'),
            })
            self.assertEqual(response.status_code, 302)
            self.assertIn('inv', response.location)
            ssh.assert_not_called()

    def test_ssh_rejects_unknown_hosts_and_invalid_file(self):
        import paramiko
        with patch.object(self.security, 'KNOWN_HOSTS_PATH', str(Path(self.temp.name) / 'missing')):
            client = self.security.criar_cliente_ssh()
            self.assertIsInstance(client._policy, paramiko.RejectPolicy)
            key = MagicMock()
            key.get_fingerprint.return_value = b'test fingerprint'
            with self.assertRaises(paramiko.SSHException):
                client._policy.missing_host_key(MagicMock(), 'untrusted.invalid', key)
            client.close()
        with patch('paramiko.SSHClient') as factory, patch('os.path.isfile', return_value=True):
            factory.return_value.load_host_keys.side_effect = ValueError('invalid key file')
            with self.assertRaises(ValueError):
                self.security.criar_cliente_ssh()

    def test_forwarded_header_does_not_bypass_rate_limit_identity(self):
        with self.app.test_request_context(headers={'X-Forwarded-For': '203.0.113.9'},
                                           environ_base={'REMOTE_ADDR': '127.0.0.1'}):
            self.assertEqual(self.security.ip_cliente(), '127.0.0.1')

    def test_listagem_de_pastas_exige_permissao(self):
        with self.client.session_transaction() as session:
            session.pop('logged_in')
        with patch.object(self.bancos, 'conectar_ssh') as ssh:
            response = self.client.get('/admin/pastas-destino?servidor=DB01')
            self.assertEqual(response.status_code, 302)
            ssh.assert_not_called()

    def test_alias_com_pasta_selecionada_e_falha_de_configuracao(self):
        for salvo in (True, False):
            with self.subTest(salvo=salvo), \
                    patch.dict(self.bancos.SERVIDORES, {'test': {'ip': 'localhost'}}), \
                    patch.object(self.bancos, 'verificar_alias_existente_global', return_value=(None, None)), \
                    patch.object(self.bancos, 'ler_databases_conf_remoto_estruturado',
                                 return_value={'ok': True, 'conteudo': '# configuracao', 'erro': None}), \
                    patch.object(self.bancos, 'conectar_ssh'), \
                    patch.object(self.bancos, 'adicionar_banco', return_value='/opt/infobrasil/cliente/filial.fdb') as adicionar, \
                    patch.object(self.bancos, 'salvar_databases_conf_remoto', return_value=salvo) as salvar:
                response = self.client.post('/admin/adicionar', data={
                    'csrf_token': self.token, 'servidor': 'test', 'alias': 'filial',
                    'senha_confirmacao': self.password, 'modo_destino': 'existente',
                    'pasta_destino': '/opt/infobrasil/cliente', 'nome_arquivo': 'filial.fdb',
                })
                self.assertEqual(response.status_code, 302)
                self.assertIn('sucesso=' if salvo else 'erro=', response.location)
                self.assertEqual(adicionar.call_args.args[3:6], ('existente', '/opt/infobrasil/cliente', 'filial.fdb'))
                self.assertIn('filial = /opt/infobrasil/cliente/filial.fdb', salvar.call_args.args[1])

    def test_verificacao_global_de_alias_falha_fechada(self):
        with patch.dict(self.bancos.SERVIDORES, {'DB01': {}, 'DB02': {}}, clear=True), \
                patch.object(self.bancos, 'ler_databases_conf_remoto_estruturado', side_effect=[
                    {'ok': True, 'conteudo': '# vazio', 'erro': None},
                    {'ok': False, 'conteudo': None, 'erro': 'sem conexao'},
                ]):
            self.assertEqual(
                self.bancos.verificar_alias_existente_global('novo'), (None, 'sem conexao')
            )

    def test_escrita_databases_conf_e_atomica_e_limpa_temporario_na_falha(self):
        sftp = MagicMock()
        sftp.normalize.return_value = '/srv/firebird/databases.conf.real'
        sftp.stat.return_value = MagicMock(st_mode=0o100640, st_uid=123, st_gid=456)
        def abrir(_caminho, modo):
            arquivo = MagicMock()
            arquivo.__enter__.return_value = arquivo
            if modo == 'rb':
                arquivo.read.return_value = b'conteudo atual\n'
            return arquivo
        sftp.open.side_effect = abrir
        ssh = MagicMock()
        ssh.open_sftp.return_value = sftp
        with patch.dict(self.bancos.SERVIDORES, {'DB01': {'ip': 'localhost'}}, clear=True), \
                patch.object(self.bancos, 'conectar_ssh', return_value=ssh), \
                patch.object(self.bancos, 'limpar_cache_global'):
            self.assertTrue(self.bancos.salvar_databases_conf_remoto(
                'DB01', 'alias = /opt/infobrasil/alias/dados.fdb\n'
            ))
        chamada_temp = next(c for c in sftp.open.call_args_list if c.args[1] == 'x')
        caminho_temp = chamada_temp.args[0]
        self.assertEqual(self.bancos.posixpath.dirname(caminho_temp), '/srv/firebird')
        sftp.lstat.assert_called_once_with(self.bancos.CAMINHO_DATABASES_CONF)
        sftp.normalize.assert_called_once_with(self.bancos.CAMINHO_DATABASES_CONF)
        sftp.chown.assert_called_once_with(caminho_temp, 123, 456)
        sftp.chmod.assert_called_once_with(caminho_temp, 0o640)
        sftp.posix_rename.assert_called_once_with(caminho_temp, '/srv/firebird/databases.conf.real')

        sftp.reset_mock()
        sftp.normalize.return_value = '/srv/firebird/databases.conf.real'
        sftp.stat.return_value = MagicMock(st_mode=0o100640, st_uid=123, st_gid=456)
        sftp.open.side_effect = abrir
        sftp.posix_rename.side_effect = OSError('rename falhou')
        with patch.dict(self.bancos.SERVIDORES, {'DB01': {'ip': 'localhost'}}, clear=True), \
                patch.object(self.bancos, 'conectar_ssh', return_value=ssh):
            self.assertFalse(self.bancos.salvar_databases_conf_remoto(
                'DB01', 'alias = /opt/infobrasil/alias/dados.fdb\n'
            ))
        sftp.remove.assert_called_once()

    def test_escrita_databases_conf_detecta_cas_e_usa_fallback_se_chown_for_negado(self):
        sftp = MagicMock()
        sftp.normalize.return_value = '/real/databases.conf'
        sftp.stat.return_value = MagicMock(st_mode=0o100600, st_uid=10, st_gid=20)
        leituras = iter((b'original', b'alterado por outro processo'))
        def abrir(_caminho, modo):
            arquivo = MagicMock()
            arquivo.__enter__.return_value = arquivo
            if modo == 'rb':
                arquivo.read.side_effect = lambda: next(leituras)
            return arquivo
        sftp.open.side_effect = abrir
        ssh = MagicMock()
        ssh.open_sftp.return_value = sftp
        hash_original = self.bancos.hashlib.sha256(b'original').hexdigest()
        with patch.dict(self.bancos.SERVIDORES, {'DB01': {'ip': 'localhost'}}, clear=True), \
                patch.object(self.bancos, 'conectar_ssh', return_value=ssh):
            self.assertFalse(self.bancos.salvar_databases_conf_remoto(
                'DB01', 'novo', hash_original
            ))
        sftp.posix_rename.assert_not_called()
        sftp.remove.assert_called_once()

        sftp = MagicMock()
        destino = '/real/databases.conf'
        arquivos = {destino: b'original'}
        sftp.normalize.return_value = destino
        sftp.stat.return_value = MagicMock(st_mode=0o100600, st_uid=10, st_gid=20)
        def abrir_com_estado(caminho, modo):
            arquivo = MagicMock()
            arquivo.__enter__.return_value = arquivo
            if modo == 'rb':
                arquivo.read.side_effect = lambda: arquivos[caminho]
            elif modo in {'wb', 'x'}:
                arquivo.write.side_effect = lambda dados: arquivos.__setitem__(caminho, dados)
            return arquivo
        sftp.open.side_effect = abrir_com_estado
        sftp.chown.side_effect = OSError('chown negado')
        ssh = MagicMock()
        ssh.open_sftp.return_value = sftp
        with patch.dict(self.bancos.SERVIDORES, {'DB01': {'ip': 'localhost'}}, clear=True), \
                patch.object(self.bancos, 'conectar_ssh', return_value=ssh), \
                patch.object(self.bancos, 'limpar_cache_global'):
            self.assertTrue(self.bancos.salvar_databases_conf_remoto('DB01', 'novo', hash_original))
        sftp.posix_rename.assert_not_called()
        sftp.remove.assert_called_once()
        self.assertEqual(arquivos[destino], b'novo')

    def test_admin_inativar_nao_anuncia_sucesso_em_falha_ou_alias_ausente(self):
        for leitura, alias, salvar in (
            ({'ok': False, 'conteudo': None, 'erro': 'falha'}, 'alias', True),
            ({'ok': True, 'conteudo': 'outro = /opt/infobrasil/outro/dados.fdb\n', 'erro': None}, 'alias', True),
            ({'ok': True, 'conteudo': 'alias = /opt/infobrasil/alias/dados.fdb\n', 'erro': None}, 'alias', False),
        ):
            with self.subTest(leitura=leitura, salvar=salvar), \
                    patch.dict(self.bancos.SERVIDORES, {'DB01': {}}, clear=True), \
                    patch.object(self.bancos, 'ler_databases_conf_remoto_estruturado', return_value=leitura), \
                    patch.object(self.bancos, 'salvar_databases_conf_remoto', return_value=salvar):
                resposta = self.client.post('/admin/inativar', data={
                    'csrf_token': self.token, 'servidor': 'DB01', 'alias': alias,
                    'senha_confirmacao': self.password,
                })
            self.assertIn('erro=', resposta.location)
            self.assertNotIn('sucesso=', resposta.location)

    def test_admin_salvar_raw_valida_leitura_conteudo_e_escrita(self):
        hash_atual = 'a' * 64
        casos = (
            ({'ok': False, 'conteudo': None, 'erro': 'falha'}, 'alias = /opt/x.fdb', True),
            ({'ok': True, 'conteudo': '# atual', 'erro': None, 'hash': hash_atual}, 'invalido\x00', True),
            ({'ok': True, 'conteudo': '# atual', 'erro': None, 'hash': hash_atual},
             'alias = /opt/infobrasil/alias/dados.fdb', False),
        )
        for leitura, conteudo, salvo in casos:
            with self.subTest(leitura=leitura, salvo=salvo), \
                    patch.dict(self.bancos.SERVIDORES, {'DB01': {}}, clear=True), \
                    patch.object(self.bancos, 'ler_databases_conf_remoto_estruturado', return_value=leitura), \
                    patch.object(self.bancos, 'salvar_databases_conf_remoto', return_value=salvo):
                resposta = self.client.post('/admin/salvar_raw', data={
                    'csrf_token': self.token, 'servidor': 'DB01', 'conteudo_raw': conteudo,
                    'senha_confirmacao': self.password, 'hash_original': hash_atual.upper(),
                })
            self.assertIn('erro=', resposta.location)
            self.assertNotIn('sucesso=', resposta.location)

        bloco_firebird = '''cliente = /opt/infobrasil/cliente/dados.fdb
{
    RemoteAccess = false
}
'''
        self.assertEqual(
            self.bancos.validar_conteudo_databases_conf(bloco_firebird), (True, None)
        )
        self.assertFalse(self.bancos.validar_conteudo_databases_conf(
            '# Não foi possível ler databases.conf em DB01.'
        )[0])

    def test_editor_raw_preserva_hash_do_get_e_rejeita_edicao_obsoleta(self):
        hash_get = '1' * 64
        leitura_get = {'ok': True, 'conteudo': '# versao H0', 'erro': None, 'hash': hash_get}
        with patch.dict(self.bancos.SERVIDORES, {'DB01': {'rotulo': 'DB01'}}, clear=True), \
                patch.object(self.bancos, 'ler_databases_conf_remoto_estruturado', return_value=leitura_get), \
                patch.object(self.bancos, 'obter_dados_servidor_linux', return_value=([], 0, [])):
            pagina = self.client.get('/admin?servidor=DB01&sucesso=ok').get_data(as_text=True)
        self.assertIn(f'name="hash_original" value="{hash_get}"', pagina)
        self.assertIn('# versao H0', pagina)

        leitura_post = {'ok': True, 'conteudo': '# versao H1', 'erro': None, 'hash': '2' * 64}
        with patch.dict(self.bancos.SERVIDORES, {'DB01': {}}, clear=True), \
                patch.object(self.bancos, 'ler_databases_conf_remoto_estruturado', return_value=leitura_post), \
                patch.object(self.bancos, 'salvar_databases_conf_remoto') as salvar:
            resposta = self.client.post('/admin/salvar_raw', data={
                'csrf_token': self.token, 'servidor': 'DB01', 'conteudo_raw': '# minha edicao',
                'senha_confirmacao': self.password, 'hash_original': hash_get,
            })
        self.assertIn('Conflito', resposta.location)
        salvar.assert_not_called()

    def test_editor_raw_repassa_exatamente_hash_get_time_normalizado(self):
        hash_get_maiusculo = 'ABCDEF' * 10 + 'ABCD'
        self.assertEqual(len(hash_get_maiusculo), 64)
        leitura = {
            'ok': True, 'conteudo': '# atual', 'erro': None,
            'hash': hash_get_maiusculo.lower(),
        }
        with patch.dict(self.bancos.SERVIDORES, {'DB01': {}}, clear=True), \
                patch.object(self.bancos, 'ler_databases_conf_remoto_estruturado', return_value=leitura), \
                patch.object(self.bancos, 'salvar_databases_conf_remoto', return_value=True) as salvar:
            resposta = self.client.post('/admin/salvar_raw', data={
                'csrf_token': self.token, 'servidor': 'DB01', 'conteudo_raw': '# novo',
                'senha_confirmacao': self.password, 'hash_original': hash_get_maiusculo,
            })
        self.assertIn('sucesso=', resposta.location)
        salvar.assert_called_once_with('DB01', '# novo', hash_get_maiusculo.lower())

        for invalido in ('', 'a' * 63, 'g' * 64, 'a' * 65):
            with self.subTest(hash=invalido), \
                    patch.dict(self.bancos.SERVIDORES, {'DB01': {}}, clear=True), \
                    patch.object(self.bancos, 'ler_databases_conf_remoto_estruturado') as ler:
                resposta = self.client.post('/admin/salvar_raw', data={
                    'csrf_token': self.token, 'servidor': 'DB01', 'conteudo_raw': '# novo',
                    'senha_confirmacao': self.password, 'hash_original': invalido,
                })
            self.assertIn('erro=', resposta.location)
            ler.assert_not_called()

    def test_admin_adicionar_aborta_se_servidor_global_estiver_ilegivel(self):
        with patch.dict(self.bancos.SERVIDORES, {'DB01': {}}, clear=True), \
                patch.object(self.bancos, 'verificar_alias_existente_global',
                             return_value=(None, 'DB02 indisponivel')), \
                patch.object(self.bancos, 'conectar_ssh') as conectar:
            resposta = self.client.post('/admin/adicionar', data={
                'csrf_token': self.token, 'servidor': 'DB01', 'alias': 'novo',
                'senha_confirmacao': self.password,
            })
        self.assertIn('erro=', resposta.location)
        conectar.assert_not_called()

    def test_rota_de_perfil_legada_exige_senha_atual_e_politica(self):
        dados = {'csrf_token': self.token, 'nova_senha': 'curta',
                 'confirmar_nova_senha': 'curta', 'senha_atual': self.password}
        self.client.post('/admin/perfil', data=dados)
        with self.client.session_transaction() as sessao:
            self.assertTrue(any('mínimo' in mensagem for _, mensagem in sessao.get('_flashes', [])))
            sessao.pop('_flashes', None)
        dados.update(nova_senha='nova-senha-segura', confirmar_nova_senha='nova-senha-segura',
                     senha_atual='incorreta')
        self.client.post('/admin/perfil', data=dados)
        with self.client.session_transaction() as sessao:
            self.assertTrue(any('Senha atual incorreta' in mensagem for _, mensagem in sessao.get('_flashes', [])))

    def test_api_historico_filtra_paginar_e_rejeita_parametros_invalidos(self):
        with closing(sqlite3.connect(self.bancos.DB_HISTORICO)) as conn, conn:
            conn.execute('DELETE FROM historico_servidores')
            conn.executemany(
                'INSERT INTO historico_servidores (data, servidor, total_bytes, qtd_bancos) VALUES (?, ?, ?, ?)',
                [('2026-01-01', 'DB01', 1, 1), ('2026-01-02', 'DB01', 2, 2),
                 ('2026-01-02', 'DB02', 3, 3)],
            )
        with patch.dict(self.bancos.SERVIDORES, {'DB01': {}, 'DB02': {}}, clear=True):
            resposta = self.client.get('/api/historico?servidor=DB01&data_inicio=2026-01-01&limite=1')
            self.assertEqual(resposta.status_code, 200)
            self.assertIsInstance(resposta.get_json(), list)
            self.assertEqual(resposta.get_json()[0]['servidor'], 'DB01')
            self.assertEqual(resposta.headers['X-Total-Count'], '2')
            self.assertEqual(resposta.headers['X-Limit'], '1')
            self.assertIn('rel="next"', resposta.headers['Link'])
            self.assertEqual(self.client.get('/api/historico?servidor=desconhecido').status_code, 400)
            self.assertEqual(self.client.get('/api/historico?limite=1001').status_code, 400)
            self.assertEqual(self.client.get('/api/historico?offset=10000001').status_code, 400)
            self.assertEqual(self.client.get('/api/historico?offset=999999999999999999999999').status_code, 400)
            self.assertEqual(self.client.get('/api/historico?data_inicio=ontem').status_code, 400)

    def test_historico_rejeita_servidor_desconhecido_e_excesso(self):
        with patch.dict(self.bancos.SERVIDORES, {'DB01': {}}, clear=True):
            self.assertEqual(self.client.get('/historico?servidores=desconhecido').status_code, 400)
        servidores = {f'DB{i}': {} for i in range(51)}
        with patch.dict(self.bancos.SERVIDORES, servidores, clear=True):
            query = '&'.join(f'servidores=DB{i}' for i in range(51))
            self.assertEqual(self.client.get('/historico?' + query).status_code, 400)

    def test_secret_key_curta_e_bootstrap_fraco_sao_recusados(self):
        app = Flask(__name__)
        with patch.dict(os.environ, {'SECRET_KEY': 'curta'}), self.assertRaises(RuntimeError):
            self.security.aplicar_config_flask(app)
        with patch.dict(os.environ, {
            'ADMIN_MASTER_EMAIL': 'novo-master@example.invalid',
            'ADMIN_MASTER_PASSWORD': 'curta',
        }), self.assertRaises(RuntimeError):
            self.bancos.init_db_sistema()

    def test_bootstrap_fraco_nao_bloqueia_master_ja_existente(self):
        with closing(self.bancos.get_db_connection()) as conn:
            email = conn.execute('SELECT email FROM usuarios WHERE id = ?', (self.user_id,)).fetchone()[0]
        with patch.dict(os.environ, {
            'ADMIN_MASTER_EMAIL': email,
            'ADMIN_MASTER_PASSWORD': 'curta',
        }):
            self.bancos.init_db_sistema()

    def test_refresh_publico_repetido_e_coalescido(self):
        self.bancos.ULTIMO_REFRESH.clear()
        with patch.object(self.bancos.time, 'monotonic', side_effect=[100, 101, 120]), \
                self.app.test_request_context('/?atualizar=1'):
            self.assertTrue(self.bancos.solicitar_refresh('dados'))
            self.assertFalse(self.bancos.solicitar_refresh('dados'))
            self.assertTrue(self.bancos.solicitar_refresh('dados'))

        self.bancos.ULTIMO_REFRESH.clear()
        with patch.dict(self.bancos.SERVIDORES, {}, clear=True), \
                patch.object(self.bancos, 'limpar_cache_global') as limpar, \
                patch.object(self.bancos, 'obter_metricas_servidores', return_value=[]), \
                patch.object(self.bancos, 'buscar_em_todos_servidores', return_value=([], 0, [])), \
                patch.object(self.bancos, 'obter_status_backups_ftp', return_value={'erro': 'indisponível'}), \
                patch.object(self.bancos.time, 'monotonic', side_effect=[200, 201]):
            self.client.get('/todos?atualizar=1')
            self.client.get('/todos?atualizar=1')
        limpar.assert_called_once_with()

    def test_cache_retorna_copias_e_nao_vaza_detalhe_ssh(self):
        self.bancos.limpar_cache_global()
        self.bancos.CACHE_DADOS['bancos_por_servidor']['DB01'] = {
            'dados': [{'alias': 'db', 'eh_inativo': False}], 'bytes': 1,
            'orfaos': [], 'orfaos_coletados': False,
            'timestamp': self.bancos.time.time(), 'orfaos_timestamp': 0,
        }
        primeira, _, _ = self.bancos.obter_dados_servidor_linux('DB01', {})
        primeira[0]['alias'] = 'mutado'
        segunda, _, _ = self.bancos.obter_dados_servidor_linux('DB01', {})
        self.assertEqual(segunda[0]['alias'], 'db')

        self.bancos.CACHE_DADOS['bancos_por_servidor']['DB01']['dados'].append(
            {'alias': 'outro', 'eh_inativo': False}
        )
        deepcopy_real = self.bancos.copy.deepcopy
        with patch.object(self.bancos.copy, 'deepcopy', wraps=deepcopy_real) as copiar:
            filtrados, _, _ = self.bancos._obter_resultado_cache_servidor(
                'DB01', 'db', False, False, False
            )
        self.assertEqual([b['alias'] for b in filtrados], ['db'])
        listas_copiadas = [c.args[0] for c in copiar.call_args_list if isinstance(c.args[0], list)]
        self.assertTrue(listas_copiadas)
        self.assertTrue(all(len(lista) == 1 for lista in listas_copiadas))

        with patch.object(self.bancos, 'conectar_ssh', side_effect=OSError('segredo-remoto')):
            dados, _, _ = self.bancos.obter_dados_servidor_linux(
                'DB02', {'ip': '10.0.0.1', 'porta_fb': 3050}, forcar_atualizacao=True
            )
        self.assertNotIn('segredo-remoto', dados[0]['erro'])

    def test_email_cname_destinatario_e_nome_sem_master(self):
        from email import message_from_string
        with patch.object(self.bancos.smtplib, 'SMTP') as smtp, \
                patch.object(self.bancos, 'SMTP_USER', 'test@example.invalid'):
            ok, _ = self.bancos.enviar_solicitacao_cname('Loja teste', 'loja', 'Nome Sobrenome (Master)')
        self.assertTrue(ok)
        argumentos = smtp.return_value.sendmail.call_args.args
        self.assertIn('atendimento@nossatelecom.com.br', argumentos[1])
        mensagem = message_from_string(argumentos[2])
        corpo = mensagem.get_payload(0).get_payload(decode=True).decode('utf-8')
        self.assertIn('Nome Sobrenome', corpo)
        self.assertNotIn('Master', corpo)

    def test_horarios_publicos_somente_leitura(self):
        client = self.app.test_client()
        response = client.get('/horarios')
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(b'action="/horarios/salvar_funcionario"', response.data)
        self.assertNotIn(b'action="/horarios/registrar_troca"', response.data)
        self.assertNotIn(b'action="/horarios/gerar_sugestao_sabado"', response.data)
        self.assertEqual(client.get('/horarios/editar_funcionario/1').status_code, 302)
        with client.session_transaction() as session:
            token = session['_csrf_token']
        for path in ('salvar_funcionario', 'registrar_troca', 'gerar_sugestao_sabado'):
            self.assertEqual(client.post('/horarios/' + path, data={'csrf_token': token}).status_code, 302)

    def test_cadastro_e_edicao_de_estagio_e_sabado_nenhum(self):
        with closing(self.bancos.get_db_connection()) as conn:
            cargo = conn.execute("SELECT id FROM cargos WHERE nome = 'Suporte Técnico'").fetchone()[0]
            jornada = conn.execute("SELECT id FROM jornadas WHERE tipo = 'Semana' AND manha_inicio = '08:00' AND manha_fim = '12:00' AND tarde_inicio = ''").fetchone()[0]
        dados = dict(csrf_token=self.token, nome='Estagiário Teste', prioridade='P1', cargo_id=cargo,
                     jornada_id=jornada, equipe_sabado='Estágio', tipo_sabado='nenhum', ativo='1')
        self.assertEqual(self.client.post('/horarios/salvar_funcionario', data=dados).status_code, 302)
        with closing(self.bancos.get_db_connection()) as conn:
            pessoa = conn.execute('SELECT * FROM funcionarios WHERE nome = ?', (dados['nome'],)).fetchone()
        self.assertEqual(pessoa['nao_trabalha_sabado'], 1)
        self.assertEqual(pessoa['equipe_sabado'], 'Estágio')
        pagina = self.client.get(f"/horarios/editar_funcionario/{pessoa['id']}")
        self.assertEqual(pagina.status_code, 200)
        self.assertIn('value="Estágio" selected'.encode(), pagina.data)
        self.assertIn(b'value="nenhum" selected', pagina.data)
        dados.update(id=pessoa['id'], equipe_sabado='Sem Equipe')
        self.assertEqual(self.client.post('/horarios/salvar_funcionario', data=dados).status_code, 302)
        with closing(self.bancos.get_db_connection()) as conn:
            self.assertEqual(conn.execute('SELECT equipe_sabado FROM funcionarios WHERE id = ?', (pessoa['id'],)).fetchone()[0], 'Sem Equipe')
        resposta = self.client.post('/horarios/adicionar_item_escala', data=dict(
            csrf_token=self.token, data_sabado='2026-09-19', funcionario_id=pessoa['id'], horario='08:00 - 12:00'))
        self.assertEqual(resposta.status_code, 400)
        cobertura = self.horarios.calcular_cobertura_diaria('2026-09-14')
        self.assertIn(dados['nome'], [a['nome'] for a in next(c for c in cobertura if c['faixa'].startswith('08:00'))['atendentes']])
        self.assertNotIn(dados['nome'], [a['nome'] for a in next(c for c in cobertura if c['faixa'].startswith('12:00'))['atendentes']])

    def test_troca_atualiza_cobertura_e_historico_da_data(self):
        with closing(self.bancos.get_db_connection()) as conn, conn:
            jornada_a = conn.execute("INSERT INTO jornadas (descricao, tipo, manha_inicio, manha_fim) VALUES ('Manhã teste', 'Semana', '08:00', '12:00')").lastrowid
            jornada_b = conn.execute("INSERT INTO jornadas (descricao, tipo, manha_inicio, manha_fim) VALUES ('Tarde teste', 'Semana', '13:00', '17:00')").lastrowid
            a = conn.execute("INSERT INTO funcionarios (nome, jornada_id, ativo) VALUES ('Pessoa Troca A', ?, 1)", (jornada_a,)).lastrowid
            b = conn.execute("INSERT INTO funcionarios (nome, jornada_id, ativo) VALUES ('Pessoa Troca B', ?, 1)", (jornada_b,)).lastrowid
        response = self.client.post('/horarios/registrar_troca', data=dict(
            csrf_token=self.token, data_sabado='2026-09-14', substituido_id=a, substituto_id=b, motivo='Troca de horário teste'))
        self.assertEqual(response.status_code, 302)
        cobertura = self.horarios.calcular_cobertura_diaria('2026-09-14')
        nomes = [a['nome'] for a in next(c for c in cobertura if c['faixa'].startswith('08:00'))['atendentes']]
        self.assertIn('Pessoa Troca B', nomes)
        self.assertNotIn('Pessoa Troca A', nomes)
        pagina = self.client.get('/horarios?data_trocas=2026-09-14&data_cobertura=2026-09-14')
        self.assertEqual(pagina.status_code, 200)
        self.assertIn('Troca de horário teste'.encode(), pagina.data)
        with closing(self.bancos.get_db_connection()) as conn:
            self.assertEqual(conn.execute('SELECT jornada_id FROM funcionarios WHERE id = ?', (a,)).fetchone()[0], jornada_a)

    def test_sabado_5x2_ajustes_cobertura_e_retorno(self):
        import escala_trabalho
        import escalas
        import sabado_5x2
        estado = escala_trabalho.estado_padrao()
        nomes = [f"Teste cinco dois {i}" for i in range(5)]
        estado["equipes"]["amarela"]["membros"] = nomes
        data = "2027-01-02"
        url = "/horarios?data_filtro_sabado=" + data

        def enviar(acao, **campos):
            return self.client.post("/horarios/modelo_sabado", data=dict(
                csrf_token=self.token, data=data, acao=acao, **campos))

        with patch.object(escala_trabalho, "ler_estado", return_value=estado), closing(self.horarios.get_db()) as conn:
            ids = [conn.execute("INSERT INTO funcionarios(nome) VALUES (?)", (n,)).lastrowid for n in nomes]
            conn.commit()
            try:
                pagina = self.client.get(url).text
                self.assertIn("Ajustar jornadas e almoços", pagina)
                self.assertIn("17:30", pagina)
                cinco = sabado_5x2.montar(conn, data)["turnos"]
                self.assertEqual(list(cinco.values()), ["cedo_11", "11", "12", "12", "13"])
                self.assertEqual(cinco[str(ids[0])], "cedo_11")
                self.assertEqual(sabado_5x2.intervalos({"turnos": cinco}, ids[0]),
                                 [("07:30", "11:00"), ("13:00", "17:30")])
                conn.execute("INSERT INTO ausencias(funcionario_id,motivo,data_inicio,data_fim) VALUES (?,?,?,?)",
                             (ids[0], "Férias", data, data))
                quatro = sabado_5x2.montar(conn, data)["turnos"]
                self.assertNotIn(str(ids[0]), quatro)
                self.assertEqual(list(quatro.values()), ["cedo_11", "12", "12", "13"])
                conn.rollback()
                self.assertIn("Time Amarela", pagina)
                self.assertIn("pagina-equipe-amarela", pagina)
                estado["sabados"][data] = "verde"
                self.assertIn("pagina-equipe-verde", self.client.get(url).text)
                del estado["sabados"][data]
                self.assertNotIn("Montar Escala do Sábado", pagina)
                self.assertEqual(self.client.post("/horarios/modelo_sabado").status_code, 400)
                campos = {f"turno_{fid}": "11" for fid in ids}
                self.assertIn("exatamente uma pessoa", self.client.get(enviar("salvar", **campos).location).text)
                campos[f"turno_{ids[1]}"] = "cedo_12"
                campos[f"turno_{ids[0]}"] = "13"
                self.assertEqual(enviar("salvar", **campos).status_code, 302)
                cobertura = {r[0]: r[3] for r in escalas.intervalos_cobertura(conn, data)}
                self.assertEqual(cobertura[ids[1]], [("07:30", "12:00"), ("14:00", "17:30")])
                self.assertEqual(cobertura[ids[0]], [("08:00", "13:00"), ("15:00", "18:00")])
                escalas.aplicar_troca(conn, data, ids[0], ids[1], "Trocar manhã", self.user_id)
                conn.commit()
                self.assertEqual(sabado_5x2.montar(conn, data)["turnos"][str(ids[0])], "cedo_12")
                enviar("4h")
                self.assertIn("Montar Escala do Sábado", self.client.get(url).text)
                conn.execute("""INSERT INTO escala_sabado(data_sabado,cor_equipe,funcionario_id,horario)
                    VALUES (?, 'Verde', ?, '09:00 - 13:00')""", (data, ids[0]))
                conn.commit()
                enviar("5x2")
                self.assertTrue(sabado_5x2.montar(conn, data)["ajustado"])
                enviar("geral_4h")
                self.assertIsNone(sabado_5x2.montar(conn, data))
                self.assertEqual(conn.execute("SELECT horario FROM escala_sabado WHERE data_sabado=?", (data,)).fetchone()[0], "09:00 - 13:00")
                enviar("geral_5x2")
                self.assertTrue(sabado_5x2.montar(conn, data)["ajustado"])
                enviar("restaurar")
                self.assertFalse(sabado_5x2.montar(conn, data)["ajustado"])
                estado["sabados"][data] = "nenhuma"
                self.assertFalse(sabado_5x2.montar(conn, data)["turnos"])
            finally:
                conn.execute("DELETE FROM trocas_sabado WHERE data_sabado=? AND funcionario_substituido_id=?", (data, ids[0]))
                conn.execute("DELETE FROM modelo_sabado WHERE chave IN (?, 'geral')", (data,))
                conn.execute("DELETE FROM escala_sabado WHERE data_sabado=? AND funcionario_id=?", (data, ids[0]))
                conn.executemany("DELETE FROM funcionarios WHERE id=?", [(fid,) for fid in ids])
                conn.commit()


    def test_nenhum_nao_entra_na_geracao_de_sabado(self):
        with closing(self.bancos.get_db_connection()) as conn, conn:
            pessoa = conn.execute("INSERT INTO funcionarios (nome, equipe_sabado, ativo, nao_trabalha_sabado) VALUES ('Não escalar teste', 'Amarela', 1, 1)").lastrowid
        response = self.client.post('/horarios/gerar_sugestao_sabado', data=dict(csrf_token=self.token, data_sabado='2026-10-03'))
        self.assertEqual(response.status_code, 302)
        with closing(self.bancos.get_db_connection()) as conn:
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM escala_sabado WHERE funcionario_id = ?', (pessoa,)).fetchone()[0], 0)

    def test_geracao_preserva_escala_com_troca_aplicada(self):
        with closing(self.bancos.get_db_connection()) as conn, conn:
            pessoa = conn.execute("INSERT INTO funcionarios (nome, ativo) VALUES ('Preservar escala', 1)").lastrowid
            escala = conn.execute("INSERT INTO escala_sabado (data_sabado, cor_equipe, funcionario_id, horario) VALUES ('2026-10-10', 'Verde', ?, '14:00 - 18:00')", (pessoa,)).lastrowid
            conn.execute("INSERT INTO trocas_sabado (data_sabado, aplicada, detalhes) VALUES ('2026-10-10', 1, 'Ajuste anterior')")
        response = self.client.post('/horarios/gerar_sugestao_sabado', data=dict(csrf_token=self.token, data_sabado='2026-10-10'))
        self.assertEqual(response.status_code, 302)
        with closing(self.bancos.get_db_connection()) as conn:
            self.assertEqual(conn.execute('SELECT horario FROM escala_sabado WHERE id = ?', (escala,)).fetchone()[0], '14:00 - 18:00')

    def test_paginas_de_consulta_publicas_sem_edicao(self):
        from html.parser import HTMLParser
        class Controles(HTMLParser):
            def __init__(self):
                super().__init__()
                self.tags = []
            def handle_starttag(self, tag, attrs):
                self.tags.append((tag, dict(attrs)))
        banco = dict(alias='cliente-teste', servidor='DB01', porta='3050', arquivo_existe=True,
                     tamanho_bytes=1024, tamanho_str='1 KB', cname_string='dbteste.example.invalid:3050/cliente',
                     status_inatividade={'status': 'normal'}, timestamp=1, data_criacao='01/09/2026', lojas=[])
        status = dict(erro=None, clientes=[], total_ok=0, total_erro=0, total_atrasado=0, ultima_atualizacao=None)
        client = self.app.test_client()
        with ExitStack() as stack:
            stack.enter_context(patch.dict(self.bancos.SERVIDORES, {'DB01': dict(rotulo='DB01', senha='segredo-nao-publicar')}))
            stack.enter_context(patch.object(self.bancos, 'obter_metricas_servidores', return_value=[]))
            stack.enter_context(patch.object(self.bancos, 'obter_dados_servidor_linux', return_value=([banco], 1024, [])))
            stack.enter_context(patch.object(self.bancos, 'buscar_em_todos_servidores', return_value=([banco], 1024, [])))
            stack.enter_context(patch.object(self.bancos, 'obter_status_backups_ftp', return_value=status))
            for path in ('/', '/servidor/DB01', '/todos', '/todos?filtro=sem_lojas', '/inativos',
                         '/orfaos', '/historico', '/backups-ftp', '/api/historico'):
                with self.subTest(path=path):
                    response = client.get(path)
                    self.assertEqual(response.status_code, 200)
                    self.assertNotIn(b'segredo-nao-publicar', response.data)
                    if path != '/api/historico':
                        self.assertIsNone(_submenu(_menu_unico(self, response.get_data(as_text=True)), 'Gerenciar'))
                    controles = Controles()
                    controles.feed(response.get_data(as_text=True))
                    self.assertFalse(any(tag == 'form' and attrs.get('method', '').upper() == 'POST'
                                         for tag, attrs in controles.tags))
                    self.assertFalse(any('editarCname' in attrs.get('onclick', '')
                                         for _, attrs in controles.tags))
            response = client.get('/')
            self.assertIn(b'data-assinatura=', response.data)
            self.assertIn(b'Clientes sem lojas cadastradas', response.data)

    def test_administracao_protegida_mesmo_com_token_csrf_publico(self):
        client = self.app.test_client()
        client.get('/horarios')
        with client.session_transaction() as session:
            token = session['_csrf_token']
        for path in ('/admin', '/admin/importar-lojas', '/admin/importar-lojas/modelo',
                     '/admin/atualizar-lojas-info', '/admin/atualizar-lojas-info/modelo', '/admin/pastas-destino'):
            with self.subTest(path=path):
                response = client.get(path)
                self.assertEqual(response.status_code, 302)
                self.assertIn('/admin/login', response.location)
        for path in ('/admin/cliente-loja/salvar', '/admin/cliente-loja/excluir', '/admin/cname/salvar',
                     '/admin/usuarios/permissoes', '/admin/solicitar-cname'):
            with self.subTest(path=path):
                self.assertEqual(client.post(path, json={}, headers={'X-CSRF-Token': token}).status_code, 401)
        self.assertEqual(client.get('/api/lojas/buscar-alias?fantasia=teste').status_code, 401)

    def test_cname_publico_exige_assinatura_e_nao_abre_conexao_tcp(self):
        client = self.app.test_client()
        host = 'dbteste.example.invalid:3050/cliente'
        with self.app.app_context():
            assinatura = self.bancos.assinatura_cname(host)
        with patch.object(self.bancos.socket, 'gethostbyname', return_value='192.0.2.1') as dns, \
                patch.object(self.bancos.socket, 'create_connection') as tcp, \
                patch.object(self.security, 'RATE_LIMIT_API_POR_MINUTO', 0):
            for invalida in ('', 'inválida', assinatura + 'x'):
                self.assertEqual(client.get('/api/cname/testar', query_string=dict(host=host, assinatura=invalida)).status_code, 400)
            dns.assert_not_called()
            response = client.get('/api/cname/testar', query_string=dict(host=host, assinatura=assinatura))
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json.get('ativo'), True)
            self.assertIn('cached', response.json)
            tcp.assert_not_called()
        self.assertIn('if (response.status === 429)', self.bancos.HTML_LAYOUT)
        self.assertIn('Nova tentativa em ${espera}s', self.bancos.HTML_LAYOUT)

    def test_exclusao_ausencia_e_auditoria(self):
        with closing(self.horarios.get_db()) as conn, conn:
            funcionario_id = conn.execute("INSERT INTO funcionarios (nome, ativo) VALUES ('Funcionario Ausencia Teste', 1)").lastrowid
            ausencia_id = conn.execute(
                "INSERT INTO ausencias (funcionario_id, motivo, data_inicio, data_fim) VALUES (?, 'Férias Teste', '2026-10-01', '2026-10-30')",
                (funcionario_id,)
            ).lastrowid

        # Excluir a ausência deve retornar 302 (sucesso) e NUNCA 500 (TypeError de tupla)
        response = self.client.post(f'/horarios/excluir_ausencia/{ausencia_id}', data={'csrf_token': self.token})
        self.assertEqual(response.status_code, 302)

        with closing(self.horarios.get_db()) as conn:
            removido = conn.execute("SELECT 1 FROM ausencias WHERE id = ?", (ausencia_id,)).fetchone()
            self.assertIsNone(removido)

        with closing(self.horarios.get_db()) as conn, conn:
            conn.execute("DELETE FROM funcionarios WHERE id = ?", (funcionario_id,))

    def test_salvar_ausencia_validacoes(self):
        with closing(self.horarios.get_db()) as conn, conn:
            funcionario_id = conn.execute("INSERT INTO funcionarios (nome, ativo) VALUES ('Funcionario Valida Teste', 1)").lastrowid

        # Data início > Data fim deve falhar validação e não inserir
        resp = self.client.post('/horarios/salvar_ausencia', data={
            'csrf_token': self.token,
            'funcionario_id': funcionario_id,
            'motivo': 'Férias Inválidas',
            'data_inicio': '2026-10-30',
            'data_fim': '2026-10-01',
        }, follow_redirects=True)
        self.assertIn('A data de início não pode ser posterior à data de término.', resp.text)

        # Cadastro válido deve funcionar perfeitamente
        resp_ok = self.client.post('/horarios/salvar_ausencia', data={
            'csrf_token': self.token,
            'funcionario_id': funcionario_id,
            'motivo': 'Férias Corretas',
            'data_inicio': '2026-10-01',
            'data_fim': '2026-10-30',
        })
        self.assertEqual(resp_ok.status_code, 302)

        with closing(self.horarios.get_db()) as conn, conn:
            cadastrado = conn.execute("SELECT id FROM ausencias WHERE funcionario_id = ? AND motivo = 'Férias Corretas'", (funcionario_id,)).fetchone()
            self.assertIsNotNone(cadastrado)
            conn.execute("DELETE FROM ausencias WHERE funcionario_id = ?", (funcionario_id,))
            conn.execute("DELETE FROM funcionarios WHERE id = ?", (funcionario_id,))

    def test_ausencia_lancamento_coletivo_atomico(self):
        with closing(self.horarios.get_db()) as conn, conn:
            ids = [conn.execute("INSERT INTO funcionarios (nome, ativo) VALUES (?, 1)", (f'Coletivo {n}',)).lastrowid for n in range(3)]
        base = {'csrf_token': self.token, 'motivo': 'Implantação Externa', 'data_inicio': '2026-11-02', 'data_fim': '2026-11-04'}
        try:
            # Vários funcionários (com um repetido) num único lançamento: uma ausência por pessoa.
            resp = self.client.post('/horarios/salvar_ausencia', data={**base, 'funcionario_id': [str(ids[0]), str(ids[1]), str(ids[0])]})
            self.assertEqual(resp.status_code, 302)
            with closing(self.horarios.get_db()) as conn:
                linhas = conn.execute("SELECT funcionario_id FROM ausencias WHERE motivo = 'Implantação Externa' ORDER BY funcionario_id").fetchall()
            self.assertEqual([l[0] for l in linhas], sorted(ids[:2]))

            # Um id inexistente cancela o lançamento inteiro (nenhuma linha nova).
            resp = self.client.post('/horarios/salvar_ausencia', data={**base, 'motivo': 'Atomico', 'funcionario_id': [str(ids[2]), '999999']})
            self.assertEqual(resp.status_code, 302)
            with closing(self.horarios.get_db()) as conn:
                self.assertIsNone(conn.execute("SELECT 1 FROM ausencias WHERE motivo = 'Atomico'").fetchone())

            # Nenhum funcionário marcado: recusa.
            resp = self.client.post('/horarios/salvar_ausencia', data={**base, 'motivo': 'Vazio'}, follow_redirects=True)
            self.assertIn('Preencha todos os campos obrigatórios', resp.text)

            # Edição continua aceitando um único funcionário e recusa vários.
            with closing(self.horarios.get_db()) as conn:
                aus_id = conn.execute("SELECT id FROM ausencias WHERE funcionario_id = ? AND motivo = 'Implantação Externa'", (ids[0],)).fetchone()[0]
            resp = self.client.post('/horarios/salvar_ausencia', data={**base, 'id': aus_id, 'motivo': 'Editada', 'funcionario_id': [str(ids[0]), str(ids[1])]}, follow_redirects=True)
            self.assertIn('apenas um funcionário', resp.text)
            resp = self.client.post('/horarios/salvar_ausencia', data={**base, 'id': aus_id, 'motivo': 'Editada', 'funcionario_id': str(ids[2])})
            self.assertEqual(resp.status_code, 302)
            with closing(self.horarios.get_db()) as conn:
                self.assertEqual(tuple(conn.execute("SELECT funcionario_id, motivo FROM ausencias WHERE id = ?", (aus_id,)).fetchone()), (ids[2], 'Editada'))
        finally:
            with closing(self.horarios.get_db()) as conn, conn:
                conn.executemany("DELETE FROM ausencias WHERE funcionario_id = ?", [(i,) for i in ids])
                conn.executemany("DELETE FROM funcionarios WHERE id = ?", [(i,) for i in ids])

    def test_horarios_cadastro_em_pagina_propria_e_selecao_multipla(self):
        with closing(self.horarios.get_db()) as conn, conn:
            fid = conn.execute("INSERT INTO funcionarios (nome, ativo) VALUES ('Selecao Multipla', 1)").lastrowid
        try:
            pagina = self.client.get('/horarios').text
            self.assertIn('href="/horarios/novo_funcionario"', pagina)
            self.assertNotIn('form-funcionario', pagina)
            self.assertIn(f'<input type="checkbox" name="funcionario_id" value="{fid}">', pagina)
            self.assertIn('data-selecao-ausentes', pagina)
            self.assertIn('faixa-pagina', pagina)

            novo = self.client.get('/horarios/novo_funcionario')
            self.assertEqual(novo.status_code, 200)
            self.assertIn('action="/horarios/salvar_funcionario"', novo.text)
            self.assertIn('Cadastrar funcionário', novo.text)
            self.assertIn('name="id" value=""', novo.text)

            edicao = self.client.get(f'/horarios/editar_funcionario/{fid}').text
            self.assertIn('Salvar alterações', edicao)
            self.assertIn(f'name="id" value="{fid}"', edicao)

            visitante = self.app.test_client().get('/horarios/novo_funcionario')
            self.assertEqual(visitante.status_code, 302)
            self.assertIn('/admin/login', visitante.headers['Location'])
        finally:
            with closing(self.horarios.get_db()) as conn, conn:
                conn.execute("DELETE FROM funcionarios WHERE id = ?", (fid,))

    def test_largura_padrao_das_paginas_com_menu(self):
        raiz = Path(__file__).resolve().parent.parent
        ui = (raiz / 'static' / 'ui.css').read_text(encoding='utf-8')
        self.assertIn('--largura-pagina: 1440px', ui)
        self.assertIn('--recuo-pagina:', ui)
        for css in ('agentes.css', 'escala.css'):
            self.assertIn('var(--recuo-pagina', (raiz / 'static' / css).read_text(encoding='utf-8'), css)
        for tpl in ('certificados.html', 'cnpj.html'):
            texto = (raiz / 'templates' / tpl).read_text(encoding='utf-8')
            self.assertNotRegex(texto, r'max-width: 1(280|400)px', tpl)
        # Cache busting: todas as páginas que versionam ui.css apontam para a versão nova.
        for arquivo in ['bancos.py', 'horarios.py', *[f'templates/{t}' for t in ('agentes.html', 'certificados.html', 'cnpj.html', 'editar_evento.html', 'editar_funcionario.html', 'escala.html')]]:
            texto = (raiz / arquivo).read_text(encoding='utf-8')
            self.assertNotRegex(texto, r"ui\.css(\?v=|', v=')menu-20261023-1", arquivo)

    def test_exclusao_cargo_e_jornada_com_vinculo(self):
        with closing(self.horarios.get_db()) as conn, conn:
            cargo_id = conn.execute("INSERT INTO cargos (nome) VALUES ('Cargo Vinculado Teste')").lastrowid
            jornada_id = conn.execute(
                "INSERT INTO jornadas (descricao, tipo, manha_inicio, manha_fim) VALUES ('Jornada Vinculada Teste', 'Semana', '08:00', '12:00')"
            ).lastrowid
            func_id = conn.execute(
                "INSERT INTO funcionarios (nome, cargo_id, jornada_id, ativo) VALUES ('Func Teste Vinculo', ?, ?, 1)",
                (cargo_id, jornada_id)
            ).lastrowid

        # Tentativa de excluir cargo vinculado deve ser recusada
        resp_cargo = self.client.post(f'/horarios/excluir_cargo/{cargo_id}', data={'csrf_token': self.token}, follow_redirects=True)
        self.assertIn('Não é possível excluir este cargo', resp_cargo.text)

        # Tentativa de excluir jornada vinculada deve ser recusada
        resp_jornada = self.client.post(f'/horarios/excluir_jornada/{jornada_id}', data={'csrf_token': self.token}, follow_redirects=True)
        self.assertIn('Não é possível excluir esta jornada', resp_jornada.text)

        # Desvincula o funcionário
        with closing(self.horarios.get_db()) as conn, conn:
            conn.execute("DELETE FROM funcionarios WHERE id = ?", (func_id,))

        # Agora a exclusão do cargo e da jornada deve ter sucesso (302)
        self.assertEqual(self.client.post(f'/horarios/excluir_cargo/{cargo_id}', data={'csrf_token': self.token}).status_code, 302)
        self.assertEqual(self.client.post(f'/horarios/excluir_jornada/{jornada_id}', data={'csrf_token': self.token}).status_code, 302)

    def test_exclusao_escala_sabado(self):
        with closing(self.horarios.get_db()) as conn, conn:
            func_id = conn.execute("INSERT INTO funcionarios (nome, ativo) VALUES ('Func Escala Teste', 1)").lastrowid
            escala_id = conn.execute(
                "INSERT INTO escala_sabado (data_sabado, cor_equipe, funcionario_id, horario) VALUES ('2026-10-10', 'Verde', ?, '08:00 - 12:00')",
                (func_id,)
            ).lastrowid

        # Excluir item de escala deve retornar 302 e remover
        response = self.client.post(f'/horarios/excluir_escala_sabado/{escala_id}', data={'csrf_token': self.token})
        self.assertEqual(response.status_code, 302)

        with closing(self.horarios.get_db()) as conn, conn:
            item = conn.execute("SELECT 1 FROM escala_sabado WHERE id = ?", (escala_id,)).fetchone()
            self.assertIsNone(item)
            conn.execute("DELETE FROM funcionarios WHERE id = ?", (func_id,))

    def test_atualizar_lojas_info_fluxo_completo(self):
        # 1. Download de modelo
        resp_modelo = self.client.get('/admin/atualizar-lojas-info/modelo')
        self.assertEqual(resp_modelo.status_code, 200)
        self.assertIn('application/vnd.openxmlformats', resp_modelo.content_type)

        # 2. GET na tela
        resp_get = self.client.get('/admin/atualizar-lojas-info')
        self.assertEqual(resp_get.status_code, 200)
        self.assertIn('Atualizar CodInfo e Situação', resp_get.text)

        # 3. Prepara uma loja de teste no banco
        with closing(self.bancos.get_db_connection()) as conn, conn:
            conn.execute("DELETE FROM clientes_lojas WHERE alias = 'teste_upd_alias'")
            loja_id = conn.execute(
                "INSERT INTO clientes_lojas (alias, loj_codigo, loj_fantasia, loj_nome, loj_cnpj, cod_info, cli_situacao) "
                "VALUES ('teste_upd_alias', '1', 'Fantasia Teste', 'Razao Teste', '99887766000155', '', '')"
            ).lastrowid

        try:
            # 4. Gera planilha em memória com openpyxl
            import openpyxl
            from io import BytesIO
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.append(['CODINFO', 'CNPJ', 'Situação'])
            # Testa com CNPJ formatado com pontos e barras
            ws.append(['999', '99.887.766/0001-55', 'A'])
            buf = BytesIO()
            wb.save(buf)
            buf.seek(0)

            # 5. POST com o arquivo
            data = {
                'csrf_token': self.token,
                'arquivo': (buf, 'teste_atualizacao.xlsx')
            }
            resp_post = self.client.post(
                '/admin/atualizar-lojas-info',
                data=data,
                content_type='multipart/form-data'
            )
            self.assertEqual(resp_post.status_code, 200)
            self.assertIn('Atualização concluída com sucesso', resp_post.text)

            # 6. Verifica no banco se os campos foram atualizados
            with closing(self.bancos.get_db_connection()) as conn:
                loja = conn.execute("SELECT cod_info, cli_situacao FROM clientes_lojas WHERE id = ?", (loja_id,)).fetchone()
                self.assertIsNotNone(loja)
                self.assertEqual(loja['cod_info'], '999')
                self.assertEqual(loja['cli_situacao'], 'A')
        finally:
            with closing(self.bancos.get_db_connection()) as conn, conn:
                conn.execute("DELETE FROM clientes_lojas WHERE alias = 'teste_upd_alias'")

    def test_coluna_ignorar_lojas_apenas_para_editores(self):
        # Cria banco falso e loja
        loja_mock = [{
            'alias': 'teste_alias_ign',
            'caminho': '/dados/banco.fdb',
            'tamanho_bytes': 1000,
            'tamanho_str': '1.0 KB',
            'data_str': '15/10/2026',
            'data_criacao': '15/10/2026',
            'arquivo_existe': True,
            'cname_string': '',
            'status_inatividade': {'status': 'ok'},
            'lojas': [{
                'id': 9999,
                'cod_info': '123',
                'loj_codigo': '1',
                'loj_fantasia': 'Loja Teste',
                'loj_nome': 'Razao Teste',
                'loj_cnpj': '00000000000191',
                'cli_situacao': 'A',
                'ignorar_incompleto': 0
            }]
        }]

        # 1. Usuário anônimo / sem permissão: NÃO deve ver a coluna Ignorar
        anonimo = self.app.test_client()
        with patch.object(self.bancos, 'obter_dados_servidor_linux', return_value=(loja_mock, 0, [])):
            with patch.dict(self.bancos.SERVIDORES, {'DB01': {'host': '127.0.0.1', 'user': 'u', 'port': 22, 'db_path': '/d'}}):
                resp_anonimo = anonimo.get('/servidor/DB01')
                self.assertEqual(resp_anonimo.status_code, 200)
                self.assertNotIn('Ignorar?', resp_anonimo.text)
                self.assertNotIn('col-ignorar', resp_anonimo.text)

        # 2. Usuário Master (self.client): DEVE ver a coluna Ignorar
        with patch.object(self.bancos, 'obter_dados_servidor_linux', return_value=(loja_mock, 0, [])):
            with patch.dict(self.bancos.SERVIDORES, {'DB01': {'host': '127.0.0.1', 'user': 'u', 'port': 22, 'db_path': '/d'}}):
                resp_master = self.client.get('/servidor/DB01')
                self.assertEqual(resp_master.status_code, 200)
                self.assertIn('Ignorar?', resp_master.text)
                self.assertIn('col-ignorar', resp_master.text)

    def test_rotas_config_api_infobrasil(self):
        # 1. Requisição não autenticada deve retornar 401
        anonimo = self.app.test_client()
        anonimo.get('/admin/login')
        with anonimo.session_transaction() as s:
            anon_token = s['_csrf_token']
        for rota in ['/admin/config-api', '/admin/config-api/testar', '/admin/config-api/sincronizar']:
            resp = anonimo.post(rota, json={}, headers={'X-CSRF-Token': anon_token})
            self.assertEqual(resp.status_code, 401, f"Falha na rota {rota} sem login")

        # 2. Usuário autenticado sem perfil Master deve retornar 403
        with closing(self.bancos.get_db_connection()) as conn, conn:
            user_regular_id = conn.execute(
                'INSERT INTO usuarios (nome, email, senha_hash, eh_master, ativo, perm_gestao_bancos) VALUES (?, ?, ?, 0, 1, 1)',
                ('Regular', 'regular_api@example.invalid', generate_password_hash(self.password)),
            ).lastrowid

        usuario_regular = self.app.test_client()
        usuario_regular.get('/admin/login')
        with usuario_regular.session_transaction() as s:
            reg_token = s['_csrf_token']
            s.update(logged_in=True, user_id=user_regular_id, eh_master=False, perm_gestao_bancos=1)

        try:
            for rota in ['/admin/config-api', '/admin/config-api/testar', '/admin/config-api/sincronizar']:
                resp = usuario_regular.post(rota, json={}, headers={'X-CSRF-Token': reg_token})
                self.assertEqual(resp.status_code, 403, f"Falha na rota {rota} com usuário regular")

            # Verifica também que no painel admin do usuário regular o card da API NÃO é renderizado
            with patch.dict(self.bancos.SERVIDORES, {'DB01': {'host': '127.0.0.1'}}):
                with patch.object(self.bancos, 'obter_dados_servidor_linux', return_value=([], 0, [])):
                    with patch.object(self.bancos, 'ler_databases_conf_remoto_estruturado', return_value={'ok': True, 'conteudo': ''}):
                        resp_admin_reg = usuario_regular.get('/admin')
                        self.assertEqual(resp_admin_reg.status_code, 200)
                        self.assertNotIn('admin-api-card', resp_admin_reg.text)
        finally:
            with closing(self.bancos.get_db_connection()) as conn, conn:
                conn.execute('DELETE FROM usuarios WHERE id = ?', (user_regular_id,))

        # 3. Usuário Master (self.client): Acesso e operações autorizadas
        with patch.dict(self.bancos.SERVIDORES, {'DB01': {'host': '127.0.0.1'}}):
            with patch.object(self.bancos, 'obter_dados_servidor_linux', return_value=([], 0, [])):
                with patch.object(self.bancos, 'ler_databases_conf_remoto_estruturado', return_value={'ok': True, 'conteudo': ''}):
                    resp_admin_master = self.client.get('/admin')
                    self.assertEqual(resp_admin_master.status_code, 200)
                    self.assertIn('admin-api-card', resp_admin_master.text)
                    self.assertIn('api_url', resp_admin_master.text)
                    self.assertIn('api_usuario', resp_admin_master.text)
                    self.assertIn('api_senha', resp_admin_master.text)

        # Teste de gravação de config no .env
        with patch('bancos.salvar_variaveis_env', return_value=(True, 'Salvo')):
            resp_save = self.client.post(
                '/admin/config-api',
                json={'url': 'https://api.teste.com', 'usuario': 'usr_teste', 'senha': 'pwd_teste'},
                headers={'X-CSRF-Token': self.token}
            )
            self.assertEqual(resp_save.status_code, 200)
            self.assertTrue(resp_save.get_json()['sucesso'])

        # Teste de validação de dados obrigatórios
        resp_invalid = self.client.post(
            '/admin/config-api',
            json={'url': '', 'usuario': '', 'senha': ''},
            headers={'X-CSRF-Token': self.token}
        )
        self.assertEqual(resp_invalid.status_code, 400)

        # Teste de comunicação (mock testar_conexao_api)
        with patch('bancos.testar_conexao_api', return_value={'sucesso': True, 'mensagem': 'Conectado com sucesso'}):
            resp_test = self.client.post(
                '/admin/config-api/testar',
                json={'url': 'https://api.teste.com', 'usuario': 'usr', 'senha': 'pwd'},
                headers={'X-CSRF-Token': self.token}
            )
            self.assertEqual(resp_test.status_code, 200)
            self.assertTrue(resp_test.get_json()['sucesso'])

        # Teste de sincronização (mock sincronizar_lojas_com_api)
        with patch('bancos.sincronizar_lojas_com_api', return_value={'sucesso': True, 'atualizados': 12, 'total_api': 100, 'mensagem': '12 atualizados'}):
            resp_sync = self.client.post(
                '/admin/config-api/sincronizar',
                json={},
                headers={'X-CSRF-Token': self.token}
            )
            self.assertEqual(resp_sync.status_code, 200)
            self.assertTrue(resp_sync.get_json()['sucesso'])
            self.assertEqual(resp_sync.get_json()['atualizados'], 12)

    def test_busca_cnpj_com_e_sem_caracteres(self):
        from bancos import _banco_bate_busca
        banco = {'alias': 'cliente1'}
        lojas = {
            'cliente1': [
                {
                    'loj_codigo': '1',
                    'loj_fantasia': 'LOJA MATRIZ',
                    'loj_nome': 'EMPRESA MATRIZ LTDA',
                    'loj_cnpj': '09524393000189',
                    'cod_info': '1265',
                    'cli_situacao': 'A'
                }
            ]
        }
        # Busca com pontuação completa (caracteres)
        self.assertTrue(_banco_bate_busca(banco, '09.524.393/0001-89', lojas))
        # Busca somente números
        self.assertTrue(_banco_bate_busca(banco, '09524393000189', lojas))
        # Busca raiz com pontuação
        self.assertTrue(_banco_bate_busca(banco, '09.524.393', lojas))
        # Busca filial com traço
        self.assertTrue(_banco_bate_busca(banco, '0001-89', lojas))
        # Busca com texto e acento
        self.assertTrue(_banco_bate_busca(banco, 'matriz', lojas))
        # Termo inexistente
        self.assertFalse(_banco_bate_busca(banco, '99.999.999/9999-99', lojas))

    def test_sobreaviso_domingo_tef_fluxo_completo(self):
        # 1. Cadastra funcionário com participa_sobreaviso_domingo = 1
        with closing(self.bancos.get_db_connection()) as conn:
            cargo = conn.execute("SELECT id FROM cargos LIMIT 1").fetchone()[0]
            jornada = conn.execute("SELECT id FROM jornadas WHERE tipo = 'Semana' LIMIT 1").fetchone()[0]

        dados = dict(
            csrf_token=self.token,
            nome='Especialista TEF',
            prioridade='P1',
            cargo_id=cargo,
            jornada_id=jornada,
            equipe_sabado='Verde',
            tipo_sabado='rodizio',
            ativo='1',
            participa_sobreaviso_domingo='1'
        )
        res = self.client.post('/horarios/salvar_funcionario', data=dados)
        self.assertEqual(res.status_code, 302)

        with closing(self.bancos.get_db_connection()) as conn:
            func = conn.execute("SELECT id, participa_sobreaviso_domingo FROM funcionarios WHERE nome = ?", (dados['nome'],)).fetchone()
        self.assertIsNotNone(func)
        self.assertEqual(func['participa_sobreaviso_domingo'], 1)

        # 2. Verifica exibição na página /horarios
        pagina = self.client.get('/horarios')
        self.assertEqual(pagina.status_code, 200)
        self.assertIn('📱 Sim (TEF)'.encode('utf-8'), pagina.data)
        self.assertIn('secao-escala-domingo'.encode('utf-8'), pagina.data)

        # 3. Gera rodízio automático a partir de um domingo
        domingo = '2026-10-18'
        res_gerar = self.client.post('/horarios/gerar_sugestao_domingo', data=dict(
            csrf_token=self.token,
            data_inicio_gerar=domingo,
            qtd_domingos='2'
        ))
        self.assertEqual(res_gerar.status_code, 302)

        with closing(self.bancos.get_db_connection()) as conn:
            escalas = conn.execute("SELECT id, data_domingo, funcionario_id FROM escala_domingo ORDER BY data_domingo").fetchall()
        self.assertEqual(len(escalas), 2)
        self.assertEqual(escalas[0]['data_domingo'], '2026-10-18')
        self.assertEqual(escalas[0]['funcionario_id'], func['id'])
        self.assertEqual(escalas[1]['data_domingo'], '2026-10-25')

        # 4. Inserção / ajuste manual em domingo específico
        res_manual = self.client.post('/horarios/adicionar_item_escala_domingo', data=dict(
            csrf_token=self.token,
            data_domingo='2026-11-01',
            funcionario_id=func['id'],
            observacao='Sobreaviso TEF Especial'
        ))
        self.assertEqual(res_manual.status_code, 302)
        with closing(self.bancos.get_db_connection()) as conn:
            manual = conn.execute("SELECT id, observacao FROM escala_domingo WHERE data_domingo = '2026-11-01'").fetchone()
        self.assertIsNotNone(manual)
        self.assertEqual(manual['observacao'], 'Sobreaviso TEF Especial')

        # 5. Exclusão de item de domingo
        res_del = self.client.post(f"/horarios/excluir_escala_domingo/{manual['id']}", data=dict(
            csrf_token=self.token
        ))
        self.assertEqual(res_del.status_code, 302)
        with closing(self.bancos.get_db_connection()) as conn:
            deletado = conn.execute("SELECT 1 FROM escala_domingo WHERE id = ?", (manual['id'],)).fetchone()
        self.assertIsNone(deletado)

        # 6. Teste de filtros por período e passados
        res_filtro = self.client.get('/horarios?data_inicio_domingo=2026-10-01&data_fim_domingo=2026-10-31#secao-escala-domingo')
        self.assertEqual(res_filtro.status_code, 200)
        self.assertIn('2026-10-18'.encode('utf-8'), res_filtro.data)

    def test_horarios_ordem_secoes_e_ocultacao_inativos_para_usuario_final(self):
        # Inserir um funcionário inativo
        nome_inativo = "Funcionario Inativo Teste Spec"
        with closing(self.bancos.get_db_connection()) as conn, conn:
            conn.execute("""
                INSERT INTO funcionarios (nome, prioridade, equipe_sabado, ativo, nao_trabalha_sabado)
                VALUES (?, 'P1', 'Amarela', 0, 0)
            """, (nome_inativo,))

        # Usuário final (não master)
        client_final = self.app.test_client()
        resp_final = client_final.get('/horarios')
        self.assertEqual(resp_final.status_code, 200)
        html_final = resp_final.get_data(as_text=True)

        # Verificar ordem das seções
        pos_sabados = html_final.find('id="secao-escala-sabado"')
        pos_cobertura = html_final.find('id="secao-cobertura"')
        pos_domingos = html_final.find('id="secao-escala-domingo"')
        pos_ausencias = html_final.find('id="secao-ausencias"')
        pos_eventos = html_final.find('id="secao-eventos"')
        pos_equipe = html_final.find('id="secao-equipe"')
        pos_trocas = html_final.find('id="secao-trocas"')

        self.assertTrue(0 <= pos_sabados < pos_cobertura < pos_domingos < pos_ausencias < pos_eventos < pos_equipe < pos_trocas)

        # Não deve mostrar o funcionário inativo para usuário final
        self.assertNotIn(nome_inativo, html_final)

        # Usuário Master deve ver o funcionário inativo
        resp_master = self.client.get('/horarios')
        self.assertEqual(resp_master.status_code, 200)
        html_master = resp_master.get_data(as_text=True)
        pos_cargos = html_master.find('id="secao-cargos-jornadas"')
        self.assertTrue(pos_trocas < pos_cargos)
        self.assertIn(nome_inativo, html_master)
        self.assertIn('INATIVO', html_master)

    def test_destino_redirect_seguro_e_prevencao_open_redirect(self):
        from seguranca import destino_redirect_seguro
        # Caminhos relativos válidos
        self.assertEqual(destino_redirect_seguro('/admin'), '/admin')
        self.assertEqual(destino_redirect_seguro('/horarios?data=2026-10-25#secao-ausencias'), '/horarios?data=2026-10-25#secao-ausencias')

        # Tentativas de Open Redirect
        self.assertEqual(destino_redirect_seguro('https://evil.com'), '/admin')
        self.assertEqual(destino_redirect_seguro('http://evil.com'), '/admin')
        self.assertEqual(destino_redirect_seguro('//evil.com'), '/admin')
        self.assertEqual(destino_redirect_seguro('/\\evil.com'), '/admin')
        self.assertEqual(destino_redirect_seguro('/http:evil.com'), '/admin')
        self.assertEqual(destino_redirect_seguro('\\evil.com'), '/admin')
        self.assertEqual(destino_redirect_seguro(None), '/admin')
        self.assertEqual(destino_redirect_seguro(''), '/admin')

        # Contexto de requisição com Referer malicioso em salvar_ausencia
        with self.app.test_request_context('/horarios/salvar_ausencia', headers={'Host': 'localhost:5000'}):
            self.assertEqual(destino_redirect_seguro('https://evil.com/phish', '/horarios#secao-ausencias'), '/horarios#secao-ausencias')
            # Referer interno no mesmo host
            self.assertEqual(
                destino_redirect_seguro('http://localhost:5000/horarios?filtro=1#secao-ausencias', '/horarios#secao-ausencias'),
                '/horarios?filtro=1#secao-ausencias'
            )

    def test_salvar_ausencia_rejeita_open_redirect_no_referrer(self):
        # Envia salvar_ausencia com dados inválidos e Header Referer apontando para site externo malicioso
        res = self.client.post(
            '/horarios/salvar_ausencia',
            data=dict(csrf_token=self.token),
            headers={'Referer': 'https://evil.com/ataque'}
        )
        self.assertEqual(res.status_code, 302)
        # Deve redirecionar para a página interna e nunca para evil.com
        self.assertNotIn('evil.com', res.headers.get('Location', ''))
        self.assertTrue(res.headers.get('Location', '').startswith('/horarios') or res.headers.get('Location', '').startswith('http://localhost/horarios'))



    # --- TESTES DE EXPORTAÇÃO EXCEL DE AUSÊNCIAS (/horarios/exportar_ausencias) ---

    @staticmethod
    def _mapear_colunas_ausencias(ws):
        header = [str(c.value or '').strip().lower() for c in ws[1]]
        col_data = next(i for i, h in enumerate(header) if 'data' in h)
        col_func = next(i for i, h in enumerate(header) if any(k in h for k in ('func', 'téc', 'tec', 'pessoa', 'nome')))
        col_motivo = next(i for i, h in enumerate(header) if 'motivo' in h)
        col_horario = next(i for i, h in enumerate(header) if 'hor' in h)
        return col_data, col_func, col_motivo, col_horario

    @staticmethod
    def _data_iso(valor):
        if isinstance(valor, (datetime, date)):
            return valor.strftime('%Y-%m-%d')
        s = str(valor or '').strip()
        if '/' in s:
            partes = s.split('/')
            if len(partes) == 3:
                return f"{partes[2]}-{partes[1].zfill(2)}-{partes[0].zfill(2)}"
        return s

    def test_exportar_ausencias_permissoes_e_autenticacao(self):
        # 1. Anônimo: negado/redirect para login (302 ou 401)
        visitante = self.app.test_client()
        resp_anon = visitante.get('/horarios/exportar_ausencias')
        self.assertIn(resp_anon.status_code, (302, 401))
        if resp_anon.status_code == 302:
            self.assertIn('/admin/login', resp_anon.headers.get('Location', ''))

        # 2. Usuário autenticado SEM perm_horarios e NÃO master: 403 Forbidden
        with closing(self.bancos.get_db_connection()) as conn, conn:
            uid_sem_perm = conn.execute(
                'INSERT INTO usuarios (nome, email, senha_hash, eh_master, ativo, perm_horarios) VALUES (?, ?, ?, 0, 1, 0)',
                ('Sem Permissao', 'semperm_exp@example.invalid', generate_password_hash(self.password))
            ).lastrowid
            uid_com_perm = conn.execute(
                'INSERT INTO usuarios (nome, email, senha_hash, eh_master, ativo, perm_horarios) VALUES (?, ?, ?, 0, 1, 1)',
                ('Com Permissao', 'comperm_exp@example.invalid', generate_password_hash(self.password))
            ).lastrowid
        try:
            client_sem_perm = self.app.test_client()
            with client_sem_perm.session_transaction() as sess:
                sess.update(logged_in=True, user_id=uid_sem_perm, eh_master=False)
            resp_sem_perm = client_sem_perm.get('/horarios/exportar_ausencias')
            self.assertEqual(resp_sem_perm.status_code, 403)

            # 3. Usuário autenticado COM perm_horarios: 200 OK
            client_com_perm = self.app.test_client()
            with client_com_perm.session_transaction() as sess:
                sess.update(logged_in=True, user_id=uid_com_perm, eh_master=False)
            resp_com_perm = client_com_perm.get('/horarios/exportar_ausencias')
            self.assertEqual(resp_com_perm.status_code, 200)

            # 4. Usuário Master (self.client): 200 OK
            resp_master = self.client.get('/horarios/exportar_ausencias')
            self.assertEqual(resp_master.status_code, 200)
        finally:
            with closing(self.bancos.get_db_connection()) as conn, conn:
                conn.execute('DELETE FROM usuarios WHERE id IN (?, ?)', (uid_sem_perm, uid_com_perm))

    def test_exportar_ausencias_excel_mime_e_anexo(self):
        resp = self.client.get('/horarios/exportar_ausencias')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.content_type, 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        disp = resp.headers.get('Content-Disposition', '')
        self.assertIn('attachment;', disp)
        self.assertIn('.xlsx', disp)
        hoje_ymd = date.today().strftime('%Y%m%d')
        self.assertIn(f'ausencias_dia_a_dia_{hoje_ymd}.xlsx', disp)

    def test_exportar_ausencias_3_dias_inclusivos_e_horarios_parcial_e_dia_inteiro(self):
        import openpyxl
        with closing(self.horarios.get_db()) as conn, conn:
            f_id = conn.execute("INSERT INTO funcionarios (nome, ativo) VALUES ('Tecnico Expansao Teste', 1)").lastrowid
            # Ausência 1: 3 dias inclusivos com horário parcial (08:00 às 12:00)
            conn.execute(
                "INSERT INTO ausencias (funcionario_id, motivo, data_inicio, data_fim, hora_inicio, hora_fim) "
                "VALUES (?, 'Treinamento Parcial', '2030-06-03', '2030-06-05', '08:00', '12:00')",
                (f_id,)
            )
            # Ausência 2: 1 dia sem horário (Dia Inteiro)
            conn.execute(
                "INSERT INTO ausencias (funcionario_id, motivo, data_inicio, data_fim, hora_inicio, hora_fim) "
                "VALUES (?, 'Folga Total', '2030-06-06', '2030-06-06', '', '')",
                (f_id,)
            )
        try:
            resp = self.client.get('/horarios/exportar_ausencias?ausencia_inicio=2030-06-03&ausencia_fim=2030-06-06')
            self.assertEqual(resp.status_code, 200)
            wb = openpyxl.load_workbook(io.BytesIO(resp.data))
            ws = wb.active
            col_data, col_func, col_motivo, col_horario = self._mapear_colunas_ausencias(ws)

            linhas = [
                row for row in ws.iter_rows(min_row=2)
                if row[col_func].value == 'Tecnico Expansao Teste'
            ]

            # Deve conter exatamente 4 linhas (3 dias inclusivos + 1 dia)
            self.assertEqual(len(linhas), 4, f"Esperado 4 linhas diárias, obteve {len(linhas)}")

            # 3 dias inclusivos parciais (08:00 - 12:00)
            linhas_parciais = [r for r in linhas if r[col_motivo].value == 'Treinamento Parcial']
            self.assertEqual(len(linhas_parciais), 3)
            datas_parciais = [self._data_iso(r[col_data].value) for r in linhas_parciais]
            self.assertEqual(datas_parciais, ['2030-06-03', '2030-06-04', '2030-06-05'])
            for r in linhas_parciais:
                self.assertEqual(str(r[col_horario].value).strip(), '08:00 - 12:00')

            # 1 dia completo: Dia Inteiro
            linhas_totais = [r for r in linhas if r[col_motivo].value == 'Folga Total']
            self.assertEqual(len(linhas_totais), 1)
            self.assertEqual(self._data_iso(linhas_totais[0][col_data].value), '2030-06-06')
            self.assertEqual(str(linhas_totais[0][col_horario].value).strip(), 'Dia Inteiro')
        finally:
            with closing(self.horarios.get_db()) as conn, conn:
                conn.execute("DELETE FROM ausencias WHERE funcionario_id = ?", (f_id,))
                conn.execute("DELETE FROM funcionarios WHERE id = ?", (f_id,))

    def test_exportar_ausencias_recorte_intervalo_filtro_e_motivo_exato(self):
        import openpyxl
        with closing(self.horarios.get_db()) as conn, conn:
            f_id = conn.execute("INSERT INTO funcionarios (nome, ativo) VALUES ('Tecnico Recorte Teste', 1)").lastrowid
            # Ausência de 10 dias (01/07 a 10/07) com Motivo A
            conn.execute(
                "INSERT INTO ausencias (funcionario_id, motivo, data_inicio, data_fim) "
                "VALUES (?, 'Motivo A', '2030-07-01', '2030-07-10')",
                (f_id,)
            )
            # Ausência com Motivo B no mesmo intervalo
            conn.execute(
                "INSERT INTO ausencias (funcionario_id, motivo, data_inicio, data_fim) "
                "VALUES (?, 'Motivo B', '2030-07-01', '2030-07-10')",
                (f_id,)
            )
        try:
            # Filtro com recorte de 3 dias (04/07 a 06/07) e motivo exato 'Motivo A'
            resp = self.client.get(
                '/horarios/exportar_ausencias?ausencia_inicio=2030-07-04&ausencia_fim=2030-07-06&ausencia_motivo=Motivo A'
            )
            self.assertEqual(resp.status_code, 200)
            wb = openpyxl.load_workbook(io.BytesIO(resp.data))
            ws = wb.active
            col_data, col_func, col_motivo, _ = self._mapear_colunas_ausencias(ws)

            linhas = [
                row for row in ws.iter_rows(min_row=2)
                if row[col_func].value == 'Tecnico Recorte Teste'
            ]
            self.assertEqual(len(linhas), 3, f"Esperado 3 dias recortados pelo filtro, obteve {len(linhas)}")

            datas_recortadas = [self._data_iso(r[col_data].value) for r in linhas]
            self.assertEqual(datas_recortadas, ['2030-07-04', '2030-07-05', '2030-07-06'])

            for r in linhas:
                self.assertEqual(r[col_motivo].value, 'Motivo A')
        finally:
            with closing(self.horarios.get_db()) as conn, conn:
                conn.execute("DELETE FROM ausencias WHERE funcionario_id = ?", (f_id,))
                conn.execute("DELETE FROM funcionarios WHERE id = ?", (f_id,))

    def test_exportar_ausencias_ordenacao_data_e_nome_crescente(self):
        import openpyxl
        with closing(self.horarios.get_db()) as conn, conn:
            f_z = conn.execute("INSERT INTO funcionarios (nome, ativo) VALUES ('Zulmira Ordenacao', 1)").lastrowid
            f_a = conn.execute("INSERT INTO funcionarios (nome, ativo) VALUES ('Ana Ordenacao', 1)").lastrowid
            # 2030-08-11: Zulmira e Ana
            conn.execute("INSERT INTO ausencias (funcionario_id, motivo, data_inicio, data_fim) VALUES (?, 'Ordem', '2030-08-11', '2030-08-11')", (f_z,))
            conn.execute("INSERT INTO ausencias (funcionario_id, motivo, data_inicio, data_fim) VALUES (?, 'Ordem', '2030-08-11', '2030-08-11')", (f_a,))
            # 2030-08-10: Zulmira (dia anterior)
            conn.execute("INSERT INTO ausencias (funcionario_id, motivo, data_inicio, data_fim) VALUES (?, 'Ordem', '2030-08-10', '2030-08-10')", (f_z,))
        try:
            resp = self.client.get('/horarios/exportar_ausencias?ausencia_inicio=2030-08-10&ausencia_fim=2030-08-11')
            self.assertEqual(resp.status_code, 200)
            wb = openpyxl.load_workbook(io.BytesIO(resp.data))
            ws = wb.active
            col_data, col_func, _, _ = self._mapear_colunas_ausencias(ws)

            linhas = [
                (self._data_iso(row[col_data].value), str(row[col_func].value))
                for row in ws.iter_rows(min_row=2)
                if 'Ordenacao' in str(row[col_func].value)
            ]
            self.assertEqual(len(linhas), 3)

            # Ordem crescente por data e depois por nome
            self.assertEqual(linhas[0], ('2030-08-10', 'Zulmira Ordenacao'))
            self.assertEqual(linhas[1], ('2030-08-11', 'Ana Ordenacao'))
            self.assertEqual(linhas[2], ('2030-08-11', 'Zulmira Ordenacao'))
        finally:
            with closing(self.horarios.get_db()) as conn, conn:
                conn.execute("DELETE FROM ausencias WHERE funcionario_id IN (?, ?)", (f_z, f_a))
                conn.execute("DELETE FROM funcionarios WHERE id IN (?, ?)", (f_z, f_a))

    def test_exportar_ausencias_datas_invalidas_retorna_400(self):
        # 1. Formato de data inválido no início
        r1 = self.client.get('/horarios/exportar_ausencias?ausencia_inicio=data-invalida')
        self.assertEqual(r1.status_code, 400)

        # 2. Formato de data inválido no fim
        r2 = self.client.get('/horarios/exportar_ausencias?ausencia_fim=2026-99-99')
        self.assertEqual(r2.status_code, 400)

        # 3. Data início posterior a data fim
        r3 = self.client.get('/horarios/exportar_ausencias?ausencia_inicio=2026-12-10&ausencia_fim=2026-12-01')
        self.assertEqual(r3.status_code, 400)

    def test_exportar_ausencias_vazio_mantem_cabecalho(self):
        import openpyxl
        resp = self.client.get(
            '/horarios/exportar_ausencias?ausencia_inicio=2099-01-01&ausencia_fim=2099-01-02&ausencia_motivo=InexistenteTotal'
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.content_type, 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        wb = openpyxl.load_workbook(io.BytesIO(resp.data))
        ws = wb.active
        self.assertGreaterEqual(ws.max_row, 1)
        cabecalho = [str(c.value).lower() for c in ws[1] if c.value is not None]
        self.assertTrue(any('data' in c for c in cabecalho), "Cabeçalho deve conter coluna de Data")
        self.assertTrue(any('motivo' in c for c in cabecalho), "Cabeçalho deve conter coluna de Motivo")
        self.assertEqual(ws.max_row, 1, "Não deve haver linhas de dados quando não há registros correspondentes")

    def test_exportar_ausencias_sem_filtros_vigentes_futuras(self):
        import openpyxl
        hoje = date.today()
        passado_inicio = (hoje - timedelta(days=20)).isoformat()
        passado_fim = (hoje - timedelta(days=10)).isoformat()
        futuro_inicio = (hoje + timedelta(days=5)).isoformat()
        futuro_fim = (hoje + timedelta(days=6)).isoformat()

        with closing(self.horarios.get_db()) as conn, conn:
            f_id = conn.execute("INSERT INTO funcionarios (nome, ativo) VALUES ('Tecnico Vigente Futuro', 1)").lastrowid
            conn.execute(
                "INSERT INTO ausencias (funcionario_id, motivo, data_inicio, data_fim) VALUES (?, 'Ausencia Passada', ?, ?)",
                (f_id, passado_inicio, passado_fim)
            )
            conn.execute(
                "INSERT INTO ausencias (funcionario_id, motivo, data_inicio, data_fim) VALUES (?, 'Ausencia Futura', ?, ?)",
                (f_id, futuro_inicio, futuro_fim)
            )
        try:
            # Sem query string: deve filtrar vigentes/futuras (igual à tela)
            resp = self.client.get('/horarios/exportar_ausencias')
            self.assertEqual(resp.status_code, 200)
            wb = openpyxl.load_workbook(io.BytesIO(resp.data))
            ws = wb.active
            _, col_func, col_motivo, _ = self._mapear_colunas_ausencias(ws)

            motivos_exportados = [
                row[col_motivo].value for row in ws.iter_rows(min_row=2)
                if row[col_func].value == 'Tecnico Vigente Futuro'
            ]
            self.assertIn('Ausencia Futura', motivos_exportados, "Ausência futura deve estar presente")
            self.assertNotIn('Ausencia Passada', motivos_exportados, "Ausência encerrada no passado não deve constar")
        finally:
            with closing(self.horarios.get_db()) as conn, conn:
                conn.execute("DELETE FROM ausencias WHERE funcionario_id = ?", (f_id,))
                conn.execute("DELETE FROM funcionarios WHERE id = ?", (f_id,))

    def test_exportar_ausencias_formula_injection_como_texto(self):
        import openpyxl
        with closing(self.horarios.get_db()) as conn, conn:
            f_id = conn.execute("INSERT INTO funcionarios (nome, ativo) VALUES ('=SUM(1,1)', 1)").lastrowid
            conn.execute(
                "INSERT INTO ausencias (funcionario_id, motivo, data_inicio, data_fim) VALUES (?, '+CMD()', '2030-05-10', '2030-05-10')",
                (f_id,)
            )
        try:
            resp = self.client.get('/horarios/exportar_ausencias?ausencia_inicio=2030-05-10&ausencia_fim=2030-05-10')
            self.assertEqual(resp.status_code, 200)
            wb = openpyxl.load_workbook(io.BytesIO(resp.data))
            ws = wb.active
            _, col_func, col_motivo, _ = self._mapear_colunas_ausencias(ws)

            linhas = [
                row for row in ws.iter_rows(min_row=2)
                if '=SUM(1,1)' in str(row[col_func].value)
            ]
            self.assertTrue(len(linhas) >= 1, "Linha com payload de fórmula deve ser exportada.")
            for row in linhas:
                self.assertNotEqual(row[col_func].data_type, 'f', "Célula de funcionário não pode ser fórmula ('f')")
                self.assertNotEqual(row[col_motivo].data_type, 'f', "Célula de motivo não pode ser fórmula ('f')")
        finally:
            with closing(self.horarios.get_db()) as conn, conn:
                conn.execute("DELETE FROM ausencias WHERE funcionario_id = ?", (f_id,))
                conn.execute("DELETE FROM funcionarios WHERE id = ?", (f_id,))

    def test_exportar_ausencias_botao_na_interface_apenas_autorizados_e_filtros_escapados(self):
        # 1. Usuário Master (autorizado): botão deve ser exibido com filtros escapados
        resp_master = self.client.get(
            '/horarios?ausencia_motivo=F%C3%A9rias&ausencia_inicio=2026-10-01&ausencia_fim=2026-10-31'
        )
        self.assertEqual(resp_master.status_code, 200)
        self.assertIn('/horarios/exportar_ausencias', resp_master.text)
        self.assertTrue(
            'ausencia_motivo=F%C3%A9rias' in resp_master.text or 'ausencia_motivo=Férias' in resp_master.text,
            "Parâmetros de filtro devem estar presentes no link de exportação"
        )
        self.assertIn('ausencia_inicio=2026-10-01', resp_master.text)

        # 2. Usuário anônimo: botão de exportação NÃO deve estar visível
        visitante = self.app.test_client()
        resp_anon = visitante.get('/horarios')
        self.assertEqual(resp_anon.status_code, 200)
        self.assertNotIn('/horarios/exportar_ausencias', resp_anon.text)

        # 3. Usuário logado SEM permissão perm_horarios e NÃO master: botão NÃO deve estar visível
        with closing(self.bancos.get_db_connection()) as conn, conn:
            uid_sem_perm = conn.execute(
                'INSERT INTO usuarios (nome, email, senha_hash, eh_master, ativo, perm_horarios) VALUES (?, ?, ?, 0, 1, 0)',
                ('Sem Permissao UI', 'semperm_ui@example.invalid', generate_password_hash(self.password))
            ).lastrowid
        try:
            client_sem_perm = self.app.test_client()
            with client_sem_perm.session_transaction() as sess:
                sess.update(logged_in=True, user_id=uid_sem_perm, eh_master=False)
            resp_sem_perm = client_sem_perm.get('/horarios')
            self.assertEqual(resp_sem_perm.status_code, 200)
            self.assertNotIn('/horarios/exportar_ausencias', resp_sem_perm.text)
        finally:
            with closing(self.bancos.get_db_connection()) as conn, conn:
                conn.execute('DELETE FROM usuarios WHERE id = ?', (uid_sem_perm,))


    def test_exportar_ausencias_regressao_data_maxima_sem_500(self):
        import openpyxl
        with closing(self.horarios.get_db()) as conn, conn:
            f_id = conn.execute("INSERT INTO funcionarios (nome, ativo) VALUES ('Tecnico Data Maxima', 1)").lastrowid
            conn.execute(
                "INSERT INTO ausencias (funcionario_id, motivo, data_inicio, data_fim) VALUES (?, 'Limite Data', '9999-12-31', '9999-12-31')",
                (f_id,)
            )
        try:
            resp = self.client.get('/horarios/exportar_ausencias?ausencia_inicio=9999-12-31&ausencia_fim=9999-12-31')
            self.assertEqual(resp.status_code, 200)
            wb = openpyxl.load_workbook(io.BytesIO(resp.data))
            ws = wb.active
            col_data, col_func, _, _ = self._mapear_colunas_ausencias(ws)
            linhas = [r for r in ws.iter_rows(min_row=2) if r[col_func].value == 'Tecnico Data Maxima']
            self.assertEqual(len(linhas), 1)
            self.assertEqual(self._data_iso(linhas[0][col_data].value), '9999-12-31')
        finally:
            with closing(self.horarios.get_db()) as conn, conn:
                conn.execute("DELETE FROM ausencias WHERE funcionario_id = ?", (f_id,))
                conn.execute("DELETE FROM funcionarios WHERE id = ?", (f_id,))

    def test_exportar_ausencias_regressao_erro_500_sem_vazar_marcador_interno(self):
        with patch.object(self.horarios, 'gerar_planilha_ausencias', side_effect=RuntimeError('marcador-interno')):
            resp = self.client.get('/horarios/exportar_ausencias')
            self.assertEqual(resp.status_code, 500)
            self.assertNotIn('marcador-interno', resp.text)
            self.assertIn('Não foi possível exportar as ausências', resp.text)

    def test_editar_item_escala_domingo_sucesso_e_auditoria(self):
        with closing(self.bancos.get_db_connection()) as conn, conn:
            f1 = conn.execute(
                "INSERT INTO funcionarios (nome, prioridade, ativo, participa_sobreaviso_domingo) VALUES (?, 'P1', 1, 1)",
                ('Tecnico TEF Alfa',),
            ).lastrowid
            f2 = conn.execute(
                "INSERT INTO funcionarios (nome, prioridade, ativo, participa_sobreaviso_domingo) VALUES (?, 'P1', 1, 1)",
                ('Tecnico TEF Beta',),
            ).lastrowid
            escala_id = conn.execute(
                "INSERT INTO escala_domingo (data_domingo, funcionario_id, horario, observacao) VALUES (?, ?, 'Sobreaviso TEF', ?)",
                ('2026-10-18', f1, 'Plantao Inicial'),
            ).lastrowid

        try:
            # 1. GET carrega formulário preenchido com dados atuais
            resp_get = self.client.get(f'/horarios/editar_item_escala_domingo/{escala_id}')
            self.assertEqual(resp_get.status_code, 200)
            self.assertIn('2026-10-18', resp_get.text)
            self.assertIn('Plantao Inicial', resp_get.text)
            self.assertIn(f'value="{f1}"', resp_get.text)
            self.assertIn('name="csrf_token"', resp_get.text)

            # 2. POST sucesso alterando data para outro domingo e funcionário
            with patch('horarios.registrar_acao_admin') as mock_admin:
                dados = dict(
                    csrf_token=self.token,
                    data_domingo='2026-10-25',
                    funcionario_id=str(f2),
                    observacao='Plantao Modificado',
                )
                resp_post = self.client.post(f'/horarios/editar_item_escala_domingo/{escala_id}', data=dados)
                self.assertEqual(resp_post.status_code, 302)
                loc = resp_post.headers.get('Location', '')
                self.assertIn('data_inicio_domingo=2026-10-25', loc)
                self.assertIn('data_fim_domingo=2026-10-25', loc)
                self.assertTrue(loc.endswith('#secao-escala-domingo'), f"URL deve terminar com #secao-escala-domingo: {loc}")

                # Checa banco: mesmo ID preservado, horario mantido, novos dados persistidos
                with closing(self.bancos.get_db_connection()) as conn:
                    row = conn.execute(
                        "SELECT id, data_domingo, funcionario_id, horario, observacao FROM escala_domingo WHERE id = ?",
                        (escala_id,),
                    ).fetchone()
                self.assertIsNotNone(row)
                self.assertEqual(row['id'], escala_id)
                self.assertEqual(row['data_domingo'], '2026-10-25')
                self.assertEqual(row['funcionario_id'], f2)
                self.assertEqual(row['horario'], 'Sobreaviso TEF')
                self.assertEqual(row['observacao'], 'Plantao Modificado')

                # Auditoria antes/depois: validação de contrato exato
                self.assertTrue(mock_admin.called, "registrar_acao_admin deve ser chamado na edicao")
                acao, detalhes = mock_admin.call_args[0]
                self.assertEqual(acao, 'editar_item_escala_domingo')
                self.assertEqual(detalhes['escala_id'], escala_id)
                self.assertIn('antes', detalhes)
                self.assertIn('depois', detalhes)
                self.assertEqual(detalhes['antes']['data_domingo'], '2026-10-18')
                self.assertEqual(int(detalhes['antes']['funcionario_id']), f1)
                self.assertEqual(detalhes['depois']['data_domingo'], '2026-10-25')
                self.assertEqual(int(detalhes['depois']['funcionario_id']), f2)

            # 3. Observação vazia assume padrão 'Sobreaviso TEF'
            resp_obs_padrao = self.client.post(
                f'/horarios/editar_item_escala_domingo/{escala_id}',
                data=dict(csrf_token=self.token, data_domingo='2026-10-25', funcionario_id=str(f1), observacao=''),
            )
            self.assertEqual(resp_obs_padrao.status_code, 302)
            with closing(self.bancos.get_db_connection()) as conn:
                obs_banco = conn.execute("SELECT observacao FROM escala_domingo WHERE id = ?", (escala_id,)).fetchone()[0]
            self.assertEqual(obs_banco, 'Sobreaviso TEF')

        finally:
            with closing(self.bancos.get_db_connection()) as conn, conn:
                conn.execute("DELETE FROM escala_domingo WHERE id = ?", (escala_id,))
                conn.execute("DELETE FROM funcionarios WHERE id IN (?, ?)", (f1, f2))

    def test_editar_item_escala_domingo_colisao_data_ocupada_409(self):
        with closing(self.bancos.get_db_connection()) as conn, conn:
            f1 = conn.execute(
                "INSERT INTO funcionarios (nome, prioridade, ativo, participa_sobreaviso_domingo) VALUES (?, 'P1', 1, 1)",
                ('Tecnico Colisao 1',),
            ).lastrowid
            f2 = conn.execute(
                "INSERT INTO funcionarios (nome, prioridade, ativo, participa_sobreaviso_domingo) VALUES (?, 'P1', 1, 1)",
                ('Tecnico Colisao 2',),
            ).lastrowid
            e1 = conn.execute(
                "INSERT INTO escala_domingo (data_domingo, funcionario_id, horario, observacao) VALUES (?, ?, 'Sobreaviso TEF', ?)",
                ('2026-10-18', f1, 'Escala 1'),
            ).lastrowid
            e2 = conn.execute(
                "INSERT INTO escala_domingo (data_domingo, funcionario_id, horario, observacao) VALUES (?, ?, 'Sobreaviso TEF', ?)",
                ('2026-10-25', f2, 'Escala 2'),
            ).lastrowid

        try:
            # Tentativa de mover e1 para 2026-10-25 (ocupada por e2) -> deve retornar 409
            resp = self.client.post(
                f'/horarios/editar_item_escala_domingo/{e1}',
                data=dict(
                    csrf_token=self.token,
                    data_domingo='2026-10-25',
                    funcionario_id=str(f1),
                    observacao='Tentativa de Sobreposicao',
                ),
            )
            self.assertEqual(resp.status_code, 409)
            # Deve manter valores digitados no formulário
            self.assertIn('2026-10-25', resp.text)
            self.assertIn('Tentativa de Sobreposicao', resp.text)

            # Nenhum dos 2 registros muda no banco
            with closing(self.bancos.get_db_connection()) as conn:
                row1 = conn.execute("SELECT data_domingo, funcionario_id, observacao FROM escala_domingo WHERE id = ?", (e1,)).fetchone()
                row2 = conn.execute("SELECT data_domingo, funcionario_id, observacao FROM escala_domingo WHERE id = ?", (e2,)).fetchone()

            self.assertEqual(row1['data_domingo'], '2026-10-18')
            self.assertEqual(row1['funcionario_id'], f1)
            self.assertEqual(row1['observacao'], 'Escala 1')

            self.assertEqual(row2['data_domingo'], '2026-10-25')
            self.assertEqual(row2['funcionario_id'], f2)
            self.assertEqual(row2['observacao'], 'Escala 2')

        finally:
            with closing(self.bancos.get_db_connection()) as conn, conn:
                conn.execute("DELETE FROM escala_domingo WHERE id IN (?, ?)", (e1, e2))
                conn.execute("DELETE FROM funcionarios WHERE id IN (?, ?)", (f1, f2))

    def test_editar_item_escala_domingo_validacao_domingo_e_observacao_400(self):
        with closing(self.bancos.get_db_connection()) as conn, conn:
            f = conn.execute(
                "INSERT INTO funcionarios (nome, prioridade, ativo, participa_sobreaviso_domingo) VALUES (?, 'P1', 1, 1)",
                ('Tecnico Valida Domingo',),
            ).lastrowid
            e = conn.execute(
                "INSERT INTO escala_domingo (data_domingo, funcionario_id, horario, observacao) VALUES (?, ?, 'Sobreaviso TEF', ?)",
                ('2026-10-18', f, 'Original'),
            ).lastrowid

        try:
            # 1. Data que não é domingo (2026-10-17 é sábado) -> 400
            resp_sab = self.client.post(
                f'/horarios/editar_item_escala_domingo/{e}',
                data=dict(csrf_token=self.token, data_domingo='2026-10-17', funcionario_id=str(f), observacao='Dia Sabado'),
            )
            self.assertEqual(resp_sab.status_code, 400)
            self.assertIn('2026-10-17', resp_sab.text)
            self.assertIn('Dia Sabado', resp_sab.text)

            # 2. Data em formato inválido -> 400
            resp_inv = self.client.post(
                f'/horarios/editar_item_escala_domingo/{e}',
                data=dict(csrf_token=self.token, data_domingo='invalida', funcionario_id=str(f), observacao='Invalida'),
            )
            self.assertEqual(resp_inv.status_code, 400)

            # 3. Funcionário ID inválido ('abc') -> 400
            resp_func_abc = self.client.post(
                f'/horarios/editar_item_escala_domingo/{e}',
                data=dict(csrf_token=self.token, data_domingo='2026-10-18', funcionario_id='abc', observacao='Id Invalido'),
            )
            self.assertEqual(resp_func_abc.status_code, 400)

            # 4. Observação com mais de 500 caracteres -> 400
            obs_longa = 'A' * 501
            resp_obs = self.client.post(
                f'/horarios/editar_item_escala_domingo/{e}',
                data=dict(csrf_token=self.token, data_domingo='2026-10-18', funcionario_id=str(f), observacao=obs_longa),
            )
            self.assertEqual(resp_obs.status_code, 400)

            # Banco intacto
            with closing(self.bancos.get_db_connection()) as conn:
                row = conn.execute("SELECT data_domingo, observacao FROM escala_domingo WHERE id = ?", (e,)).fetchone()
            self.assertEqual(row['data_domingo'], '2026-10-18')
            self.assertEqual(row['observacao'], 'Original')

        finally:
            with closing(self.bancos.get_db_connection()) as conn, conn:
                conn.execute("DELETE FROM escala_domingo WHERE id = ?", (e,))
                conn.execute("DELETE FROM funcionarios WHERE id = ?", (f,))

    def test_editar_item_escala_domingo_elegibilidade_funcionario(self):
        with closing(self.bancos.get_db_connection()) as conn, conn:
            f_elegivel = conn.execute(
                "INSERT INTO funcionarios (nome, prioridade, ativo, participa_sobreaviso_domingo) VALUES (?, 'P1', 1, 1)",
                ('Tecnico Elegivel',),
            ).lastrowid
            f_inativo = conn.execute(
                "INSERT INTO funcionarios (nome, prioridade, ativo, participa_sobreaviso_domingo) VALUES (?, 'P1', 0, 1)",
                ('Tecnico Inativo',),
            ).lastrowid
            f_sem_tef = conn.execute(
                "INSERT INTO funcionarios (nome, prioridade, ativo, participa_sobreaviso_domingo) VALUES (?, 'P1', 1, 0)",
                ('Tecnico Sem TEF',),
            ).lastrowid
            e = conn.execute(
                "INSERT INTO escala_domingo (data_domingo, funcionario_id, horario, observacao) VALUES (?, ?, 'Sobreaviso TEF', ?)",
                ('2026-10-18', f_elegivel, 'Escala Elegivel'),
            ).lastrowid

        try:
            # 1. POST rejeita funcionário inativo -> 400
            resp_inat = self.client.post(
                f'/horarios/editar_item_escala_domingo/{e}',
                data=dict(csrf_token=self.token, data_domingo='2026-10-18', funcionario_id=str(f_inativo), observacao='Inativo'),
            )
            self.assertEqual(resp_inat.status_code, 400)

            # 2. POST rejeita funcionário sem sobreaviso TEF -> 400
            resp_sem_tef = self.client.post(
                f'/horarios/editar_item_escala_domingo/{e}',
                data=dict(csrf_token=self.token, data_domingo='2026-10-18', funcionario_id=str(f_sem_tef), observacao='Sem TEF'),
            )
            self.assertEqual(resp_sem_tef.status_code, 400)

            # 3. GET preserva seleção do atual mesmo se ele tiver ficado inelegível
            with closing(self.bancos.get_db_connection()) as conn, conn:
                conn.execute("UPDATE escala_domingo SET funcionario_id = ? WHERE id = ?", (f_inativo, e))

            resp_get = self.client.get(f'/horarios/editar_item_escala_domingo/{e}')
            self.assertEqual(resp_get.status_code, 200)
            self.assertIn(f'value="{f_inativo}" selected', resp_get.text)
            self.assertIn('Tecnico Inativo', resp_get.text)

        finally:
            with closing(self.bancos.get_db_connection()) as conn, conn:
                conn.execute("DELETE FROM escala_domingo WHERE id = ?", (e,))
                conn.execute("DELETE FROM funcionarios WHERE id IN (?, ?, ?)", (f_elegivel, f_inativo, f_sem_tef))

    def test_editar_item_escala_domingo_inexistente_404(self):
        id_inexistente = 999999
        # 1. GET em ID inexistente -> 404
        resp_get = self.client.get(f'/horarios/editar_item_escala_domingo/{id_inexistente}')
        self.assertEqual(resp_get.status_code, 404)

        # 2. POST em ID inexistente -> 404
        resp_post = self.client.post(
            f'/horarios/editar_item_escala_domingo/{id_inexistente}',
            data=dict(csrf_token=self.token, data_domingo='2026-10-18', funcionario_id='1', observacao='Teste'),
        )
        self.assertEqual(resp_post.status_code, 404)

    def test_editar_item_escala_domingo_permissoes_csrf_e_escaping(self):
        with closing(self.bancos.get_db_connection()) as conn, conn:
            f = conn.execute(
                "INSERT INTO funcionarios (nome, prioridade, ativo, participa_sobreaviso_domingo) VALUES (?, 'P1', 1, 1)",
                ('Tecnico <script>alert("xss")</script>',),
            ).lastrowid
            e = conn.execute(
                "INSERT INTO escala_domingo (data_domingo, funcionario_id, horario, observacao) VALUES (?, ?, 'Sobreaviso TEF', ?)",
                ('2026-10-18', f, '"><svg onload=alert(1)>'),
            ).lastrowid
            uid_sem_perm = conn.execute(
                'INSERT INTO usuarios (nome, email, senha_hash, eh_master, ativo, perm_horarios) VALUES (?, ?, ?, 0, 1, 0)',
                ('Sem Permissao Edicao', 'sempermedit@example.invalid', generate_password_hash(self.password)),
            ).lastrowid

        try:
            # 1. Acesso anônimo (visitante não autenticado) restrito
            visitante = self.app.test_client()
            resp_anon_get = visitante.get(f'/horarios/editar_item_escala_domingo/{e}')
            self.assertIn(resp_anon_get.status_code, (302, 401, 403))

            # POST anônimo sem token é interceptado pelo CSRF global retornando 400
            resp_anon_post = visitante.post(f'/horarios/editar_item_escala_domingo/{e}', data={})
            self.assertEqual(resp_anon_post.status_code, 400)

            # POST anônimo com token CSRF válido obtido da sessão é barrado pela autenticação (302 para login)
            visitante.get('/admin/login')
            with visitante.session_transaction() as v_sess:
                token_anon = v_sess.get('_csrf_token') or 'token-anon-valido'
                v_sess['_csrf_token'] = token_anon
            resp_anon_post_com_csrf = visitante.post(
                f'/horarios/editar_item_escala_domingo/{e}',
                data=dict(csrf_token=token_anon, data_domingo='2026-10-25', funcionario_id=str(f), observacao='Anonimo'),
            )
            self.assertIn(resp_anon_post_com_csrf.status_code, (302, 401, 403))

            # 2. Usuário logado SEM permissão (perm_horarios=0, eh_master=0)
            client_sem_perm = self.app.test_client()
            client_sem_perm.get('/admin/login')
            token_sem_perm = 'csrf-token-sem-perm'
            with client_sem_perm.session_transaction() as sess:
                sess['_csrf_token'] = token_sem_perm
                sess.update(logged_in=True, user_id=uid_sem_perm, eh_master=False)

            resp_sem_perm_get = client_sem_perm.get(f'/horarios/editar_item_escala_domingo/{e}')
            self.assertIn(resp_sem_perm_get.status_code, (302, 403))
            resp_sem_perm_post = client_sem_perm.post(
                f'/horarios/editar_item_escala_domingo/{e}',
                data=dict(csrf_token=token_sem_perm, data_domingo='2026-10-25', funcionario_id=str(f), observacao='Sem Perm'),
            )
            self.assertIn(resp_sem_perm_post.status_code, (302, 403))

            # 3. Proteção CSRF global: POST sem token retorna 400
            resp_csrf = self.client.post(
                f'/horarios/editar_item_escala_domingo/{e}',
                data=dict(data_domingo='2026-10-25', funcionario_id=str(f), observacao='Sem CSRF'),
            )
            self.assertEqual(resp_csrf.status_code, 400)

            # Confirma no banco que tentativas sem permissão e sem CSRF mantêm data e observação intactas
            with closing(self.bancos.get_db_connection()) as conn:
                row_intacto = conn.execute(
                    "SELECT data_domingo, observacao, funcionario_id FROM escala_domingo WHERE id = ?", (e,)
                ).fetchone()
            self.assertEqual(row_intacto['data_domingo'], '2026-10-18')
            self.assertEqual(row_intacto['observacao'], '"><svg onload=alert(1)>')
            self.assertEqual(row_intacto['funcionario_id'], f)

            # 4. Escaping de payloads XSS no HTML
            resp_get = self.client.get(f'/horarios/editar_item_escala_domingo/{e}')
            self.assertEqual(resp_get.status_code, 200)
            self.assertNotIn('<script>alert("xss")</script>', resp_get.text)
            self.assertNotIn('"><svg onload=alert(1)>', resp_get.text)

            # 5. Botão/link de edição presente no cartão de domingo para quem tem permissão e ausente para anônimo/sem permissão
            # Consulta com ?modo_domingo=todos para incluir domingos passados e futuros sem restrição de filtro padrão
            resp_lista_master = self.client.get('/horarios?modo_domingo=todos')
            self.assertEqual(resp_lista_master.status_code, 200)
            self.assertIn(f'/horarios/editar_item_escala_domingo/{e}', resp_lista_master.text)

            resp_lista_anon = visitante.get('/horarios?modo_domingo=todos')
            self.assertEqual(resp_lista_anon.status_code, 200)
            self.assertNotIn(f'/horarios/editar_item_escala_domingo/{e}', resp_lista_anon.text)

            resp_lista_sem_perm = client_sem_perm.get('/horarios?modo_domingo=todos')
            self.assertEqual(resp_lista_sem_perm.status_code, 200)
            self.assertNotIn(f'/horarios/editar_item_escala_domingo/{e}', resp_lista_sem_perm.text)

        finally:
            with closing(self.bancos.get_db_connection()) as conn, conn:
                conn.execute("DELETE FROM escala_domingo WHERE id = ?", (e,))
                conn.execute("DELETE FROM funcionarios WHERE id = ?", (f,))
                conn.execute("DELETE FROM usuarios WHERE id = ?", (uid_sem_perm,))


if __name__ == '__main__':
    unittest.main()
