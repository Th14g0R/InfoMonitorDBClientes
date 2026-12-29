# Conferência de cClassTrib no Firebird

A [prévia interativa](rtc-firebird.html) abre diretamente no navegador. Ela usa oito registros fictícios e não se conecta a serviços. Para ensaiar o fluxo, clique em um código azul, selecione as alterações e confirme com LOJA_HML.

## Acesso no InfoMonitor

A página real fica em `/admin/rtc/firebird`, no menu **Gerenciar** da conta master, em **RTC · Atualizar Firebird**. O acesso é restrito a HTTPS. A página pública `/rtc` continua sem acesso ao banco do cliente.

1. Instale as dependências de requirements.txt e disponibilize a biblioteca cliente Firebird compatível com a arquitetura do Python e com o servidor de destino. O pacote fdb sozinho não instala fbclient.dll.
2. Se o Caddy local encerra o TLS, use BIND_HOST=127.0.0.1 e RTC_PROXY_HTTPS_LOCAL=1 no ambiente do serviço. A opção só é lida em production.py quando o serviço escuta em 127.0.0.1. O proxy local precisa definir X-Forwarded-Proto a partir do protocolo recebido. Consulte [HTTPS interno](https-interno.md).
3. Os hosts vêm de SERVIDORES_CONFIG, campo ip. Ao escolher um servidor cadastrado, a tela preenche **IP ou CNAME** (somente leitura) e **Porta** com o número antes do hífen no campo rotulo, por exemplo 3050 em `DB01 (3050-130)`. Sem esse número usa porta_fb e, na falta dos dois, 3050. A porta aceita qualquer valor de 1 a 65535 e sugere as demais portas cadastradas no mesmo IP. Apague o valor para ver todas as sugestões. A lista não verifica disponibilidade. Testar conexão valida o destino escolhido. Para disponibilizar outras portas, acrescente ao servidor uma lista de inteiros, por exemplo `"portas_firebird": [3050, 3051]`. Local começa com 127.0.0.1, a máquina que executa o InfoMonitor, e permite digitar outro host e outra porta, com as mesmas regras de cliente externo. Informe um alias Firebird ou caminho no servidor selecionado.

   Para clientes externos, escolha **Cliente externo · IP ou CNAME** e digite um IPv4 ou nome DNS e a porta acessíveis pelo servidor InfoMonitor. Prefira uma VPN. Não inclua protocolo, porta nem caminho no endereço. O servidor InfoMonitor resolve o nome para IPv4 e recusa o destino se qualquer endereço retornado for de loopback, link-local, multicast, reservado ou da rede 0.0.0.0/8. Redes privadas são aceitas para permitir VPN. A conexão usa o IP validado, sem nova consulta DNS. Se o nome tiver vários endereços, usa o menor deles. A confirmação mostra o nome, a porta e o IP. Se o nome passar a resolver para outro IP, a prévia perde a validade e é preciso comparar novamente. Nomes que só têm IPv6 não são aceitos.
4. Use uma conta específica com SELECT em CST_IBSCBS e SELECT, INSERT e UPDATE em CODIGOSCLASSIFTRIBUTARIA_IBSCBS. O formulário transmite credenciais ao servidor a cada operação e não as persiste. O HTTPS protege o trecho navegador–InfoMonitor. O transporte InfoMonitor–Firebird depende das configurações da rede e do Firebird.
5. Teste primeiro em uma cópia de homologação com o mesmo charset e os mesmos gatilhos do cliente. Confira o backup, a escala percentual e a descrição esperada pelo ERP.

## Base local e ordem de operação

Na tela, o passo 1 reúne o banco de destino, o teste e a comparação. O passo 2 atualiza a base local. Teste a conexão quando quiser, mas atualize a base local antes de comparar.

