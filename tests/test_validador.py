import importlib.util
import os
import re
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from flask import Flask
from werkzeug.security import generate_password_hash

ROOT_DIR = Path(__file__).resolve().parent.parent
JS_PATH = ROOT_DIR / 'templates' / 'partials' / 'validador_script.js'
HTML_PATH = ROOT_DIR / 'templates' / 'validador.html'
PY_PATH = ROOT_DIR / 'validador.py'
PUBLIC_JS_PATH = ROOT_DIR / 'static' / 'validador.js'
PUBLIC_CSS_PATH = ROOT_DIR / 'static' / 'validador.css'
RUNNER_PATH = ROOT_DIR / 'tests' / 'node_runner_validador.js'

FUNCOES_ORIGINAIS = """function modulo10(str7) {
  const d = str7.split('').map(Number);
  const sumOdd = d[0] + d[2] + d[4] + d[6];
  const sumEven = d[1] + d[3] + d[5];
  const total = sumOdd * 3 + sumEven;
  const rem = total % 10;
  return rem === 0 ? 0 : 10 - rem;
}

function checksum12(str12) {
  const weights = [1, 3, 1, 3, 1, 3, 1, 3, 1, 3, 1, 3];
  let sum = 0;
  for (let i = 0; i < 12; i++) {
    sum += parseInt(str12[i], 10) * weights[i];
  }
  const rem = sum % 10;
  return rem === 0 ? 0 : 10 - rem;
}

function gerarChaveCliente(preChave) {
  const d1 = modulo10(preChave + '9');
  const mid4 = Math.floor(Math.random() * 10000).toString().padStart(4, '0');
  const str12 = preChave + '9' + d1 + mid4;
  const d13 = checksum12(str12);
  return str12 + d13;
}

function calcularSenhaDiaria(ano, mes, dia) {
  const mUnits = mes % 10;
  const mTens = Math.floor(mes / 10);
  const base = (ano * 10) + mUnits;
  const diaInvertido = parseInt(dia.toString().split('').reverse().join(''), 10);
  if (dia < 10) {
    return (base * dia * 10000) + (mTens * dia * 1000) + (dia * dia * 10);
  } else {
    return (base * diaInvertido * 1000) + (mTens * diaInvertido * 100) + (diaInvertido * dia);
  }
}"""


class ValidadorWebIntegrationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp_dir = tempfile.TemporaryDirectory()
        cls.data_dir = os.path.join(cls.tmp_dir.name, 'data')
        os.makedirs(cls.data_dir, exist_ok=True)

        if str(ROOT_DIR) not in sys.path:
            sys.path.insert(0, str(ROOT_DIR))

        cls.env_patcher = patch.dict(os.environ, {
            'DATA_DIR': cls.data_dir,
            'SECRET_KEY': 'test-validador-secret-key-' + 'x' * 40,
            'SERVIDORES_CONFIG': '{}',
            'ADMIN_MASTER_EMAIL': '',
            'ADMIN_MASTER_PASSWORD': '',
            'SESSION_COOKIE_SECURE': '0',
        })
        cls.env_patcher.start()

        caminho_bancos = str(ROOT_DIR / 'bancos.py')
        with patch('apscheduler.schedulers.background.BackgroundScheduler.start'):
            spec = importlib.util.spec_from_file_location('_bancos_validador_test', caminho_bancos)
            cls.bancos = importlib.util.module_from_spec(spec)
            sys.modules['_bancos_validador_test'] = cls.bancos
            spec.loader.exec_module(cls.bancos)

        import seguranca
        cls.seguranca = seguranca
        cls.bancos.init_db_sistema()

        cls.app = Flask(
            __name__,
            template_folder=str(ROOT_DIR / 'templates'),
            static_folder=str(ROOT_DIR / 'static'),
        )
        seguranca.aplicar_config_flask(cls.app)
        cls.app.config['TESTING'] = True
        cls.app.register_blueprint(cls.bancos.bancos_bp)
        cls.password = 'senha-validador-123'

        with closing(cls.bancos.get_db_connection()) as conn, conn:
            cls.master_id = conn.execute(
                'INSERT INTO usuarios (nome, email, senha_hash, eh_master, ativo) VALUES (?, ?, ?, 1, 1)',
                ('Master Validador', 'master-val@example.invalid', generate_password_hash(cls.password)),
            ).lastrowid
            cls.operador_id = conn.execute(
                'INSERT INTO usuarios (nome, email, senha_hash, eh_master, ativo) VALUES (?, ?, ?, 0, 1)',
                ('Operador Suporte', 'operador-val@example.invalid', generate_password_hash(cls.password)),
            ).lastrowid
            cls.inativo_id = conn.execute(
                'INSERT INTO usuarios (nome, email, senha_hash, eh_master, ativo) VALUES (?, ?, ?, 0, 0)',
                ('Usuario Inativo', 'inativo-val@example.invalid', generate_password_hash(cls.password)),
            ).lastrowid

    @classmethod
    def tearDownClass(cls):
        sys.modules.pop('_bancos_validador_test', None)
        cls.env_patcher.stop()
        cls.tmp_dir.cleanup()

    def _cliente_logado(self, user_id, eh_master=False):
        cliente = self.app.test_client()
        cliente.get('/admin/login')
        with cliente.session_transaction() as sess:
            sess.update(logged_in=True, user_id=user_id, eh_master=eh_master)
        return cliente

    def test_visitante_anonimo_redirecionado_e_js_privado(self):
        visitante = self.app.test_client()
        resp = visitante.get('/validador')
        self.assertEqual(resp.status_code, 302)
        location = resp.headers.get('Location', '')
        self.assertIn('/admin/login', location)
        self.assertIn('next=/validador', location)
        self.assertNotIn('calcularSenhaDiaria', resp.text)

        self.assertFalse(PUBLIC_JS_PATH.exists(), 'static/validador.js não deve existir publicamente')
        self.assertFalse(PUBLIC_CSS_PATH.exists(), 'static/validador.css não deve existir (usar visual existente do InfoMonitor)')
        self.assertEqual(visitante.get('/static/validador.js').status_code, 404)

        resp_menu = visitante.get('/cnpj')
        self.assertEqual(resp_menu.status_code, 200)
        self.assertNotIn('href="/validador"', resp_menu.text)

    def test_usuario_inativo_nao_acessa_validador(self):
        inativo = self._cliente_logado(self.inativo_id, eh_master=False)
        resp = inativo.get('/validador')
        self.assertEqual(resp.status_code, 302)
        self.assertIn('/admin/login', resp.headers.get('Location', ''))
        self.assertNotIn('calcularSenhaDiaria', resp.text)

    def test_usuario_nao_admin_sem_flags_e_master_recebem_200_e_veem_link_no_menu(self):
        bancos_fonte = (ROOT_DIR / 'bancos.py').read_text(encoding='utf-8')
        self.assertNotIn('perm_validador', bancos_fonte)
        self.assertNotIn('perm_validador', self.bancos.PERMISSOES_DISPONIVEIS)
        self.assertNotIn('perm_validador', self.bancos.HTML_ADMIN)

        for uid, is_master in ((self.operador_id, False), (self.master_id, True)):
            with self.subTest(uid=uid, master=is_master):
                cliente = self._cliente_logado(uid, eh_master=is_master)

                resp_menu = cliente.get('/cnpj')
                self.assertEqual(resp_menu.status_code, 200)
                self.assertIn('href="/validador"', resp_menu.text)

                resp = cliente.get('/validador')
                self.assertEqual(resp.status_code, 200)
                self.assertIn('no-store', resp.headers.get('Cache-Control', ''))
                self.assertEqual(resp.headers.get('Vary'), 'Cookie')
                html = resp.text
                self.assertIn('<title>Validador — InfoMonitor</title>', html)
                self.assertIn('id="preChaveInput"', html)
                self.assertIn('id="resultadoChave"', html)
                self.assertIn('id="dataHoje"', html)
                self.assertIn('id="senhaHojeValor"', html)
                self.assertIn('/static/ui.css', html)
                self.assertIn('/static/menu_navegacao.css', html)
                self.assertNotIn('/static/validador.css', html)
                self.assertNotIn('/static/validador.js', html)
                self.assertNotIn('alert-success', html)
                self.assertIn('color: var(--cor-texto)', html)
                self.assertIn('function calcularSenhaDiaria(ano, mes, dia)', html)
                self.assertIn('href="/validador"', html)
                self.assertIn('aria-current="page"', html)

    def test_sem_termos_emojis_botao_gerar_ou_tabela_mensal_herdados(self):
        menu_text = (ROOT_DIR / 'templates' / 'menu_navegacao.html').read_text(encoding='utf-8')
        self.assertIn('href="/validador"', menu_text)
        self.assertNotIn('Info-V', menu_text)
        self.assertNotIn('Validador Info', menu_text)
        self.assertNotIn('🛡️', menu_text)

        emoji_re = re.compile(r'[\U0001F300-\U0001FAFF\u2600-\u27BF]')
        for path in (PY_PATH, HTML_PATH, JS_PATH):
            conteudo = path.read_text(encoding='utf-8')
            self.assertFalse(emoji_re.search(conteudo), f'Emoji encontrado em {path.name}')
            for termo_proibido in (
                'Info-V',
                'Validador Info',
                'btnGerar',
                'Gerar Chave',
                'tabelaMensal',
                'mesSelect',
                'anoSelect',
                'tabelaCorpo',
                'Pré-Chave do Cliente',
                'Senha de Acesso ao Retaguarda',
                'Chave para passar ao cliente',
            ):
                self.assertNotIn(termo_proibido, conteudo, f'Termo herdado {termo_proibido!r} em {path.name}')

    def test_quatro_funcoes_exatas_e_contrato_input_node(self):
        js_text = JS_PATH.read_text(encoding='utf-8')
        self.assertTrue(js_text.startswith(FUNCOES_ORIGINAIS), 'As 4 funções originais devem permanecer idênticas')

        res_check = subprocess.run(['node', '--check', str(JS_PATH)], capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(res_check.returncode, 0, f"Erro de sintaxe em validador_script.js:\n{res_check.stderr}")

        res_run = subprocess.run(['node', str(RUNNER_PATH), str(JS_PATH)], capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(res_run.returncode, 0, f"Falha nos testes JS do Validador:\n{res_run.stderr}\n{res_run.stdout}")
        self.assertEqual(res_run.stdout.strip(), 'OK')


if __name__ == '__main__':
    unittest.main()
