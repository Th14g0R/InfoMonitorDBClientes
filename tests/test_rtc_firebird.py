from decimal import Decimal
import unittest
from unittest.mock import patch, MagicMock
import rtc_firebird as fb


class Conferencia(unittest.TestCase):
    def test_ddl_preserva_e_nao_exclui(self):
        base = {200001: (200, 'Novo texto', '60.00', '60.00', ''),
                200002: (200, 'Novo', '60.00', '60.00', '')}
        atual = {200001: [200, 'Antigo', '42.56', None, None], 999999: [999, 'Extra', None, None, None]}
        itens = fb.comparar(base, atual, {200}, 'UTF8')
        self.assertEqual([i['tipo'] for i in itens], ['alterado', 'novo', 'bloqueado'])
        self.assertEqual(itens[0]['depois'][2], '42.56')
        self.assertIsNone(itens[1]['depois'][2])
        q = MagicMock()
        fb.gravar(q, itens[:2])
        self.assertNotIn('CCT_REDUCAO', q.execute.call_args_list[0].args[0])
        self.assertIn('NULL', q.execute.call_args_list[1].args[0])
        self.assertEqual(q.execute.call_args.args[1][2], Decimal('60.00'))

    def test_bloqueios(self):
        fonte = [('200001', 'X', 60, 40, 60), ('200002', 'X', None, None, 60),
                 ('200003', 'X' * 1001, 0, 0, 0), ('510001', 'X', 0, 0, 0),
                 ('200004', 'A東', 0, 0, 0), ('200005', 'X', 100.1, 0, 0)]
        dados = fb.referencia(fonte)
        self.assertTrue(all(x['tipo'] == 'bloqueado' for x in fb.comparar(dados, {}, {200}, 'WIN1252')))

    def test_api_local(self):
        with patch.dict(fb.os.environ, {'RTC_CALCULADORA_URL':'http://localhost:8080/api/calculadora'}), patch.object(fb,'build_opener') as opener:
            abrir = opener.return_value.open
            abrir.return_value.__enter__.return_value.read.return_value = b'[{"codigo":"000001","descricao":"Teste","percentualReducaoIbsUf":0,"percentualReducaoIbsMun":0,"percentualReducaoCbs":0}]'
            base = fb.referencia(fb.catalogo('rfb','2026-12-29'))
            self.assertTrue(abrir.call_args.args[0].endswith('/classificacoes-tributarias/cbs-ibs?data=2026-12-29'))
            self.assertEqual(base[1], (0,'Teste','0.00','0.00',''))

    def test_mudanca_entre_previa_e_gravacao(self):
        servidores = {'db':dict(host='localhost',portas=[3050])}
        dados = dict(acao='comparar',servidor='db',banco='teste',porta=3050,usuario='qa',senha='fake',
                     fonte='svrs',dia='2026-12-29',charset='UTF8')
        with patch.object(fb,'conectar') as conectar, patch.object(fb,'ler_banco') as ler, patch.object(
                fb.rtc_local,'ler',return_value=([('200001','Teste',60,60,60)], {'versao':'v1'})):
            ler.return_value = ({},{200})
            plano = fb.executar(dados, servidores, 1, b'test', '.')
            dados.update(plano, acao='aplicar', codigos=['200001'], confirmar='teste')
            ler.return_value = ({200001:[200,'Outra',None,None,None]},{200})
            self.assertRaises(fb.Aviso, fb.executar, dados, servidores, 1, b'test', '.')
            conectar.return_value.commit.assert_not_called()
