import tempfile
import unittest
from unittest.mock import patch

import rtc_svrs as rtc


class TestRTC(unittest.TestCase):
    def setUp(self):
        self.grupos = [dict(Cst='000', NomeCst='Teste', ClassificacoesTributarias=[
            dict(CodClassTrib=f'{i:06}', Cst='000', NomeClassTrib='Nome', NomeReduzido='N',
                 PercRedIbs=60, PercRedCbs=30, IndNfe=True, IndNfce=False, IndNfse=True,
                 IndCte=False, TexUrlLegislacao='javascript:void(0)', DthFimVig=None)
            for i in range(1, 174)])]

    def test_conversao(self):
        linha = rtc.converter(self.grupos)[0]
        self.assertEqual(linha[2:7], ['000001', 'N', 'Nome', .6, .3])
        self.assertEqual(linha[8:], ['Sim', '', 'Sim', '', '', '', None])

    def test_recusa_incompleta_e_duplicada(self):
        itens = self.grupos[0]['ClassificacoesTributarias']
        itens.pop()
        self.assertRaises(ValueError, rtc.converter, self.grupos)
        itens.append(itens[0])
        self.assertRaises(ValueError, rtc.converter, self.grupos)

    def test_cache_manual_falha_recuperacao(self):
        with tempfile.TemporaryDirectory() as pasta, patch.object(rtc, '_falha_ate', 0),                 patch.object(rtc.time, 'time', return_value=2000000000) as hora,                 patch.object(rtc, 'baixar', return_value=rtc.converter(self.grupos)) as baixar:
            original = rtc.consultar(pasta)
            self.assertTrue(rtc.consultar(pasta, True)['recente'])
            hora.return_value += 70
            self.assertTrue(rtc.consultar(pasta)['recente'])
            baixar.assert_called_once()
            baixar.side_effect = TimeoutError()
            with self.assertLogs(level='ERROR'):
                falha = rtc.consultar(pasta, True)
            self.assertTrue(falha['falha'])
            self.assertEqual(falha['cc'], original['cc'])
            hora.return_value += 3601
            baixar.side_effect = None
            self.assertEqual(rtc.consultar(pasta)['verificado'], hora.return_value)

    def test_falha_gravacao_preserva_resposta_e_cache(self):
        with tempfile.TemporaryDirectory() as pasta, patch.object(rtc, '_memoria', {}), patch.object(
                rtc, 'baixar', return_value=rtc.converter(self.grupos)) as baixar, patch.object(
                rtc.os, 'replace', side_effect=PermissionError):
            with self.assertLogs(level='ERROR'):
                resposta = rtc.consultar(pasta)
            self.assertTrue(resposta['temporario'])
            self.assertEqual(rtc.consultar(pasta)['cc'], resposta['cc'])
            baixar.assert_called_once()

    def test_primeiro_acesso_sem_rede(self):
        with tempfile.TemporaryDirectory() as pasta, patch.object(rtc, '_falha_ate', 0), patch.object(
                rtc, 'baixar', side_effect=TimeoutError), self.assertLogs(level='ERROR'):
            resposta = rtc.consultar(pasta)
            self.assertTrue(resposta['falha'])
            self.assertIn('esgotado', resposta['motivo'])
            self.assertGreaterEqual(len(resposta['cc']), 182)
