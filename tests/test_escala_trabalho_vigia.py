"""Testes de integração da Escala de Trabalho, com banco e dados descartáveis."""

from contextlib import closing
from copy import deepcopy
from datetime import datetime
from io import BytesIO
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from uuid import uuid4
from unittest.mock import patch

RAIZ = Path(__file__).resolve().parents[1]
API = '/api/escala'


if __name__ != '__main__':
    class EscalaEmProcessoIsoladoTest(unittest.TestCase):
        def test_api_escala(self):
            # A aplicação lê DATA_DIR e inicializa SQLite no import. O processo
            # filho também impede que esses módulos afetem os demais testes.
            resultado = subprocess.run(
                [sys.executable, '-B', str(Path(__file__).resolve()), '-v'],
                cwd=RAIZ, capture_output=True, text=True, timeout=90,
            )
            self.assertEqual(resultado.returncode, 0, resultado.stdout + resultado.stderr)
else:
    class EscalaApiTest(unittest.TestCase):
        @classmethod
        def setUpClass(cls):
            sys.path.insert(0, str(RAIZ))
            cls.dados = Path(tempfile.gettempdir()) / f'escala-api-{uuid4().hex}'
            cls.dados.mkdir()
            cls.addClassCleanup(shutil.rmtree, cls.dados)
            ambiente = patch.dict(os.environ, {
                'DATA_DIR': str(cls.dados),
                'PYTHON_DOTENV_DISABLED': '1',
                'SECRET_KEY': 'escala-tests-' + 'a' * 64,
                'SERVIDORES_CONFIG': '{}',
                'ADMIN_MASTER_EMAIL': '',
                'ADMIN_MASTER_PASSWORD': '',
                'SESSION_COOKIE_SECURE': '0',
            })
            ambiente.start()
            cls.addClassCleanup(ambiente.stop)
            with patch('apscheduler.schedulers.background.BackgroundScheduler.start'):
                from InfoMonitorDBClientes import app
                import bancos
                import seguranca
            cls.app = app
            cls.app.config['TESTING'] = True
            cls.bancos = bancos
            cls.seguranca = seguranca

        def setUp(self):
            with self.seguranca._rate_limit_lock:
                self.seguranca._rate_limit_store.clear()
            self.visitante = self.app.test_client()

        def autenticar(self, master=False, horarios=False):
            cliente = self.app.test_client()
            with closing(self.bancos.get_db_connection()) as conn, conn:
                uid = conn.execute(
                    'INSERT INTO usuarios (nome, email, senha_hash, eh_master, ativo, perm_horarios) '
                    'VALUES (?, ?, ?, ?, 1, ?)',
                    ('QA', f'{self._testMethodName}-{master}-{horarios}@example.invalid',
                     'sessao-de-teste', master, horarios),
                ).lastrowid
            with cliente.session_transaction() as sessao:
                sessao.update(logged_in=True, user_id=uid, eh_master=master, _csrf_token='qa-token')
            return cliente, {'X-CSRF-Token': 'qa-token'}

        def estado(self):
            resposta = self.visitante.get(API)
            self.assertEqual(resposta.status_code, 200, resposta.get_data(as_text=True))
            return resposta.get_json()

        def salvar(self, cliente, headers, estado):
            resposta = cliente.put(API, json=estado, headers=headers)
            self.assertEqual(resposta.status_code, 200, resposta.get_data(as_text=True))
            salvo = resposta.get_json()
            self.assertEqual(salvo['v'], 2)
            self.assertEqual(salvo['semanas'], estado['semanas'])
            atualizado = datetime.fromisoformat(salvo['atualizado'])
            if estado['atualizado']:
                self.assertGreater(atualizado, datetime.fromisoformat(estado['atualizado']))
            self.assertEqual(self.estado(), salvo)
            return salvo

        def test_00_get_publico_retorna_padrao_v2_direto(self):
            self.assertEqual(self.visitante.get('/escala').status_code, 200)
            estado = self.estado()
            self.assertEqual(estado['v'], 2)
            self.assertEqual(estado['inicio'], '2026-12-19')
            self.assertEqual(estado['equipes']['verde']['membros'][0], 'Bruno')
            self.assertEqual(estado['equipes']['amarela']['membros'][0], 'Anndro')
            self.assertIn('atualizado', estado)

        def test_put_anonimo_negado(self):
            anterior = self.estado()
            with self.visitante.session_transaction() as sessao:
                sessao['_csrf_token'] = 'qa-token'
            resposta = self.visitante.put(API, json=anterior, headers={'X-CSRF-Token': 'qa-token'})
            self.assertIn(resposta.status_code, (401, 403))
            self.assertEqual(self.estado(), anterior)

        def test_put_sem_permissao_negado(self):
            cliente, headers = self.autenticar()
            anterior = self.estado()
            resposta = cliente.put(API, json=anterior, headers=headers)
            self.assertEqual(resposta.status_code, 403)
            self.assertEqual(self.estado(), anterior)

        def test_put_exige_csrf_valido(self):
            cliente, _ = self.autenticar(master=True)
            anterior = self.estado()
            for headers in ({}, {'X-CSRF-Token': 'incorreto'}):
                with self.subTest(headers=headers):
                    resposta = cliente.put(API, json=anterior, headers=headers)
                    self.assertIn(resposta.status_code, (400, 403))
                    self.assertEqual(self.estado(), anterior)

        def test_put_master_e_conflito_com_cliente_desatualizado(self):
            cliente, headers = self.autenticar(master=True)
            anterior = self.estado()
            salvo = self.salvar(cliente, headers, {**anterior, 'semanas': 14})
            resposta = cliente.put(API, json={**anterior, 'semanas': 15}, headers=headers)
            self.assertEqual(resposta.status_code, 409, resposta.get_data(as_text=True))
            self.assertEqual(self.estado(), salvo)

        def test_put_com_permissao_horarios(self):
            cliente, headers = self.autenticar(horarios=True)
            anterior = self.estado()
            self.salvar(cliente, headers, {**anterior, 'semanas': 16})

        def test_put_rejeita_estado_invalido_sem_alterar_dados(self):
            cliente, headers = self.autenticar(master=True)
            anterior = self.estado()
            casos = [
                [], {**anterior, 'inicio': '19/12/2026'},
                {**anterior, 'inicio': '2027-02-30'},
                *({**anterior, 'semanas': semanas} for semanas in (1, 105, 2.5, '13', True)),
            ]
            for equipe in ('verde', 'amarela'):
                invalido = deepcopy(anterior)
                invalido['equipes'][equipe]['membros'] = 'Bruno'
                casos.append(invalido)
            for invalido in casos:
                with self.subTest(estado=invalido):
                    resposta = cliente.put(API, json=invalido, headers=headers)
                    self.assertIn(resposta.status_code, (400, 422), resposta.get_data(as_text=True))
                    self.assertEqual(self.estado(), anterior)
            resposta = cliente.put(API, data=b'{', content_type='application/json', headers=headers)
            self.assertIn(resposta.status_code, (400, 422))
            self.assertEqual(self.estado(), anterior)

        def historico(self):
            arquivo = self.dados / 'escala_trabalho.db'
            with closing(sqlite3.connect(arquivo)) as conn:
                return [json.loads(dados) for (dados,) in conn.execute(
                    'SELECT dados FROM escala_historico ORDER BY id DESC'
                )]

        def test_historico_mantem_20_versoes_e_ignora_conflito(self):
            cliente, headers = self.autenticar(master=True)
            atual = self.estado()
            versoes = []
            for semanas in range(30, 55):
                atual = self.salvar(cliente, headers, {**atual, 'semanas': semanas})
                versoes.append(atual)
            historico = self.historico()
            por_versao = {estado['atualizado']: estado['semanas'] for estado in historico}
            self.assertEqual(len(historico), 20)
            self.assertEqual(por_versao, {
                estado['atualizado']: estado['semanas'] for estado in versoes[-20:]
            })

            resposta = cliente.put(API, json=versoes[-2], headers=headers)
            self.assertEqual(resposta.status_code, 409)
            self.assertEqual(self.historico(), historico)
            self.assertEqual(self.estado(), versoes[-1])

        def test_get_feriados_publico_retorna_brasilapi_e_reutiliza_cache(self):
            feriados = [{'date': '2027-01-01', 'name': 'Confraternização Universal',
                         'type': 'national'}]
            corpo = json.dumps(feriados, ensure_ascii=False).encode('utf-8')
            with patch('urllib.request.urlopen', return_value=BytesIO(corpo)) as brasilapi:
                for _ in range(2):
                    resposta = self.visitante.get('/api/feriados/2027')
                    self.assertEqual(resposta.status_code, 200, resposta.get_data(as_text=True))
                    self.assertEqual(resposta.get_json(), feriados)

                brasilapi.assert_called_once()
                self.assertEqual(brasilapi.call_args.args[0].full_url,
                                 'https://brasilapi.com.br/api/feriados/v1/2027')

        def test_get_feriados_sem_cache_quando_brasilapi_falha(self):
            with patch('urllib.request.urlopen', side_effect=TimeoutError):
                resposta = self.visitante.get('/api/feriados/2028')
            self.assertEqual(resposta.status_code, 502, resposta.get_data(as_text=True))
            self.assertTrue(resposta.get_json()['erro'])


    unittest.main()


