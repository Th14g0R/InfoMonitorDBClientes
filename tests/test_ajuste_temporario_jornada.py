"""Exercita /horarios com app real e banco descartável."""

from contextlib import closing
from html.parser import HTMLParser
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4


class CabecalhoEquipe(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.colunas = []
        self.linhas = []
        self.equipe = False
        self.texto = None
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        if tag == 'table':
            self.equipe = dict(attrs).get('id') == 'tabela-equipe'
        if tag == 'tr' and self.equipe:
            self.linha = []
        if tag in ('th', 'td') and self.equipe:
            self.texto = []

    def handle_data(self, data):
        if self.texto is not None:
            self.texto.append(data)

    def handle_endtag(self, tag):
        if tag == 'th' and self.texto is not None:
            self.colunas.append(' '.join(''.join(self.texto).split()).removesuffix(' ↕'))
            self.texto = None
        if tag == 'td' and self.texto is not None:
            self.linha.append(' '.join(''.join(self.texto).split()))
            self.texto = None
        if tag == 'tr' and self.equipe and self.linha:
            self.linhas.append(self.linha)
        if tag == 'table':
            self.equipe = False


if __name__ != '__main__':
    class AjusteTemporarioIsoladoTest(unittest.TestCase):
        def test_integracao_horarios(self):
            arquivo = Path(__file__).resolve()
            resultado = subprocess.run(
                [sys.executable, '-B', str(arquivo), '-v'],
                cwd=arquivo.parents[1], capture_output=True, text=True, timeout=90,
            )
            self.assertEqual(resultado.returncode, 0, resultado.stdout + resultado.stderr)
else:
    class AjusteTemporarioTest(unittest.TestCase):
        rota = '/horarios/ajuste_jornada'
        csrf = {'csrf_token': 'csrf-qa'}
        padrao = [('08:00', '12:00'), ('13:00', '17:00')]
        ajustado = [('09:00', '12:30'), ('14:00', '18:00')]
        segunda = '2026-12-14'
        sexta = '2026-12-18'
        sabado = '2026-12-19'
        domingo = '2026-12-20'
        proxima_segunda = '2026-12-21'

        @classmethod
        def setUpClass(cls):
            sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
            dados = Path(tempfile.gettempdir()) / f'horarios-ajuste-{uuid4().hex}'
            dados.mkdir()
            cls.addClassCleanup(shutil.rmtree, dados)
            ambiente = patch.dict(os.environ, {
                'DATA_DIR': str(dados), 'PYTHON_DOTENV_DISABLED': '1',
                'SECRET_KEY': 'somente-testes-' + 'x' * 64, 'SERVIDORES_CONFIG': '{}',
                'ADMIN_MASTER_EMAIL': '', 'ADMIN_MASTER_PASSWORD': '',
                'SESSION_COOKIE_SECURE': '0', 'PUBLIC_HORARIOS': '1',
            })
            ambiente.start()
            cls.addClassCleanup(ambiente.stop)
            with patch('apscheduler.schedulers.background.BackgroundScheduler.start'):
                from InfoMonitorDBClientes import app
                import bancos
                import horarios
                import escalas
                import seguranca
            cls.app = app
            cls.app.testing = True
            cls.bancos = bancos
            cls.horarios = horarios
            cls.escalas = escalas
            cls.seguranca = seguranca

        def setUp(self):
            with self.seguranca._rate_limit_lock:
                self.seguranca._rate_limit_store.clear()
            self.ana = self.funcionario('Ana Jornada QA')
            self.bruno = self.funcionario('Bruno Jornada QA')
            self.gestor = self.cliente(permissao=True)

        def funcionario(self, nome):
            with closing(self.horarios.get_db()) as conn, conn:
                jornada = conn.execute("""INSERT INTO jornadas
                    (descricao,manha_inicio,manha_fim,almoco_inicio,almoco_fim,tarde_inicio,tarde_fim)
                    VALUES ('08:00 às 17:00 (Almoço 12-13)','08:00','12:00','12:00','13:00','13:00','17:00')""").lastrowid
                id_ = conn.execute(
                    'INSERT INTO funcionarios (nome,jornada_id) VALUES (?,?)', (nome, jornada),
                ).lastrowid
            self.addCleanup(self.excluir_funcionario, id_, jornada)
            return id_

        def excluir_funcionario(self, id_, jornada):
            with closing(self.horarios.get_db()) as conn, conn:
                conn.execute('DELETE FROM funcionarios WHERE id=?', (id_,))
                conn.execute('DELETE FROM jornadas WHERE id=?', (jornada,))

        def cliente(self, permissao=False, master=False):
            with closing(self.bancos.get_db_connection()) as conn, conn:
                id_ = conn.execute(
                    'INSERT INTO usuarios (nome,email,senha_hash,ativo,eh_master,perm_horarios) VALUES (?,?,?,1,?,?)',
                    ('Horários QA', f'{uuid4().hex}@qa.invalid', 'sessao-teste', master, permissao),
                ).lastrowid
            cliente = self.app.test_client()
            with cliente.session_transaction() as sessao:
                sessao.update(logged_in=True, user_id=id_, _csrf_token='csrf-qa')
            return cliente

        def cobertura(self, dia, funcionario=None):
            with closing(self.horarios.get_db()) as conn:
                linhas = self.escalas.intervalos_cobertura(conn, dia)
            pessoa = self.ana if funcionario is None else funcionario
            return {id_: intervalos for id_, _, _, intervalos in linhas}[pessoa]

        def cadastro(self):
            with closing(self.horarios.get_db()) as conn:
                return tuple(conn.execute('SELECT * FROM funcionarios WHERE id=?', (self.ana,)).fetchone())

        def test_cabecalho_tef_dom_abreviado_na_tabela_de_equipe(self):
            resposta = self.gestor.get('/horarios')
            self.assertEqual(resposta.status_code, 200)
            tabela = CabecalhoEquipe(resposta.get_data(as_text=True))
            self.assertIn('TEF (Dom)', tabela.colunas)
            self.assertNotIn('Sobreaviso TEF (Dom)', tabela.colunas)
            linha = next(linha for linha in tabela.linhas if 'Ana Jornada QA' in linha)
            self.assertEqual(linha[tabela.colunas.index('Equipe')], 'Amarela')
            jornada = linha[tabela.colunas.index('Jornada / Horário')]
            self.assertNotIn('almoço', jornada.casefold())
            for horario in ('08:00', '17:00', '12-13'):
                self.assertIn(horario, jornada)

        def dados(self, **alteracoes):
            return {
                **self.csrf, 'funcionario_id': self.ana, 'data_inicio': self.segunda,
                'data_fim': self.segunda, 'entrada': '09:00', 'saida': '18:00',
                'almoco_inicio': '12:30', 'almoco_fim': '14:00',
                'motivo': 'Ajuste QA individual', **alteracoes,
            }

        def ajustes(self):
            with closing(self.horarios.get_db()) as conn:
                return [linha[0] for linha in conn.execute(
                    'SELECT id FROM ajustes_jornada WHERE funcionario_id=? ORDER BY id', (self.ana,),
                )]

        def criar(self, **alteracoes):
            resposta = self.gestor.post(self.rota, data=self.dados(**alteracoes))
            self.assertEqual(resposta.status_code, 302, resposta.get_data(as_text=True))
            self.assertTrue(resposta.location.endswith('/horarios#secao-ajustes-jornada'))
            self.assertEqual(len(self.ajustes()), 1)
            return self.ajustes()[0]

        def recusar_ajuste(self, **alteracoes):
            anterior = self.ajustes()
            with self.gestor.session_transaction() as sessao:
                sessao.pop('_flashes', None)
            resposta = self.gestor.post(self.rota, data=self.dados(**alteracoes))
            self.assertEqual(resposta.status_code, 302, resposta.get_data(as_text=True))
            self.assertTrue(resposta.location.endswith('/horarios#secao-ajustes-jornada'))
            with self.gestor.session_transaction() as sessao:
                self.assertTrue(any(categoria == 'danger' for categoria, _ in sessao.get('_flashes', [])))
            self.assertEqual(self.ajustes(), anterior)

        def test_ajuste_de_um_dia_remocao_e_cadastro_intocado(self):
            cadastro = self.cadastro()
            ajuste = self.criar()
            html = self.gestor.get('/horarios?data_cobertura=2026-12-14').get_data(as_text=True)
            self.assertIn(f'data-ajuste-id="{ajuste}"', html)
            self.assertIn('/horarios/excluir_ajuste_jornada/' + str(ajuste), html)
            self.assertEqual(self.cobertura(self.segunda), self.ajustado)
            self.assertEqual(self.cobertura('2026-12-15'), self.padrao)
            self.assertEqual(self.cobertura(self.segunda, self.bruno), self.padrao)
            self.assertEqual(self.cadastro(), cadastro)
            resposta = self.gestor.post(f'/horarios/excluir_ajuste_jornada/{ajuste}', data=self.csrf)
            self.assertEqual(resposta.status_code, 302)
            self.assertEqual(self.ajustes(), [])
            self.assertEqual(self.cobertura(self.segunda), self.padrao)
            self.assertEqual(self.cadastro(), cadastro)

        def test_intervalo_inclusivo_sem_almoco_nao_altera_fim_de_semana(self):
            with closing(self.horarios.get_db()) as conn, conn:
                conn.execute("""INSERT INTO escala_sabado (data_sabado,cor_equipe,funcionario_id,horario)
                    VALUES (?,'Amarela',?,'08:00 - 11:00')""", (self.sabado, self.ana))
            self.criar(data_inicio=self.sexta, data_fim=self.proxima_segunda,
                       almoco_inicio='', almoco_fim='')
            for dia in (self.sexta, self.proxima_segunda):
                self.assertEqual(self.cobertura(dia), [('09:00', '18:00')])
            self.assertEqual(self.cobertura('2026-12-17'), self.padrao)
            self.assertEqual(self.cobertura('2026-12-22'), self.padrao)
            self.assertEqual(self.cobertura(self.sabado), [('08:00', '11:00')])
            self.assertEqual(self.cobertura(self.domingo), [])

        def test_rejeita_sobreposicao_e_dados_invalidos(self):
            self.criar(data_fim='2026-12-16')
            self.recusar_ajuste(data_inicio='2026-12-16', data_fim='2026-12-17')
            for alteracoes in (
                {'data_inicio': self.domingo, 'data_fim': self.sabado},
                {'data_inicio': self.sabado, 'data_fim': self.domingo},
                {'data_inicio': self.sexta, 'data_fim': self.sexta, 'saida': '08:00'},
                {'data_inicio': self.sexta, 'data_fim': self.sexta, 'almoco_fim': ''},
                {'data_inicio': self.sexta, 'data_fim': self.sexta, 'almoco_inicio': '08:00'},
            ):
                with self.subTest(alteracoes=alteracoes):
                    self.recusar_ajuste(**alteracoes)

        def test_auth_e_csrf_em_criacao_e_remocao(self):
            visitante = self.app.test_client()
            with visitante.session_transaction() as sessao:
                sessao['_csrf_token'] = self.csrf['csrf_token']
            sem_permissao = self.cliente()
            for cliente, codigo in ((visitante, 302), (sem_permissao, 403)):
                resposta = cliente.post(self.rota, data=self.dados())
                self.assertEqual(resposta.status_code, codigo)
                if codigo == 302:
                    self.assertIn('/admin/login', resposta.location)
            dados = self.dados()
            dados.pop('csrf_token')
            self.assertEqual(self.gestor.post(self.rota, data=dados).status_code, 400)
            self.assertEqual(self.ajustes(), [])
            master = self.cliente(master=True)
            resposta = master.post(self.rota, data=self.dados())
            self.assertEqual(resposta.status_code, 302)
            (ajuste,) = self.ajustes()
            rota = f'/horarios/excluir_ajuste_jornada/{ajuste}'
            self.assertEqual(visitante.post(rota, data=self.csrf).status_code, 302)
            self.assertEqual(sem_permissao.post(rota, data=self.csrf).status_code, 403)
            self.assertEqual(self.gestor.post(rota, data={}).status_code, 400)
            self.assertEqual(self.ajustes(), [ajuste])

        def troca(self, dia):
            return self.gestor.post('/horarios/registrar_troca', data={
                **self.csrf, 'data_sabado': dia, 'substituido_id': self.ana,
                'substituto_id': self.bruno, 'motivo': 'Troca QA',
            })

        def substituicao(self, titular, substituto, dia):
            return self.gestor.post('/horarios/substituicao_periodo', data={
                **self.csrf, 'titular_id': titular, 'substituto_id': substituto,
                'data_inicio': dia, 'data_fim': dia, 'motivo': 'Substituição QA',
            })

        def test_conflito_com_troca_nos_dois_sentidos(self):
            self.assertEqual(self.troca(self.segunda).status_code, 302)
            self.recusar_ajuste()
            self.criar(data_inicio=self.sexta, data_fim=self.sexta)
            self.assertEqual(self.troca(self.sexta).status_code, 400)
            self.assertEqual(self.cobertura(self.sexta), self.ajustado)

        def test_conflito_com_substituicao_como_titular_e_substituto(self):
            terca = '2026-12-15'
            self.assertEqual(self.substituicao(self.ana, self.bruno, self.segunda).status_code, 302)
            self.assertEqual(self.substituicao(self.bruno, self.ana, terca).status_code, 302)
            self.recusar_ajuste()
            self.recusar_ajuste(data_inicio=terca, data_fim=terca)
            self.criar(data_inicio=self.sexta, data_fim=self.sexta)
            self.assertEqual(self.substituicao(self.ana, self.bruno, self.sexta).status_code, 400)
            self.assertEqual(self.substituicao(self.bruno, self.ana, self.sexta).status_code, 400)

        def test_ausencia_e_feriados_locais_prevalecem_na_cobertura(self):
            quarta, quinta = '2026-12-16', '2026-12-17'
            self.criar(data_fim=self.sexta)
            def limpar_eventos():
                with closing(self.horarios.get_db()) as conn, conn:
                    conn.execute("""DELETE FROM evento_participantes
                        WHERE evento_id IN (SELECT id FROM eventos WHERE nome IN ('Feriado QA','Plantão QA'))""")
                    conn.execute("DELETE FROM eventos WHERE nome IN ('Feriado QA','Plantão QA')")
            self.addCleanup(limpar_eventos)
            with closing(self.horarios.get_db()) as conn, conn:
                conn.execute("""INSERT INTO ausencias
                    (funcionario_id,motivo,data_inicio,data_fim,hora_inicio,hora_fim)
                    VALUES (?,'Ausência QA',?,?,'10:00','11:00')""", (self.ana, quarta, quarta))
                conn.execute("""INSERT INTO eventos (data_evento,nome,tipo)
                    VALUES (?,'Feriado QA','feriado_sem_expediente')""", (quinta,))
                plantao = conn.execute("""INSERT INTO eventos (data_evento,nome,tipo,hora_inicio,hora_fim)
                    VALUES (?,'Plantão QA','feriado_escala_reduzida','08:00','10:00')""", (self.sexta,)).lastrowid
                conn.execute('INSERT INTO evento_participantes(evento_id,funcionario_id) VALUES (?,?)',
                             (plantao, self.ana))

            def faixas_ana(dia):
                return {bloco['faixa'] for bloco in self.horarios.calcular_cobertura_diaria(dia)
                        if any(pessoa['nome'] == 'Ana Jornada QA' for pessoa in bloco['atendentes'])}

            quarta_faixas = faixas_ana(quarta)
            self.assertIn('09:30 - 10:00', quarta_faixas)
            self.assertNotIn('10:00 - 10:30', quarta_faixas)
            self.assertNotIn('10:30 - 11:00', quarta_faixas)
            self.assertIn('11:00 - 11:30', quarta_faixas)
            self.assertNotIn('12:30 - 13:00', quarta_faixas)
            self.assertIn('14:00 - 14:30', quarta_faixas)
            self.assertEqual(faixas_ana(quinta), set())
            self.assertEqual(faixas_ana(self.sexta), {
                '08:00 - 08:30', '08:30 - 09:00', '09:00 - 09:30', '09:30 - 10:00',
            })


    unittest.main()
