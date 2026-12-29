import tempfile
import time
import unittest
from unittest.mock import patch

import rtc_firebird as fb
import rtc_local as local


class BaseLocalTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.pasta = tmp.name
        self.dia = '2026-12-29'
        self.agora = time.time()
        def linha(codigo, inicio='2025-05-05', fim=''):
            return [codigo[:3], 'CST', codigo, 'Resumo', 'Texto', .6, .3, '', '', '', '', '', fim, '', inicio]
        self.dados = dict(cc=[linha('200001'),linha('220001',fim='2026-01-01'),
                              linha('200002',inicio='2027-01-01')], verificado=self.agora)
        local.salvar(self.pasta,'svrs',self.dados)

    def test_vigencia_e_percentuais(self):
        linhas, info = local.ler(self.pasta,'svrs',self.dia)
        self.assertEqual(info['total'],3)
        self.assertEqual(info['historicos'],['220001'])
        self.assertEqual(info['futuros'],['200002'])
        self.assertEqual(fb.referencia(linhas), {200001:(200,'Texto','60.00','30.00','')})
        self.assertEqual(local.ler(self.pasta,'svrs','2025-12-31')[1]['vigentes'],2)

    def test_erro_bloqueia_mas_preserva_dados(self):
        local.salvar(self.pasta,'svrs',{},'Erro')
        with self.assertRaises(local.Indisponivel):
            local.ler(self.pasta,'svrs',self.dia)
        with local.conexao(self.pasta) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM cclasstrib').fetchone()[0],3)

    def test_receita_isolada_por_data_e_fonte(self):
        with patch.object(fb,'catalogo',return_value=[('200001','Receita',20,20,10)]):
            local.atualizar(self.pasta,'rfb:'+self.dia, True)
        self.assertEqual(local.ler(self.pasta,'rfb',self.dia)[0][0][1],'Receita')
        self.assertEqual(local.ler(self.pasta,'svrs',self.dia)[0][0][1],'Texto')
        with self.assertRaises(local.Indisponivel):
            local.ler(self.pasta,'rfb','2026-12-28')

    def test_expiracao_nao_abre_firebird(self):
        dados = dict(acao='comparar',servidor='qa',banco='teste',usuario='qa',senha='x',
                     porta=3050,charset='WIN1252',fonte='svrs',dia=self.dia)
        with patch.object(local.time,'time',return_value=self.agora+601), patch.object(fb,'conectar') as abrir:
            with self.assertRaises(local.Indisponivel):
                fb.executar(dados,{'qa':dict(host='localhost',portas=[3050])},1,b'teste',self.pasta)
            abrir.assert_not_called()

    def test_versao_trocada_invalida_plano_sem_consultar_rede(self):
        dados = dict(acao='comparar',servidor='qa',banco='teste',usuario='qa',senha='x',
                     porta=3050,charset='WIN1252',fonte='svrs',dia=self.dia)
        args = ({'qa':dict(host='localhost',portas=[3050])},1,b'teste',self.pasta)
        with patch.object(fb,'conectar') as abrir, patch.object(fb,'ler_banco',return_value=({}, {200})), patch.object(fb,'catalogo') as rede:
            plano = fb.executar(dados,*args)
            local.salvar(self.pasta,'svrs',dict(self.dados,verificado=time.time()))
            dados.update(plano,acao='aplicar',confirmar='teste',codigos=['200001'])
            self.assertRaises(fb.Aviso,fb.executar,dados,*args)
            abrir.return_value.commit.assert_not_called()
            rede.assert_not_called()
