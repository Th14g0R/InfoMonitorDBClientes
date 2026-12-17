import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cryptography.fernet import Fernet
from flask import Blueprint, Flask

import integracoes
import seguranca
from agentes_npx import configurar_agentes


class IntegracoesTest(unittest.TestCase):
    def conectar(self):
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        return db

    def setUp(self):
        self.enterContext(patch.dict(seguranca._rate_limit_store, {}, clear=True))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'teste.db'
        self.enterContext(patch.dict(os.environ, {
            'SECRET_KEY': 's' * 64, 'INTEGRACOES_KEY_PATH': '',
            'INTEGRACOES_FERNET_KEY': Fernet.generate_key().decode(),
            'PBX_BASE_URL': 'https://pbx.example.org', 'NPX_API_TOKEN': 'anterior',
            'NPX_PAINEL_EMAIL': 'a@example.org', 'NPX_PAINEL_SENHA': 'antiga',
            'PBX_API_TOKEN': '', 'PBX_API_KEY': '',
        }))
        self.enterContext(patch.object(integracoes, 'INTERVALO_TESTE', 0))
        self.audit = self.enterContext(patch.object(integracoes, 'registrar_acao_admin'))
        db = self.conectar()
        db.execute('CREATE TABLE usuarios(id INTEGER, nome TEXT, ativo INTEGER, eh_master INTEGER)')
        db.execute("INSERT INTO usuarios VALUES(1, 'Ana', 1, 1)")
        db.commit()
        db.close()
        self.iniciar()

    def iniciar(self):
        app = Flask(__name__, template_folder=str(Path(__file__).resolve().parents[1] / 'templates'))
        seguranca.aplicar_config_flask(app)
        app.testing = True
        self.bp = Blueprint('bancos', __name__)
        configurar_agentes(self.bp, self.conectar, lambda p: True)
        integracoes.configurar_integracoes(self.bp, self.conectar)
        app.register_blueprint(self.bp)
        self.http = app.test_client()
        with self.http.session_transaction() as s:
            s.update(logged_in=True, user_id=1, eh_master=True, _csrf_token='teste')

    def enviar(self, tipo, acao='salvar', **dados):
        return self.http.post('/admin/integracoes/' + tipo,
                              data=dict(acao=acao, csrf_token='teste', **dados))

    def test_mascara_env_e_exige_campos_sem_credencial(self):
        pagina = self.http.get('/admin/integracoes').text
        for valor in ('anterior', 'antiga', 'a@example.org'):
            self.assertNotIn(valor, pagina)
        self.assertEqual(pagina.count('placeholder="••••••••"'), 3)
        self.assertEqual(pagina.count(' required>'), 2)

    def test_acesso_e_csrf(self):
        self.assertIn(self.http.post('/admin/integracoes/pbx').status_code, (400, 403))
        db = self.conectar()
        db.execute('UPDATE usuarios SET eh_master=0')
        db.commit()
        db.close()
        self.assertEqual(self.http.get('/admin/integracoes').status_code, 403)
        self.assertEqual(self.enviar('painel').status_code, 403)

    @patch('pbx_monitor.ClientePbx.listar_dispositivos', return_value=[])
    def test_pbx(self, listar):
        dados = dict(segredo='token-ficticio', chave='chave-ficticia')
        self.assertTrue(self.enviar('pbx', 'testar', **dados).json['ok'])
        self.assertFalse(self.bp.coletor_pbx.cliente.configurado)
        self.assertTrue(self.enviar('pbx', **dados).json['ok'])
        self.assertEqual(self.bp.coletor_pbx.cliente.key, dados['chave'])
        self.iniciar()
        pagina = self.http.get('/admin/integracoes').get_data(as_text=True)
        self.assertIn('NossaTelecom', pagina)
        self.assertEqual(pagina.count('placeholder="••••••••"'), 5)
        self.assertNotIn(' required>', pagina)
        self.assertTrue(self.enviar('pbx', 'testar', segredo='', chave='').json['ok'])
        self.assertEqual(self.bp.coletor_pbx.cliente.token, dados['segredo'])
        self.assertTrue(self.enviar('pbx', 'reconectar').json['ok'])
        for valor in dados.values():
            self.assertNotIn(valor, pagina + str(self.audit.call_args_list))
            self.assertNotIn(valor.encode(), self.path.read_bytes())

    @patch('agentes_npx.ClientePainelNpx.autenticar', return_value=True)
    def test_painel(self, login):
        self.assertTrue(self.enviar('painel', usuario='a@example.org', segredo='novasenha').json['ok'])
        self.assertEqual(self.bp.coletor_agentes.cliente_painel.senha, 'novasenha')
        login.side_effect = RuntimeError('recusa senha-errada')
        resposta = self.enviar('painel', usuario='a@example.org', segredo='senha-errada')
        self.assertFalse(resposta.json['ok'])
        self.assertNotIn('senha-errada', resposta.json['mensagem'])
        self.assertEqual(self.bp.cliente_painel_npx.senha, 'novasenha')

    @patch('agentes_npx.ClienteNpx.get')
    def test_api(self, get):
        get.return_value = {'error': 'recusado'}
        self.assertFalse(self.enviar('npx', segredo='recusado').json['ok'])
        self.assertEqual(self.bp.cliente_npx.token, 'anterior')
        get.return_value = {'report_data': []}
        self.assertTrue(self.enviar('npx', segredo='novo').json['ok'])
        self.assertEqual(self.bp.coletor_agentes.cliente.token, 'novo')
        os.environ['INTEGRACOES_FERNET_KEY'] = ''
        self.iniciar()
        self.http.get('/admin/integracoes')
        self.assertEqual(self.bp.cliente_npx.token, 'anterior')
        self.assertFalse(self.enviar('npx', segredo='outro').json['ok'])
