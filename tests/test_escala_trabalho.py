import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from flask import Flask
from werkzeug.security import generate_password_hash

ROOT_DIR = Path(__file__).resolve().parent.parent
RUNNER_PATH = ROOT_DIR / 'tests' / 'node_runner_escala.js'
JS_PATH = ROOT_DIR / 'static' / 'escala.js'

# Tabela esperada do rodízio (sábado -> equipe e folgas de segunda a sexta).
ROTACAO_ESPERADA = {
    '2026-12-19': ('amarela', [[], [], [], [], []]),
    '2026-12-26': ('verde', [['Bruno'], ['Carol'], ['Davi'], ['Germano'], ['Wendel']]),
    '2027-01-02': ('amarela', [['Anndro'], ['Alisson'], ['Darkison'], ['Murilo'], ['Igor']]),
    '2027-01-09': ('verde', [['Wendel'], ['Bruno'], ['Carol'], ['Davi'], ['Germano']]),
    '2027-01-16': ('amarela', [['Igor'], ['Anndro'], ['Alisson'], ['Darkison'], ['Murilo']]),
    '2027-03-06': ('verde', [['Bruno'], ['Carol'], ['Davi'], ['Germano'], ['Wendel']]),
    '2027-03-13': ('amarela', [['Anndro'], ['Alisson'], ['Darkison'], ['Murilo'], ['Igor']]),
}


class EscalaTrabalhoTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp_dir = tempfile.TemporaryDirectory()
        cls.data_dir = os.path.join(cls.tmp_dir.name, 'data')
        os.makedirs(cls.data_dir, exist_ok=True)
        if str(ROOT_DIR) not in sys.path:
            sys.path.insert(0, str(ROOT_DIR))

        cls.env_patcher = patch.dict(os.environ, {
            'DATA_DIR': cls.data_dir,
            'SECRET_KEY': 'test-escala-secret-key-' + 'x' * 40,
            'SERVIDORES_CONFIG': '{}',
            'ADMIN_MASTER_EMAIL': '',
            'ADMIN_MASTER_PASSWORD': '',
            'SESSION_COOKIE_SECURE': '0',
            'RATE_LIMIT_API_POR_MINUTO': '100000',
        })
        cls.env_patcher.start()

        with patch('apscheduler.schedulers.background.BackgroundScheduler.start'):
            spec = importlib.util.spec_from_file_location('_bancos_escala_test', str(ROOT_DIR / 'bancos.py'))
            cls.bancos = importlib.util.module_from_spec(spec)
            sys.modules['_bancos_escala_test'] = cls.bancos
            spec.loader.exec_module(cls.bancos)

        import escala_trabalho
        import seguranca
        cls.escala = escala_trabalho
        cls.db_patcher = patch.object(escala_trabalho, 'DB_ESCALA', os.path.join(cls.data_dir, 'escala_trabalho.db'))
        cls.db_patcher.start()
        cls.rate_patcher = patch.object(seguranca, 'RATE_LIMIT_API_POR_MINUTO', 100000)
        cls.rate_patcher.start()
        cls.bancos.init_db_sistema()

        cls.app = Flask(__name__, template_folder=str(ROOT_DIR / 'templates'),
                        static_folder=str(ROOT_DIR / 'static'))
        seguranca.aplicar_config_flask(cls.app)
        cls.app.config['TESTING'] = True
        cls.app.register_blueprint(cls.bancos.bancos_bp)

        senha = generate_password_hash('senha-escala-123')
        with closing(cls.bancos.get_db_connection()) as conn, conn:
            ins = 'INSERT INTO usuarios (nome, email, senha_hash, eh_master, ativo, perm_horarios) VALUES (?, ?, ?, ?, 1, ?)'
            cls.master_id = conn.execute(ins, ('Master Escala', 'm-esc@example.invalid', senha, 1, 0)).lastrowid
            cls.horarios_id = conn.execute(ins, ('Gestor Horarios', 'h-esc@example.invalid', senha, 0, 1)).lastrowid
            cls.operador_id = conn.execute(ins, ('Operador', 'o-esc@example.invalid', senha, 0, 0)).lastrowid

    @classmethod
    def tearDownClass(cls):
        cls.rate_patcher.stop()
        cls.db_patcher.stop()
        sys.modules.pop('_bancos_escala_test', None)
        cls.env_patcher.stop()
        cls.tmp_dir.cleanup()

    def setUp(self):
        caminho = self.escala.DB_ESCALA
        for sufixo in ('', '-wal', '-shm'):
            if os.path.exists(caminho + sufixo):
                os.remove(caminho + sufixo)

    # ---------- helpers ----------
    def _cliente(self, user_id=None, eh_master=False):
        cliente = self.app.test_client()
        cliente.get('/admin/login')
        if user_id is not None:
            with cliente.session_transaction() as sess:
                sess.update(logged_in=True, user_id=user_id, eh_master=eh_master)
        with cliente.session_transaction() as sess:
            cliente.csrf = sess.get('_csrf_token', '')
        return cliente

    def _put(self, cliente, estado, csrf=True):
        headers = {'X-CSRF-Token': cliente.csrf} if csrf else {}
        return cliente.put('/api/escala', json=estado, headers=headers)

    def _historico(self):
        """Único ponto que conhece o armazenamento do histórico."""
        return self.escala.listar_historico()

    # ---------- página e leitura pública ----------
    def test_pagina_publica_somente_leitura_para_anonimo(self):
        resp = self._cliente().get('/escala')
        self.assertEqual(resp.status_code, 200)
        html = resp.text
        self.assertIn('data-pode-editar="0"', html)
        self.assertIn('/static/escala.js?v=', html)
        self.assertIn('/static/escala.css?v=', html)
        self.assertIn('href="/escala"', html)
        self.assertIn('aria-current="page">📋 Escala', html)
        self.assertIn('no-store', resp.headers['Cache-Control'])

    def test_permissao_de_edicao_na_pagina(self):
        casos = ((self.master_id, True, '1'), (self.horarios_id, False, '1'), (self.operador_id, False, '0'))
        for uid, master, esperado in casos:
            with self.subTest(uid=uid):
                html = self._cliente(uid, master).get('/escala').text
                self.assertIn(f'data-pode-editar="{esperado}"', html)

    def test_get_sem_dados_devolve_estado_padrao(self):
        resp = self._cliente().get('/api/escala')
        self.assertEqual(resp.status_code, 200)
        dados = resp.get_json()
        self.assertEqual(dados['v'], 2)
        self.assertEqual(dados['inicio'], '2026-12-19')
        self.assertEqual(dados['equipes']['verde']['membros'], ['Bruno', 'Carol', 'Davi', 'Germano', 'Wendel'])
        self.assertEqual(dados['atualizado'], '')

    # ---------- escrita ----------
    def test_put_anonimo_401_e_sem_permissao_403(self):
        estado = self.escala.estado_padrao()
        self.assertEqual(self._put(self._cliente(), estado).status_code, 401)
        self.assertEqual(self._put(self._cliente(self.operador_id), estado).status_code, 403)
        self.assertEqual(self._historico(), [])

    def test_put_exige_csrf(self):
        cliente = self._cliente(self.horarios_id)
        resp = self._put(cliente, self.escala.estado_padrao(), csrf=False)
        self.assertEqual(resp.status_code, 400)

    def test_put_valida_estado(self):
        cliente = self._cliente(self.master_id, True)
        base = self.escala.estado_padrao()
        invalidos = []
        e = json.loads(json.dumps(base)); e['equipes']['verde']['membros'] = 'Bruno'; invalidos.append(e)
        e = json.loads(json.dumps(base)); del e['equipes']['amarela']; invalidos.append(e)
        e = json.loads(json.dumps(base)); e['inicio'] = '19/12/2026'; invalidos.append(e)
        e = json.loads(json.dumps(base)); e['inicio'] = '2026-02-30'; invalidos.append(e)
        e = json.loads(json.dumps(base)); e['semanas'] = 1; invalidos.append(e)
        e = json.loads(json.dumps(base)); e['semanas'] = 105; invalidos.append(e)
        e = json.loads(json.dumps(base)); e['semanas'] = '13'; invalidos.append(e)
        estruturais = [
            ('equipeInicio', 'azul'),
            ('sabados', {'2026-12-19': 'roxa'}),
            ('sabados', {'19/12/2026': 'verde'}),
            ('folgas', {'2026-12-22': 'Bruno'}),
            ('folgas', {'amanha': ['Bruno']}),
            ('eventos', [{'data': '2027-01-01'}]),
            ('eventos', {'data': '2027-01-01', 'titulo': 'x'}),
            ('setores', [{'nome': 'Dev', 'pessoas': 'Ana'}]),
            ('feriados', [{'data': '2027-01-01', 'nome': 'X', 'tipo': 'inexistente'}]),
            ('ignorados', [1]),
            ('local', 'CE'),
            ('usarNacionais', 'sim'),
        ]
        for chave, valor in estruturais:
            e = json.loads(json.dumps(base)); e[chave] = valor; invalidos.append(e)
        e = json.loads(json.dumps(base)); e['equipes']['verde']['membros'] = []; invalidos.append(e)
        for estado in invalidos + [[1, 2]]:
            with self.subTest(estado=str(estado)[:60]):
                self.assertEqual(self._put(cliente, estado).status_code, 400)
        resp = cliente.put('/api/escala', data='{nao json', content_type='application/json',
                           headers={'X-CSRF-Token': cliente.csrf})
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(self._historico(), [])

        valido = json.loads(json.dumps(base))
        valido['sabados'] = {'2027-01-02': 'nenhuma'}
        valido['folgas'] = {'2026-12-22': ['Bruno', 'Carol']}
        valido['eventos'] = [{'id': 'a1', 'data': '2027-01-05', 'titulo': 'Treinamento'}]
        valido['feriados'] = [{'id': 'b2', 'data': '2027-08-15', 'nome': 'Assunção', 'tipo': 'municipal',
                               'anual': True, 'uf': 'CE', 'municipio': 'Fortaleza', 'origem': 'manual'}]
        self.assertEqual(self._put(cliente, valido).status_code, 200)

    def test_put_persiste_e_409_em_versao_antiga(self):
        a = self._cliente(self.horarios_id)
        b = self._cliente(self.master_id, True)
        estado = self._cliente().get('/api/escala').get_json()
        estado['folgas'] = {'2026-12-22': ['Bruno']}
        r1 = self._put(a, estado)
        self.assertEqual(r1.status_code, 200)
        salvo = r1.get_json()
        self.assertTrue(salvo['atualizado'])
        self.assertEqual(self._cliente().get('/api/escala').get_json(), salvo)

        # B ainda está com a versão de antes (atualizado vazio): conflito, nada é gravado.
        estado_b = dict(estado, atualizado='')
        r2 = self._put(b, estado_b)
        self.assertEqual(r2.status_code, 409)
        self.assertEqual(len(self._historico()), 1)

        # Com a versão atual, B grava.
        r3 = self._put(b, dict(salvo, semanas=20))
        self.assertEqual(r3.status_code, 200)
        self.assertEqual(self._cliente().get('/api/escala').get_json()['semanas'], 20)

    def test_historico_mantem_ultimas_20_versoes_e_restaura(self):
        cliente = self._cliente(self.master_id, True)
        estado = self._cliente().get('/api/escala').get_json()
        for i in range(25):
            estado['semanas'] = 2 + i
            resp = self._put(cliente, estado)
            self.assertEqual(resp.status_code, 200)
            estado = resp.get_json()
        hist = self._historico()
        self.assertEqual(len(hist), 20)
        self.assertEqual(hist[0]['atualizado'], estado['atualizado'])
        self.assertTrue(hist[0]['salvo_por'])

        mais_antiga = hist[-1]['id']
        self.escala.restaurar_versao(mais_antiga)
        self.assertEqual(self._cliente().get('/api/escala').get_json()['semanas'], 2 + 5)
        self.assertEqual(len(self._historico()), 20)

    # ---------- feriados ----------
    def test_feriados_brasilapi_com_cache(self):
        lista = [{'date': '2027-01-01', 'name': 'Confraternização mundial', 'type': 'national'}]
        with patch.object(self.escala, '_buscar_brasilapi', return_value=lista) as busca:
            r1 = self._cliente().get('/api/feriados/2027')
            r2 = self._cliente().get('/api/feriados/2027')
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r1.get_json(), lista)
        self.assertEqual(r2.get_json(), lista)
        self.assertEqual(busca.call_count, 1)

    def test_feriados_falha_sem_cache_502_e_com_cache_vencido_usa_cache(self):
        erro = urllib.error.URLError('sem rede')
        with patch.object(self.escala, '_buscar_brasilapi', side_effect=erro):
            resp = self._cliente().get('/api/feriados/2028')
        self.assertEqual(resp.status_code, 502)
        self.assertIn('erro', resp.get_json())

        lista = [{'date': '2029-01-01', 'name': 'Confraternização mundial', 'type': 'national'}]
        vencido = (datetime.now(timezone.utc) - timedelta(days=31)).isoformat()
        with closing(self.escala.conectar()) as conn:
            conn.execute('INSERT INTO feriados_cache (ano, dados, obtido_em) VALUES (?, ?, ?)',
                         (2029, json.dumps(lista), vencido))
        with patch.object(self.escala, '_buscar_brasilapi', side_effect=erro):
            resp = self._cliente().get('/api/feriados/2029')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json(), lista)

    def test_feriados_ano_fora_da_faixa_404(self):
        self.assertEqual(self._cliente().get('/api/feriados/1800').status_code, 404)

    # ---------- front ----------
    def test_js_sem_salvamento_do_prototipo(self):
        js = JS_PATH.read_text(encoding='utf-8')
        for termo in ('window.claude', 'artifact', 'Claude', 'localStorage', 'brasilapi.com.br', 'documento()'):
            self.assertNotIn(termo, js)
        self.assertIn("'/api/feriados/'", js)
        self.assertIn("method:'PUT'", js)

    @unittest.skipUnless(shutil.which('node'), 'node não instalado')
    def test_rodizio_confere_com_a_tabela(self):
        saida = subprocess.run(['node', str(RUNNER_PATH)], input=json.dumps(self.escala.ESTADO_PADRAO),
                               capture_output=True, text=True, encoding='utf-8', timeout=60, check=True).stdout
        semanas = {s['sabado']: s for s in json.loads(saida)}
        for sabado, (equipe, folgas) in ROTACAO_ESPERADA.items():
            with self.subTest(sabado=sabado):
                self.assertEqual(semanas[sabado]['equipe'], equipe)
                self.assertEqual(semanas[sabado]['folgas'], folgas)


if __name__ == '__main__':
    unittest.main()
