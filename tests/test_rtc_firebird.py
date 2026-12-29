from decimal import Decimal
import unittest
from unittest.mock import patch, MagicMock
import rtc_firebird as fb


class Conferencia(unittest.TestCase):
    def test_porta_manual_e_host_confiavel(self):
        servidores = {'DB': {'host':'192.0.2.10', 'portas':[3051]}}
        dados = dict(acao='testar',servidor='DB',ip='192.0.2.99',porta=4000,banco='LOJA',
                     charset='UTF8',usuario='qa',senha='fake')
        with patch.object(fb,'conectar') as abrir, patch.object(fb,'ler_banco',return_value=({},set())):
            def testar():
                return fb.executar(dados,servidores,1,b'teste','.')
            self.assertEqual(testar()['destino'],'192.0.2.10:4000')
            dados['servidor']='__manual__'
            self.assertEqual(testar()['destino'],'192.0.2.99:4000')
            for porta in (0,65536,True,1.5,'3050'):
                dados['porta']=porta
                self.assertRaises(fb.Aviso,testar)
            dados['porta']=3050
            for ip in ('',None,'127.0.0.1','0.0.0.1','169.254.169.254','224.0.0.1','255.255.255.255','192.0.2.300',
                       'cliente:3050','https://host','host/caminho','user@host','127.1','2130706433','0x7f000001',
                       '::1','-a.example.com','a..example.com','a b.example.com','cliente.example.com.','a'*64+'.com'):
                dados['ip']=ip
                self.assertRaises(fb.Aviso,testar)
            self.assertEqual(abrir.call_count,2)

    def test_local_editavel(self):
        servidores = {'Local': {'host':'127.0.0.1','portas':[3050]}}
        dados = dict(acao='testar',servidor='Local',porta=3057,banco='LOJA',charset='UTF8',usuario='qa',senha='fake')
        with patch.object(fb,'conectar') as abrir, patch.object(fb,'ler_banco',return_value=({},set())):
            for ip, destino in [(None,'127.0.0.1:3057'),('127.0.0.1','127.0.0.1:3057'),
                                ('localhost','127.0.0.1:3057'),('192.0.2.50','192.0.2.50:3057')]:
                self.assertEqual(fb.executar({**dados,'ip':ip},servidores,1,b'teste','.')['destino'],destino)
            self.assertEqual(abrir.call_count,4)
            for ip in ('','127.0.0.2','169.254.169.254','https://host'):
                self.assertRaises(fb.Aviso,fb.executar,{**dados,'ip':ip},servidores,1,b'teste','.')
            self.assertEqual(abrir.call_count,4)

    def test_nome_dns_validado_e_ip_fixado(self):
        dados = dict(acao='testar',servidor='__manual__',ip=' Cliente.Example.com ',porta=3051,banco='LOJA',
                     charset='UTF8',usuario='qa',senha='fake')
        def dns(*ips):
            return [(2,1,6,'',(ip,0)) for ip in ips]
        def testar():
            return fb.executar(dados,{},1,b'teste','.')
        driver = MagicMock()
        with patch.dict('sys.modules',{'fdb':driver}), patch.object(fb.socket,'getaddrinfo') as resolver, \
                patch.object(fb,'ler_banco',return_value=({},set())):
            resolver.return_value = dns('192.0.2.20','192.0.2.9')
            self.assertEqual(testar()['destino'],'cliente.example.com:3051 (192.0.2.9)')
            resolver.assert_called_once()
            self.assertEqual(driver.connect.call_args.kwargs['host'],'192.0.2.9')
            driver.connect.reset_mock()
            for ip in ('127.0.0.1','169.254.169.254','0.0.0.0','224.0.0.1','240.0.0.1'):
                resolver.return_value = dns('192.0.2.9',ip)
                self.assertRaises(fb.Aviso,testar)
            resolver.return_value = []
            self.assertRaises(fb.Aviso,testar)
            resolver.side_effect = fb.socket.gaierror()
            self.assertRaises(fb.Aviso,testar)
            driver.connect.assert_not_called()

    def test_mudanca_de_dns_invalida_previa(self):
        dados = dict(acao='comparar',servidor='__manual__',ip='cliente.example.com',porta=3050,banco='LOJA',
                     charset='UTF8',usuario='qa',senha='fake',fonte='svrs',dia='2026-12-29')
        with patch.object(fb,'conectar') as conectar, patch.object(fb,'ler_banco',return_value=({},{200})), \
                patch.object(fb,'gravar') as gravar, patch.object(fb.socket,'getaddrinfo') as resolver, \
                patch.object(fb.rtc_local,'ler',return_value=([('200001','Teste',60,60,60)],{'versao':'v1'})):
            resolver.return_value = [(2,1,6,'',('192.0.2.9',0))]
            plano = fb.executar(dados,{},1,b'teste','.')
            dados.update(plano,acao='aplicar',codigos=['200001'],confirmar='LOJA')
            resolver.return_value = [(2,1,6,'',('192.0.2.10',0))]
            with self.assertRaisesRegex(fb.Aviso,'Compare novamente'):
                fb.executar(dados,{},1,b'teste','.')
            gravar.assert_not_called()
            conectar.return_value.commit.assert_not_called()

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