1. Escolha a fonte e a data e clique em **Atualizar base local**. Esta ação não transmite a senha nem acessa o banco do cliente. O catálogo da SVRS é salvo com vigências. A Calculadora da Receita fornece uma consulta por data, armazenada separadamente por dia. A atualização também solicita os dados de IS de 2027 ao Planalto, de forma independente. Confira o aviso do IS caso uma das fontes falhe.
2. O arquivo `rtc_referencia.db` fica no DATA_DIR do serviço. Ele é criado automaticamente, sem copiar o banco de desenvolvimento para o servidor. As tabelas são fontes, cclasstrib, is_categorias e is_ncm. As atualizações de /rtc também alimentam essa base. Uma falha de consulta preserva os últimos dados e impede usar a fonte com erro para gravar. A validade do catálogo para operações no Firebird é de 10 minutos desde a consulta externa, inclusive para a confirmação. As respostas recentes podem ser reaproveitadas por 60 segundos.
3. Selecione o servidor, informe o destino e teste a conexão. Compare quantos bancos desejar dentro do prazo. A comparação e a confirmação leem exclusivamente a referência local. Uma nova versão da fonte invalida a prévia anterior. Registros fora da vigência ficam no histórico local e não geram inclusões. Se presentes no Firebird são preservados.
4. A única tabela de destino é CODIGOSCLASSIFTRIBUTARIA_IBSCBS. O IS fica disponível localmente para a RTC. Não há gravação de alíquotas de IS na tabela de IBS e CBS.

## Fontes

- **RTC / SVRS** consulta o [Portal DF-e](https://dfe-portal.svrs.rs.gov.br/CFF/ClassificacaoTributaria) usando o mesmo conversor de /rtc. A sincronização exige uma resposta válida. A reserva estática não autoriza gravação. A seleção considera início inclusivo e fim exclusivo. Usa NomeClassTrib e converte as frações do painel em percentuais.
- **Receita Federal** usa a [Calculadora RTC de regime regular](https://github.com/ReceitaFederal/calculadora-rtc-regime-regular) instalada separadamente. Siga o README oficial para gerar o SQLite com Flyway, iniciar o perfil offline e manter a base atualizada. A URL padrão é `RTC_CALCULADORA_URL=http://127.0.0.1:8080/api/calculadora`. O endereço remoto precisa de HTTPS. A rota é `GET /dados-abertos/classificacoes-tributarias/cbs-ibs?data=AAAA-MM-DD`. O serviço envia a data, e a calculadora seleciona a vigência. Usa descricao ou, se vazia, nomenclatura. Os três primeiros dígitos do código identificam o CST.
- A tela compara uma fonte por vez. Não mistura dados da comunidade, IS, cálculos de veículos ou vínculos de produtos e NCMs.

## Conferência e gravação

CCT_CODIGO é inteiro e aparece com seis dígitos. O campo CIC_CODIGO é inteiro e precisa existir em CST_IBSCBS. CCT_DESCRICAO admite 1.000 caracteres. CCT_PERCREDIBS e CCT_PERCREDCBS usam percentuais de 0 a 100 com até duas casas. Ausência de percentual, IBS municipal diferente do estadual e caracteres incompatíveis com WIN1252 bloqueiam o item. **CCT_REDUCAO é preservado nos UPDATEs e recebe NULL nos INSERTs.**

A comparação não grava. Clique no título de uma coluna para ordenar o resultado e clique de novo para inverter. Situação em ordem crescente mostra primeiro os novos, depois os alterados, os bloqueados e os iguais. A ordenação não muda a seleção. Confira o detalhe de cada linha, selecione os códigos elegíveis e digite o destino na confirmação. A assinatura da comparação vale dez minutos e vincula o operador, o destino, o usuário Firebird, a data, a fonte e os dados comparados. A aplicação consulta tudo de novo e exige nova prévia em caso de divergência. O servidor usa a versão do SQLite na assinatura e executa SQL parametrizado, relê os valores e confirma a transação somente se a conferência fechar. Não há DELETE nem alteração de CST_IBSCBS. A operação é registrada na auditoria administrativa. Se a conexão cair durante a confirmação, compare de novo antes de repetir.
