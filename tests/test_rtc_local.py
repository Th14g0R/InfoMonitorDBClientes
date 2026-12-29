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

    def test_falha_mantem_ultima_base_e_e_informada(self):
        local.salvar(self.pasta,'svrs',{},'Erro')
        linhas, info = local.ler(self.pasta,'svrs',self.dia)
        self.assertEqual((len(linhas),info['falha'],info['verificado']),(1,'Erro',self.agora))
        falha = dict(falha=True,motivo='SVRS fora.')
        with patch.object(local.rtc_svrs,'consultar',return_value=falha), patch.object(
                local.rtc_is,'consultar',return_value=falha):
            with self.assertRaisesRegex(local.Indisponivel,'SVRS fora.*continua em uso'):
                local.sincronizar(self.pasta,'svrs',self.dia)
        self.assertEqual(local.ler(self.pasta,'svrs',self.dia)[1]['total'],3)

    def test_sem_base_salva(self):
        with tempfile.TemporaryDirectory() as vazia:
            with self.assertRaisesRegex(local.Indisponivel,'ainda não tem base'):
                local.ler(vazia,'svrs',self.dia)
            local.salvar(vazia,'svrs',{},'Erro')
            self.assertRaises(local.Indisponivel,local.ler,vazia,'svrs',self.dia)

    def test_versao_depende_do_conteudo(self):
        versao = local.ler(self.pasta,'svrs',self.dia)[1]['versao']
        local.salvar(self.pasta,'svrs',dict(self.dados,verificado=self.agora+5))
        info = local.ler(self.pasta,'svrs',self.dia)[1]
        self.assertEqual((info['versao'],info['verificado']),(versao,self.agora+5))

    def test_receita_isolada_por_data_e_fonte(self):
        with patch.object(fb,'catalogo',return_value=[('200001','Receita',20,20,10)]):
            local.atualizar(self.pasta,'rfb:'+self.dia, True)
        self.assertEqual(local.ler(self.pasta,'rfb',self.dia)[0][0][1],'Receita')
        self.assertEqual(local.ler(self.pasta,'svrs',self.dia)[0][0][1],'Texto')
        with self.assertRaises(local.Indisponivel):
            local.ler(self.pasta,'rfb','2026-12-28')

    def test_base_antiga_continua_disponivel_para_todos(self):
        dados = dict(acao='comparar',servidor='qa',banco='teste',usuario='qa',senha='x',
                     porta=3050,charset='WIN1252',fonte='svrs',dia=self.dia)
        with patch.object(local.time,'time',return_value=self.agora+30*86400), patch.object(
                fb,'conectar'), patch.object(fb,'ler_banco',return_value=({}, {200})), patch.object(fb,'catalogo') as rede:
            for operador in (1,2):
                plano = fb.executar(dados,{'qa':dict(host='localhost',portas=[3050])},operador,b'teste',self.pasta)
                self.assertEqual(plano['local']['verificado'],self.agora)
            rede.assert_not_called()

    def test_listar_nao_abre_firebird(self):
        with patch.object(fb,'conectar') as abrir:
            r = fb.executar(dict(acao='listar',fonte='svrs',dia=self.dia),{},1,b'teste',self.pasta)
        self.assertEqual([(x['codigo'],x['tipo'],x['antes'],x['depois'][3]) for x in r['linhas']],
                         [('200001','local',None,'60.00')])
        abrir.assert_not_called()

    def test_versao_trocada_invalida_plano_sem_consultar_rede(self):
        dados = dict(acao='comparar',servidor='qa',banco='teste',usuario='qa',senha='x',
                     porta=3050,charset='WIN1252',fonte='svrs',dia=self.dia)
        args = ({'qa':dict(host='localhost',portas=[3050])},1,b'teste',self.pasta)
        with patch.object(fb,'conectar') as abrir, patch.object(fb,'ler_banco',return_value=({}, {200})), patch.object(fb,'catalogo') as rede:
            plano = fb.executar(dados,*args)
            novos = [*self.dados['cc'][:2], [*self.dados['cc'][2][:4],'Texto novo',*self.dados['cc'][2][5:]]]
            local.salvar(self.pasta,'svrs',dict(cc=novos,verificado=time.time()+1))
            dados.update(plano,acao='aplicar',confirmar='teste',codigos=['200001'])
            self.assertRaises(fb.Aviso,fb.executar,dados,*args)
            abrir.return_value.commit.assert_not_called()
            rede.assert_not_called()
