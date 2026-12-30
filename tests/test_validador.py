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
MENU_PATH = ROOT_DIR / 'templates' / 'menu_navegacao.html'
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


class ValidadorMenuIntegrationTest(unittest.TestCase):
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

    def test_rtc_consulta_publica_e_atualizacao_manual(self):
        cliente = self.app.test_client()
        html = cliente.get('/rtc').get_data(as_text=True)
        self.assertIn('id="ccAtualizar"', html)
        token = re.search(r'name="csrf-token" content="([^"]+)"', html)[1]
        with patch('rtc_svrs.consultar', return_value={'cc': [], 'verificado': 0}) as consulta:
            self.assertEqual(cliente.get('/rtc/cclasstrib').get_json()['cc'], [])
            consulta.assert_called_with(self.data_dir, manual=False)
            resp = cliente.post('/rtc/cclasstrib', headers={'X-CSRF-Token': token})
            self.assertEqual(resp.status_code, 200)
            consulta.assert_called_with(self.data_dir, manual=True)

    def test_rtc_is_publico_e_manual(self):
        cliente = self.app.test_client()
        html = cliente.get('/rtc').get_data(as_text=True)
        self.assertIn('Atualizar bases tributárias', html)
        token = re.search(r'name="csrf-token" content="([^"]+)"', html)[1]
        with patch('rtc_is.consultar', return_value={'verificado': 1, 'motivo':'indisponível'}) as consulta:
            self.assertEqual(cliente.get('/rtc/imposto-seletivo').get_json()['verificado'], 1)
            consulta.assert_called_with(self.data_dir, manual=False)
            resp = cliente.post('/rtc/imposto-seletivo', headers={'X-CSRF-Token': token})
            self.assertEqual(resp.status_code, 200)
            consulta.assert_called_with(self.data_dir, manual=True)

    def test_rtc_portas_cadastradas_e_gerenciar(self):
        config = {'DB01':dict(ip='192.0.2.5',porta_fb='3051',portas_firebird=[3051,3055,0]),
                  'DB02':dict(ip='192.0.2.5',porta_fb='3052'),
                  'DB03':dict(ip='192.0.2.6',porta_fb='3054')}
        with patch.object(self.bancos, 'SERVIDORES', config):
            hosts = self.bancos._rtc_servidores()
            self.assertEqual(hosts['DB01']['portas'], [3051,3055,3052])
            self.assertEqual(hosts['DB02']['portas'], [3052,3051,3055])
            self.assertEqual(hosts['DB03']['portas'], [3054])
        portas = {'DB01':3050,'DB02':3051,'DB03':3052,'DB04':3054,'DB05':3055,'DB06':3056}
        config = {n:dict(ip='192.0.2.7',porta_fb='3999',rotulo=f'{n} ({p}-131)') for n,p in portas.items()}
        with patch.object(self.bancos, 'SERVIDORES', config):
            hosts = self.bancos._rtc_servidores()
            self.assertEqual({n:hosts[n]['portas'][0] for n in portas}, portas)
        for uid, master in [(self.master_id,True),(self.operador_id,False)]:
            html = self._cliente_logado(uid,master).get('/rtc').text
            menu = html.split('>Gerenciar</summary>')[1].split('</details>')[0]
            self.assertEqual('/admin/rtc/firebird' in menu,master)

    def test_rtc_firebird_exige_master_https_e_csrf(self):
        url = 'https://localhost/admin/rtc/firebird'
        self.assertEqual(self.app.test_client().get(url).status_code, 302)
        self.assertEqual(self._cliente_logado(self.operador_id).get(url).status_code, 403)
        master = self._cliente_logado(self.master_id, True)
        self.assertEqual(master.get('/admin/rtc/firebird').status_code, 403)
        pagina = master.get(url)
        self.assertEqual(pagina.status_code, 200)
        self.assertIn('no-store', pagina.headers['Cache-Control'])
        self.assertRegex(pagina.text, r'<input id="port"[^>]*list="ports"')
        self.assertNotIn('customPort', pagina.text)
        self.assertLess(pagina.text.index('Banco de destino'), pagina.text.index('Base local</h2>'))
        config = {'DB01':dict(ip='192.0.2.5',porta_fb='3050',rotulo='DB01 (3050-130)',senha_ssh='segredo-ssh')}
        with patch.object(self.bancos, 'SERVIDORES', config):
            html = master.get(url).text
        self.assertEqual(html.count('class="barra-site"'), 1)
        self.assertRegex(html, r'<option value="/servidor/DB01"[^>]*>DB01 \(3050-130\)</option>')
        self.assertRegex(html, r'<a href="/admin/rtc/firebird"[^>]*aria-current="page"')
        self.assertNotIn('segredo-ssh', html)
        token = re.search(r'name="csrf-token" content="([^"]+)"', pagina.text)[1]
        with patch('rtc_firebird.executar', return_value={'total': 1}) as executar:
            self.assertIn(master.post(url, json={}).status_code, (400,403))
            executar.assert_not_called()
            r = master.post(url, headers={'X-CSRF-Token': token}, json={'acao':'testar'})
            self.assertEqual(r.get_json(), {'total': 1})

    def _rtc_post(self, cliente, **dados):
        # O limitador é global. Sem limpar, afetaria os outros testes administrativos.
        self.seguranca._rate_limit_store.clear()
        self.addCleanup(self.seguranca._rate_limit_store.clear)
        url = 'https://localhost/admin/rtc/firebird'
        token = re.search(r'name="csrf-token" content="([^"]+)"', cliente.get(url).text)[1]
        return cliente.post(url, headers={'X-CSRF-Token': token}, json=dados)

    def _permitir(self, **permissoes):
        with closing(self.bancos.get_db_connection()) as conn, conn:
            for chave, valor in permissoes.items():
                conn.execute(f'UPDATE usuarios SET {chave}=? WHERE id=?', (valor, self.operador_id))

    def test_permissoes_das_paginas_restritas(self):
        url = 'https://localhost/admin/rtc/firebird'
        master = self._cliente_logado(self.master_id, True)
        token = re.search(r'name="csrf-token" content="([^"]+)"', master.get(url).text)[1]
        operador = self._cliente_logado(self.operador_id)
        self.assertEqual(operador.get(url).status_code, 403)
        novas = {'perm_rtc_firebird': 1, 'perm_backups_ftp': 1, 'perm_integracoes': 1}
        self.addCleanup(self._permitir, **dict.fromkeys(novas, 0))
        r = master.post('/admin/usuarios/permissoes', headers={'X-CSRF-Token': token},
                        json={'user_id': self.operador_id, **novas})
        self.assertTrue(r.get_json()['sucesso'])
        pagina = operador.get(url)
        self.assertEqual(pagina.status_code, 200)
        self.assertIn('/admin/integracoes', pagina.text)
        self.assertEqual(operador.get('/admin/integracoes').status_code, 200)
        # As novas permissões não dão acesso à gestão de usuários.
        token = re.search(r'name="csrf-token" content="([^"]+)"', pagina.text)[1]
        r = operador.post('/admin/usuarios/permissoes', headers={'X-CSRF-Token': token},
                          json={'user_id': self.operador_id, 'perm_gestao_bancos': 1})
        self.assertEqual(r.status_code, 403)
        self._permitir(perm_rtc_firebird=0)
        self.assertEqual(operador.get(url).status_code, 403)
        self.assertEqual(set(self.bancos.ROTULOS_PERMISSOES), set(self.bancos.PERMISSOES_DISPONIVEIS))

    def _novo_usuario(self, cliente, **dados):
        self.seguranca._rate_limit_store.clear()
        self.addCleanup(self.seguranca._rate_limit_store.clear)
        cliente.get('/cnpj')
        with cliente.session_transaction() as sessao:
            token = sessao['_csrf_token']
        return cliente.post('/admin/usuarios/novo', data={'csrf_token': token, **dados})

    def _usuario(self, email):
        with closing(self.bancos.get_db_connection()) as conn:
            return conn.execute('SELECT * FROM usuarios WHERE email=?', (email,)).fetchone()

    def test_cadastro_de_usuario_com_convite(self):
        email = 'nova@example.invalid'
        def limpar():
            with closing(self.bancos.get_db_connection()) as conn, conn:
                conn.execute('DELETE FROM usuarios WHERE email=?', (email,))
        self.addCleanup(limpar)
        master = self._cliente_logado(self.master_id, True)
        self.assertIn('href="/admin/usuarios/novo"', master.get('/cnpj').text)
        with patch.object(self.bancos.smtplib, 'SMTP') as smtp:
            r = self._novo_usuario(master, nome=' Nova   <b>Pessoa</b> ', email='Nova@Example.invalid', perm_rtc_firebird='1')
        self.assertEqual(r.status_code, 200)
        self.assertNotIn('<b>Pessoa', r.text)
        envio = smtp.return_value.__enter__.return_value.sendmail.call_args.args
        self.assertEqual(envio[1], [email])
        novo = self._usuario(email)
        self.assertEqual((novo['ativo'], novo['eh_master'], novo['perm_rtc_firebird'], novo['perm_usuarios']), (1, 0, 1, 0))
        self.assertNotIn(novo['token_ativacao'], r.text)
        self.assertEqual(self._novo_usuario(master, nome='Outra', email=email.upper()).status_code, 400)
        self.assertEqual(self._novo_usuario(master, nome='Outra', email='a@b.c, d@e.f').status_code, 400)

        # O link leva à definição de senha mesmo sem acesso à Gestão de Bancos.
        pessoa = self.app.test_client()
        r = pessoa.get('/admin/redefinir-senha/' + novo['token_ativacao'])
        self.assertTrue(r.location.endswith('/admin/definir-senha'))
        self.assertIn('Definir senha', pessoa.get('/admin/definir-senha').text)
        with pessoa.session_transaction() as sessao:
            token = sessao['_csrf_token']
        enviar = lambda a, b: pessoa.post('/admin/definir-senha', data=dict(csrf_token=token, senha=a, confirmar=b))
        self.assertEqual(enviar('curta', 'curta').status_code, 400)
        self.assertEqual(enviar('senha-nova-1', 'senha-nova-2').status_code, 400)
        self.assertEqual(enviar('senha-nova-1', 'senha-nova-1').status_code, 302)
        self.assertTrue(self.bancos.check_password_hash(self._usuario(email)['senha_hash'], 'senha-nova-1'))
        self.assertEqual(pessoa.get('/admin/definir-senha').location, '/')
        self.assertIn('/admin/login', self.app.test_client().get('/admin/definir-senha').location)
        # O link é de uso único.
        self.assertNotIn('definir-senha', self.app.test_client().get(
            '/admin/redefinir-senha/' + novo['token_ativacao']).headers.get('Location', ''))

    def test_favicon_abre_sem_login(self):
        cliente = self.app.test_client()
        icone = cliente.get('/favicon.ico')
        self.addCleanup(icone.close)
        self.assertEqual(icone.status_code, 200)
        self.assertEqual(icone.data[:4], b'\x00\x00\x01\x00')

    def test_master_edita_nome_e_email(self):
        with closing(self.bancos.get_db_connection()) as conn, conn:
            uid = conn.execute("INSERT INTO usuarios(nome,email,senha_hash,ativo,token_ativacao) VALUES('Ana','ana@example.invalid','x',1,'tok')").lastrowid
            em_uso, mestre = (conn.execute('SELECT email FROM usuarios WHERE id=?', (i,)).fetchone()[0]
                              for i in (self.operador_id, self.master_id))

        def limpar():
            with closing(self.bancos.get_db_connection()) as conn, conn:
                conn.execute('DELETE FROM usuarios WHERE id=?', (uid,))
        self.addCleanup(limpar)

        def editar(cliente, user_id=uid, **dados):
            self.seguranca._rate_limit_store.clear()
            cliente.get('/cnpj')
            with cliente.session_transaction() as sessao:
                token = sessao['_csrf_token']
            return cliente.post('/admin/usuarios/editar', data={'csrf_token': token, 'user_id': user_id, **dados})

        def linha(user_id=uid):
            with closing(self.bancos.get_db_connection()) as conn:
                return tuple(conn.execute('SELECT nome,email,token_ativacao FROM usuarios WHERE id=?', (user_id,)).fetchone())
        self.addCleanup(self.seguranca._rate_limit_store.clear)
        master = self._cliente_logado(self.master_id, True)
        self.assertEqual(editar(self._cliente_logado(self.operador_id), nome='X', email='x@example.invalid').status_code, 403)
        for dados in (dict(nome='', email='ana@example.invalid'), dict(nome='Ana', email='invalido'),
                      dict(nome='Ana', email=em_uso.upper())):
            self.assertIn('erro=', editar(master, **dados).location)
        self.assertEqual(linha(), ('Ana', 'ana@example.invalid', 'tok'))
        self.assertIn('erro=', editar(master, self.master_id, nome='X', email='x@example.invalid').location)
        self.assertEqual(linha(self.master_id)[1], mestre)
        self.assertIn('sucesso=', editar(master, nome=' Ana  Lima ', email='ana@example.invalid').location)
        self.assertEqual(linha(), ('Ana Lima', 'ana@example.invalid', 'tok'))
        self.assertIn('sucesso=', editar(master, nome='Ana Lima', email='Nova.Ana@Example.invalid').location)
        self.assertEqual(linha(), ('Ana Lima', 'nova.ana@example.invalid', None))

    def test_admin_liga_cada_permissao_ao_salvar_da_linha(self):
        with patch.object(self.bancos, 'SERVIDORES', {'DB01': {'ip': '192.0.2.1', 'porta_fb': '3050'}}), \
                patch.object(self.bancos, 'ler_databases_conf_remoto_estruturado', return_value={'ok': False, 'erro': 'x'}), \
                patch.object(self.bancos, 'obter_dados_servidor_linux', return_value=([], 0, [])):
            html = self._cliente_logado(self.master_id, True).get('/admin').text
        formulario = f'permissoes_{self.operador_id}'
        self.assertEqual(html.count(f'id="{formulario}"'), 1)
        for chave in self.bancos.PERMISSOES_DISPONIVEIS:
            self.assertRegex(html, rf'form="{formulario}" name="{chave}"')

    def test_cadastro_de_usuario_delegado(self):
        def limpar():
            with closing(self.bancos.get_db_connection()) as conn, conn:
                conn.execute("DELETE FROM usuarios WHERE email LIKE 'delegado-%'")
        self.addCleanup(limpar)
        operador = self._cliente_logado(self.operador_id)
        self.assertEqual(operador.get('/admin/usuarios/novo').status_code, 403)
        self.assertEqual(self._novo_usuario(operador, nome='X', email='delegado-0@example.invalid').status_code, 403)
        self.addCleanup(self._permitir, perm_usuarios=0, perm_rtc_firebird=0)
        self._permitir(perm_usuarios=1, perm_rtc_firebird=1)
        tela = operador.get('/admin/usuarios/novo').text
        self.assertIn('name="perm_rtc_firebird"', tela)
        self.assertNotIn('name="perm_usuarios"', tela)
        self.assertNotIn('name="perm_gestao_bancos"', tela)
        for proibida in ('perm_usuarios', 'perm_gestao_bancos'):
            r = self._novo_usuario(operador, nome='X', email='delegado-1@example.invalid', **{proibida: '1'})
            self.assertEqual(r.status_code, 403)
        self.assertIsNone(self._usuario('delegado-1@example.invalid'))
        # Sem e-mail, o link aparece para ser enviado de outra forma. eh_master no formulário é ignorado.
        with patch.object(self.bancos.smtplib, 'SMTP', side_effect=OSError('segredo-smtp')):
            r = self._novo_usuario(operador, nome='Y', email='delegado-2@example.invalid', perm_rtc_firebird='1', eh_master='1')
        novo = self._usuario('delegado-2@example.invalid')
        self.assertEqual(novo['eh_master'], 0)
        self.assertIn('/admin/redefinir-senha/' + novo['token_ativacao'], r.text)
        self.assertNotIn('segredo-smtp', r.text)
        # Cadastrar não dá acesso às demais ações de gestão.
        self.assertEqual(operador.get('/admin').status_code, 403)

    def test_rtc_aliases_do_servidor(self):
        cliente = self._cliente_logado(self.master_id, True)
        bancos = [dict(alias=a, arquivo_existe=e, caminho='/opt/segredo.fdb') for a, e in [('ZETA',1),('alfa',1),('SEM',0)]]
        with patch.object(self.bancos,'SERVIDORES',{'DB01':dict(ip='192.0.2.5')}), patch.object(
                self.bancos,'obter_dados_servidor_linux',return_value=(bancos,0,[])) as coleta, patch.object(
                self.bancos,'carregar_lojas_clientes',return_value={'ZETA':[{'loj_fantasia':'Loja Zeta'}]}):
            r = self._rtc_post(cliente, acao='aliases', servidor='DB01')
            self.assertEqual(r.get_json(), {'aliases':[{'alias':'alfa','nome':''},{'alias':'ZETA','nome':'Loja Zeta'}]})
            self.assertEqual(self._rtc_post(cliente, acao='aliases', servidor='Outro').status_code, 400)
            coleta.side_effect = OSError('senha interna')
            r = self._rtc_post(cliente, acao='aliases', servidor='DB01')
            self.assertEqual(r.status_code, 400)
            self.assertNotIn('senha interna', r.text)

    def test_rtc_historico_identifica_usuario(self):
        import rtc_firebird as fb
        import rtc_historico
        cliente = self._cliente_logado(self.master_id, True)
        with closing(self.bancos.get_db_connection()) as conn, conn:
            conn.execute('DROP TABLE IF EXISTS rtc_atualizacoes')
            # Tabela da versão anterior, sem empresa e com um registro.
            conn.execute(rtc_historico.SCHEMA.replace(', empresa TEXT', ''))
            conn.execute("INSERT INTO rtc_atualizacoes (instante,usuario_id,nome,email,acao,situacao,codigos) "
                         "VALUES (1,1,'Antigo','antigo@example.invalid','aplicar','concluída','[]')")
        base = dict(fonte='svrs', dia='2026-12-29')
        gravar = dict(base, acao='aplicar', banco='LOJA', codigos=['200001'], senha='segredo-fb',
                      empresa='  Mercado Alfa ')
        r = self._rtc_post(cliente, acao='listar', **base).get_json()
        self.assertEqual((r['linhas'], r['local']), ([], None))
        self.assertEqual([(h['nome'], h['empresa']) for h in r['historico']], [('Antigo', None)])
        with patch.object(fb,'executar') as executar:
            executar.return_value = {'verificado': 123.5}
            self._rtc_post(cliente, acao='sincronizar', **base)
            executar.return_value = {'aplicados': ['200001'], 'destino': '192.0.2.9:3050'}
            self.assertEqual(self._rtc_post(cliente, **gravar).status_code, 200)
            executar.side_effect = fb.Aviso('Comparação expirada')
            self.assertEqual(self._rtc_post(cliente, **gravar).status_code, 400)
            executar.side_effect = RuntimeError('queda no commit')
            self.assertEqual(self._rtc_post(cliente, **gravar).status_code, 400)
            executar.side_effect = None
            executar.return_value = {'linhas': [], 'local': {'verificado': 123.5}}
            r = self._rtc_post(cliente, acao='listar', **base).get_json()
        self.assertEqual(r['autor']['email'], 'master-val@example.invalid')
        self.assertEqual(r['historico'].pop()['nome'], 'Antigo')
        self.assertEqual([h['empresa'] for h in r['historico']], ['Mercado Alfa', 'Mercado Alfa', None])
        self.assertEqual([(h['acao'],h['situacao'],h['destino']) for h in r['historico']],
                         [('aplicar','não confirmada',None), ('aplicar','concluída','192.0.2.9:3050'),
                          ('sincronizar','concluída',None)])
        self.assertEqual({h['email'] for h in r['historico']}, {'master-val@example.invalid'})
        self.assertNotIn('segredo-fb', str(r))
        # Sem conseguir registrar o autor, a gravação não começa.
        with patch.object(fb,'executar') as executar, patch('rtc_historico.registrar', side_effect=OSError):
            self.assertEqual(self._rtc_post(cliente, **gravar).status_code, 400)
            executar.assert_not_called()

    def test_rtc_publica_menu_e_cache(self):
        cliente = self.app.test_client()
        resposta = cliente.get('/rtc')
        self.assertEqual(resposta.status_code, 200)
        html = resposta.get_data(as_text=True)
        self.assertRegex(html, r'<a href="/rtc"[^>]*aria-current="page">RTC</a>')
        self.assertIn('https://notas-de-credito-e-debito.vercel.app/', html)
        self.assertNotIn('window.__DATA__', html)
        self.assertLess(len(resposta.data), 200_000)
        self.assertEqual(len(set(re.findall(r'data-view="([^"]+)"', html))), 11)
        outra = cliente.get('/cnpj').get_data(as_text=True)
        self.assertRegex(outra, r'<a href="/rtc"[^>]*>RTC</a>')
        self.assertNotRegex(outra, r'href="/rtc"[^>]*aria-current')
        js = (ROOT_DIR / 'static' / 'rtc.js').read_text(encoding='utf-8')
        for arquivo, origem in [('rtc.css', html), ('rtc.js', html), ('rtc_dados.json', js)]:
            with self.subTest(arquivo=arquivo):
                url = re.search(r'/static/' + re.escape(arquivo) + r'\?v=[\w.-]+', origem)
                self.assertIsNotNone(url)
                with cliente.get(url[0]) as recurso:
                    self.assertEqual(recurso.status_code, 200)
                    etag = recurso.headers['ETag']
                    if arquivo.endswith('.json'):
                        self.assertEqual(len(recurso.get_json()['rows']), 10516)
                with cliente.get(url[0], headers={'If-None-Match': etag}) as repetida:
                    self.assertEqual(repetida.status_code, 304)

    def test_rota_validador_e_arquivos_antigos_removidos_404(self):
        self.assertFalse((ROOT_DIR / 'validador.py').exists())
        self.assertFalse((ROOT_DIR / 'templates' / 'validador.html').exists())
        self.assertFalse((ROOT_DIR / 'static' / 'validador.js').exists())
        self.assertFalse((ROOT_DIR / 'static' / 'validador.css').exists())

        visitante = self.app.test_client()
        operador = self._cliente_logado(self.operador_id, eh_master=False)
        master = self._cliente_logado(self.master_id, eh_master=True)

        for nome, cliente in (('anonimo', visitante), ('operador', operador), ('master', master)):
            with self.subTest(perfil=nome):
                self.assertEqual(cliente.get('/validador').status_code, 404)
                self.assertEqual(cliente.get('/static/validador.js').status_code, 404)

        bancos_fonte = (ROOT_DIR / 'bancos.py').read_text(encoding='utf-8')
        for termo in ('configurar_validador', 'modo_validador', 'perm_validador', 'from validador'):
            self.assertNotIn(termo, bancos_fonte)

    def _assert_validador_presente(self, html):
        self.assertIn('id="validadorPill"', html)
        self.assertIn('id="preChaveInput"', html)
        self.assertIn('maxlength="6"', html)
        self.assertIn('id="validadorSenhaBtn"', html)
        self.assertIn('id="senhaHojeValor"', html)
        self.assertIn('id="validadorModal"', html)
        self.assertIn('class="app-modal"', html)
        self.assertIn('id="chaveValor"', html)
        self.assertIn('id="validadorModalFechar"', html)
        self.assertIn('<script type="module">', html)
        self.assertIn('function calcularSenhaDiaria(ano, mes, dia)', html)
        self.assertNotIn('href="/validador"', html)

    def test_visitante_em_pagina_publica_e_login_ve_validador_sem_controles_restritos(self):
        visitante = self.app.test_client()
        inativo = self._cliente_logado(self.inativo_id, eh_master=False)
        for perfil, cliente, rota in (
            ('anonimo', visitante, '/cnpj'),
            ('anonimo', visitante, '/admin/login'),
            ('inativo', inativo, '/cnpj'),
        ):
            with self.subTest(perfil=perfil, rota=rota):
                resp = cliente.get(rota)
                self.assertEqual(resp.status_code, 200)
                html = resp.text
                self._assert_validador_presente(html)
                self.assertNotIn('<summary class="btn">Gerenciar</summary>', html)
                self.assertNotIn('action="/admin/logout"', html)
                self.assertNotIn('Meu perfil', html)
                destino_login = '/admin/login' if rota == '/admin/login' else '/admin/login?next=/cnpj'
                self.assertIn(f'href="{destino_login}"', html)

    def test_operador_sem_flags_e_master_recebem_pill_modal_e_controles_logados(self):
        for uid, is_master in ((self.operador_id, False), (self.master_id, True)):
            with self.subTest(uid=uid, master=is_master):
                cliente = self._cliente_logado(uid, eh_master=is_master)
                resp = cliente.get('/cnpj')
                self.assertEqual(resp.status_code, 200)
                html = resp.text
                self._assert_validador_presente(html)
                self.assertIn('<summary class="btn">Gerenciar</summary>', html)
                self.assertIn('action="/admin/logout"', html)

        self.assertNotIn('<style>', MENU_PATH.read_text(encoding='utf-8'))
        menu_css = (ROOT_DIR / 'static' / 'menu_navegacao.css').read_text(encoding='utf-8')
        self.assertIn('.validador-pill', menu_css)
        self.assertIn('.validador-senha-pill.copiado #senhaHojeValor', menu_css)
        self.assertIn('transition-property: opacity;', menu_css)

    def test_sem_termos_herdados_botao_gerar_ou_tabela_mensal(self):
        menu_text = MENU_PATH.read_text(encoding='utf-8')
        js_text = JS_PATH.read_text(encoding='utf-8')
        for conteudo in (menu_text, js_text):
            for termo_proibido in (
                'Info-V',
                'Validador Info',
                'btnGerar',
                'Gerar Chave',
                'tabelaMensal',
                'mesSelect',
                'anoSelect',
                'tabelaCorpo',
                'alert-success',
                'perm_validador',
            ):
                self.assertNotIn(termo_proibido, conteudo)

    def test_quatro_funcoes_exatas_e_contrato_node(self):
        js_text = JS_PATH.read_text(encoding='utf-8')
        self.assertTrue(js_text.startswith(FUNCOES_ORIGINAIS), 'As 4 funções originais devem permanecer idênticas')

        res_check = subprocess.run(['node', '--check', str(JS_PATH)], capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(res_check.returncode, 0, f"Erro de sintaxe em validador_script.js:\n{res_check.stderr}")

        res_run = subprocess.run(['node', str(RUNNER_PATH), str(JS_PATH)], capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(res_run.returncode, 0, f"Falha nos testes JS do Validador:\n{res_run.stderr}\n{res_run.stdout}")
        self.assertEqual(res_run.stdout.strip(), 'OK')


if __name__ == '__main__':
    unittest.main()
