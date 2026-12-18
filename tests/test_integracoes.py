import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cryptography.fernet import Fernet
from flask import Blueprint, Flask, session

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
            'NPX_API_URL': 'https://api.example.org/api', 'NPX_PAINEL_URL': 'https://painel.example.org',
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
        configurar_agentes(self.bp, self.conectar, lambda p: bool(session.get('eh_master') or session.get(p)))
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
        self.assertEqual(pagina.count(' required>'), 3)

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
        self.assertEqual(self.bp.integracoes_estado('npx')['origem'], 'banco')

    @unittest.skipUnless(os.name == 'nt', 'DPAPI requer Windows')
    def test_dpapi_sem_chave_externa(self):
        with patch.dict(os.environ, {'INTEGRACOES_FERNET_KEY': '', 'INTEGRACOES_KEY_PATH': ''}):
            dados = {'segredo': 'fictício'}
            texto = integracoes._cifrar('npx', dados)
            self.assertTrue(texto.startswith('dpapi:v1:'))
            self.assertEqual(integracoes._decifrar('npx', texto), dados)
            with self.assertRaises(integracoes.ChaveIndisponivel):
                integracoes._decifrar('pbx', texto)

    def test_legado_e_falha_sem_retorno_ao_ambiente(self):
        corpo = json.dumps({'tipo': 'npx', 'dados': {'segredo': 'legado'}}).encode()
        cifrado = integracoes._fernet().encrypt(corpo).decode()
        db = self.conectar()
        db.execute(integracoes.SQL_TABELA)
        db.execute("INSERT INTO integracoes_credenciais VALUES ('npx', ?, 'hoje', NULL, NULL)", (cifrado,))
        db.commit()
        db.close()
        self.http.get('/admin/integracoes')
        self.assertEqual(self.bp.cliente_npx.token, 'legado')
        os.environ['INTEGRACOES_FERNET_KEY'] = ''
        self.iniciar()
        self.assertIn('Requer novo cadastro', self.http.get('/admin/integracoes').text)
        self.assertFalse(self.bp.cliente_npx.configurado)
        self.assertEqual(self.enviar('npx', 'testar').status_code, 400)

    @patch('integracoes.testar_cliente')
    def test_urls_e_consumidores(self, testar):
        self.assertEqual(self.bp.integracoes_estado('npx')['origem'], 'env')
        self.assertIn('https://api.example.org/api', self.http.get('/admin/integracoes').text)
        self.assertTrue(self.enviar('npx', 'testar').json['ok'])
        self.assertEqual(testar.call_args.args[1].token, 'anterior')
        for tipo, dados in [('npx', dict(segredo='token-npx-novo')),
                            ('painel', dict(usuario='novo@example.org', segredo='senha-nova')),
                            ('pbx', dict(segredo='token-pbx-novo', chave='chave-nova'))]:
            url = 'https://' + tipo + '.example.net/base'
            resposta = self.enviar(tipo, url=url, **dados)
            self.assertTrue(resposta.json['ok'])
            self.assertEqual(resposta.json['estado']['url'], url)
            pagina = self.http.get('/admin/integracoes').text
            self.assertIn(url, pagina)
            for valor in dados.values():
                self.assertNotIn(valor, pagina + resposta.text)
            self.assertTrue(self.enviar(tipo, 'testar', url='', segredo='').json['ok'])
            cliente = testar.call_args.args[1]
            self.assertEqual(cliente.senha if tipo == 'painel' else cliente.token, dados['segredo'])
        for reinicio in (False, True):
            if reinicio:
                self.iniciar()
                self.http.get('/admin/integracoes')
            coletor = self.bp.coletor_agentes
            self.assertEqual(coletor.cliente.base, 'https://npx.example.net/base')
            self.assertEqual(coletor.cliente.token, 'token-npx-novo')
            self.assertEqual(coletor.cliente_painel.base, 'https://painel.example.net/base')
            self.assertEqual(coletor.cliente_painel.senha, 'senha-nova')
            self.assertNotIn('token-npx-novo', coletor.cliente_painel._sanitizar_mensagem('erro token-npx-novo'))
            self.assertEqual(self.bp.coletor_pbx.cliente.base_url, 'https://pbx.example.net/base')
            self.assertEqual(self.bp.coletor_pbx.cliente.key, 'chave-nova')

    @patch('integracoes.testar_cliente')
    def test_url_invalida_ou_trocada_nao_recebe_segredos(self, testar):
        for tipo in integracoes.TIPOS:
            for url in ('http://x', 'https://a:b@x', 'https://x/?a', 'https://x/#a', 'https://x:99999'):
                resposta = self.enviar(tipo, url=url, segredo='teste', usuario='a@b', chave='teste')
                self.assertEqual(resposta.status_code, 400)
            self.assertEqual(self.enviar(tipo, 'testar', url='https://outro.example.org').status_code, 400)
        testar.assert_not_called()
        self.assertIn('token, chave da API', self.enviar('pbx', 'testar').json['mensagem'])

    @patch('agentes_npx.ClienteNpx.get', return_value={'report_data': []})
    def test_global_entre_processos_e_permissoes_por_sessao(self, get):
        os.environ['NPX_API_TOKEN'] = ''
        self.iniciar()
        outro = self.bp
        visitante = self.http.application.test_client()
        self.assertEqual(visitante.get('/agentes/dados').status_code, 503)
        self.iniciar()
        local = self.http.application.test_client()

        def retrato(coletor, espera):
            self.assertEqual(coletor.cliente.token, token)
            return [{'code': '42', 'name': 'Ana', 'queue': 'Suporte', 'status': 1,
                     'callSrc': 'privado'}], None, None

        with (patch('agentes_npx.ColetorAgentes.dados', autospec=True, side_effect=retrato),
                patch('agentes_npx.ColetorAgentes.chamadas_em_espera', return_value=[])):
            for indice, token in enumerate(('primeiro-segredo', 'segundo-segredo')):
                self.assertTrue(self.enviar('npx', segredo=token).json['ok'])
                self.assertEqual(self.bp.cliente_npx.token, token)
                with patch('integracoes.monotonic', return_value=10**12 + indice * 3):
                    for cliente in (local, visitante):
                        resposta = cliente.get('/agentes/dados')
                        self.assertEqual(resposta.status_code, 200)
                        self.assertFalse(resposta.json['podeGerenciar'])
                        self.assertFalse(resposta.json['erroNpx'])
                        self.assertTrue(resposta.json['npxConfigurado'])
                        self.assertEqual(resposta.json['agentes'][0]['name'], 'Ana')
                        for privado in (token, '.env', 'privado'):
                            self.assertNotIn(privado, resposta.text)
                    self.assertEqual(outro.cliente_npx.token, token)
                    self.assertTrue(self.http.get('/agentes/dados').json['podeGerenciar'])
