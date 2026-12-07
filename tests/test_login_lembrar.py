from contextlib import ExitStack, closing
from html.parser import HTMLParser
from http.cookies import SimpleCookie
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4


class FormularioLogin(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.campos = {}
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        campos = dict(attrs)
        if tag == 'input' and 'name' in campos:
            self.campos[campos['name']] = campos


if __name__ != '__main__':
    class LoginEmProcessoIsoladoTest(unittest.TestCase):
        def test_login(self):
            arquivo = Path(__file__).resolve()
            resultado = subprocess.run(
                [sys.executable, '-B', str(arquivo), '-v'],
                cwd=arquivo.parents[1], capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(resultado.returncode, 0, resultado.stdout + resultado.stderr)
else:
    class LoginLembrarTest(unittest.TestCase):
        email = 'login-qa@example.invalid'
        senha = 'SenhaLocalQA!2026'

        @classmethod
        def setUpClass(cls):
            sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
            dados = Path(tempfile.gettempdir()) / f'login-qa-{uuid4().hex}'
            dados.mkdir()
            cls.addClassCleanup(shutil.rmtree, dados)
            with ExitStack() as stack:
                stack.enter_context(patch.dict(os.environ, {
                    'DATA_DIR': str(dados), 'PYTHON_DOTENV_DISABLED': '1',
                    'SECRET_KEY': 'somente-testes-' + 'x' * 64, 'SERVIDORES_CONFIG': '{}',
                    'ADMIN_MASTER_EMAIL': '', 'ADMIN_MASTER_PASSWORD': '',
                    'SESSION_COOKIE_SECURE': '0',
                }))
                stack.enter_context(patch('apscheduler.schedulers.background.BackgroundScheduler.start'))
                from InfoMonitorDBClientes import app
                import bancos
                import seguranca
                from werkzeug.security import generate_password_hash

                with closing(bancos.get_db_connection()) as conn, conn:
                    cls.uid = conn.execute(
                        'INSERT INTO usuarios (nome,email,senha_hash,ativo,eh_master) VALUES (?,?,?,1,0)',
                        ('Login QA', cls.email, generate_password_hash(cls.senha)),
                    ).lastrowid
                cls.addClassCleanup(stack.pop_all().close)
            app.testing = True
            cls.app = app
            cls.bancos = bancos
            cls.seguranca = seguranca

        def setUp(self):
            with self.seguranca._rate_limit_lock:
                self.seguranca._rate_limit_store.clear()
            with closing(self.bancos.get_db_connection()) as conn, conn:
                conn.execute('UPDATE usuarios SET ativo=1 WHERE id=?', (self.uid,))
            self.cliente = self.app.test_client()

        def formulario(self):
            pagina = self.cliente.get('/admin/login')
            self.assertEqual(pagina.status_code, 200)
            return FormularioLogin(pagina.get_data(as_text=True)).campos

        def login(self, lembrar=None):
            dados = {'email': self.email, 'senha': self.senha,
                     'csrf_token': self.formulario()['csrf_token']['value']}
            if lembrar is not None:
                dados['lembrar'] = lembrar
            with self.cliente.session_transaction() as sessao:
                sessao['dado_anterior'] = 'deve sumir'
            resposta = self.cliente.post('/admin/login', data=dados)
            self.assertEqual(resposta.status_code, 302)
            with self.cliente.session_transaction() as sessao:
                self.assertEqual(sessao['user_id'], self.uid)
                self.assertTrue(sessao['logged_in'])
                self.assertNotIn('dado_anterior', sessao)
                self.assertNotEqual(sessao.get('_csrf_token'), dados['csrf_token'])
                self.assertNotIn(self.senha, repr(dict(sessao)))
            return resposta

        def cookie(self, resposta):
            cookies = SimpleCookie()
            for cabecalho in resposta.headers.getlist('Set-Cookie'):
                cookies.load(cabecalho)
            return cookies[self.app.config['SESSION_COOKIE_NAME']]

        def test_opcao_desmarcada_e_sessao_de_navegador(self):
            controle = self.formulario()['lembrar']
            self.assertEqual(controle['type'], 'checkbox')
            self.assertEqual(controle['value'], '1')
            self.assertNotIn('checked', controle)
            cookie = self.cookie(self.login())
            self.assertFalse(cookie['expires'])
            self.assertFalse(cookie['max-age'])

        def test_opcao_marcada_expira_e_logout_exige_csrf(self):
            cookie = self.cookie(self.login('1'))
            self.assertTrue(cookie['expires'] or cookie['max-age'])
            csrf = self.formulario()['csrf_token']['value']
            self.assertEqual(self.cliente.post('/admin/logout').status_code, 400)
            resposta = self.cliente.post('/admin/logout', data={'csrf_token': csrf})
            self.assertEqual(resposta.status_code, 302)
            self.assertEqual(self.cookie(resposta)['max-age'], '0')
            with self.cliente.session_transaction() as sessao:
                self.assertFalse(sessao.get('logged_in'))

        def test_revalidacao_derruba_conta_inativada_com_cookie_persistente(self):
            self.login('1')
            with closing(self.bancos.get_db_connection()) as conn, conn:
                conn.execute('UPDATE usuarios SET ativo=0 WHERE id=?', (self.uid,))
            self.cliente.get('/admin/login')
            with self.cliente.session_transaction() as sessao:
                self.assertFalse(sessao.get('logged_in'))

        def test_valor_diferente_do_checkbox_nao_persiste(self):
            cookie = self.cookie(self.login('0'))
            self.assertFalse(cookie['expires'])
            self.assertFalse(cookie['max-age'])

    unittest.main()
