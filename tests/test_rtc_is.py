import tempfile
import unittest
from unittest.mock import patch
import rtc_is as rtc


class ImpostoSeletivoTest(unittest.TestCase):
    def test_prefixos_excecoes_e_subcategorias(self):
        prefixos = ('2208', '8802', '8903', '870421', '2402')
        for codigo, esperado in [('2208.40.00', 'IS06'), ('2208.90.00', 'IS07'),
                                 ('8802.60.00', None), ('8903.31.00', 'IS13'),
                                 ('8903.11.00', 'IS14'), ('8704.21.10', 'IS11'),
                                 ('2402.20.00', 'IS08'), ('0101.21.00', None)]:
            self.assertEqual(rtc.categoria(codigo, prefixos), esperado)

    def test_percentuais_e_formatos_invalidos(self):
        self.assertEqual(rtc.numero('2, 6'), 2.6)
        for valor in ('-1', '100,1', 'NaN', '1.2', '1%'):
            self.assertRaises(ValueError, rtc.numero, valor)
        self.assertRaises(ValueError, rtc.extrair, '', 'ANEXO XVII alterado ANEXO XVIII fim')

    def test_cache_compartilhado_e_falha_manual(self):
        with tempfile.TemporaryDirectory() as pasta, patch.object(rtc, '_cache', {}), patch.object(
                rtc.time, 'time', return_value=100000) as relogio, patch.object(
                rtc, 'ler', return_value='fonte') as ler, patch.object(rtc, 'montar') as montar:
            montar.return_value = dict(taxas={str(i): [] for i in range(16)},
                                       mapa={'2203.00.00': 'IS02'}, verificado=100000)
            base = rtc.consultar(pasta)
            self.assertTrue(rtc.consultar(pasta, True)['recente'])
            rtc._cache.clear()
            relogio.return_value += 61
            self.assertTrue(rtc.consultar(pasta)['recente'])
            ler.side_effect = TimeoutError()
            with self.assertLogs(level='ERROR'):
                erro = rtc.consultar(pasta, True)
            self.assertIn('Planalto', erro['motivo'])
            self.assertEqual(erro['mapa'], base['mapa'])
            self.assertTrue(rtc.consultar(pasta)['recente'])
            self.assertEqual(ler.call_count, 3)
