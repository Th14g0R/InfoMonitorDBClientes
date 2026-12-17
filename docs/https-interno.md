# HTTPS na rede interna com Caddy no Windows

Este exemplo usa o Caddy e o InfoMonitor no mesmo servidor. Substitua o IP de exemplo pelo IP fixo do servidor. Se já houver um proxy na porta 443, configure o site nele. Antes da mudança, guarde uma cópia protegida do arquivo de ambiente e confirme o acesso administrativo local.

1. Baixe o [Caddy](https://caddyserver.com/download) e coloque o executável em C:\Caddy\caddy.exe. Restrinja a escrita nessa pasta aos administradores. Confirme que as portas 80 e 443 estão livres. Permita o acesso à porta 443 apenas pelas redes autorizadas.
2. Crie C:\Caddy\Caddyfile, sem extensão, com o conteúdo abaixo. A porta de destino deve coincidir com BIND_PORT.

~~~caddyfile
https://192.0.2.10 {
    tls internal
    reverse_proxy 127.0.0.1:8888
}
~~~

3. Em PowerShell como administrador, valide o arquivo e registre o serviço uma única vez.

~~~powershell
C:\Caddy\caddy.exe validate --config C:\Caddy\Caddyfile --adapter caddyfile
sc.exe create InfoMonitorCaddy start= auto binPath= "C:\Caddy\caddy.exe run --config C:\Caddy\Caddyfile --adapter caddyfile"
sc.exe start InfoMonitorCaddy
~~~

4. Na pasta de dados da conta do serviço Caddy, localize pki\authorities\local\root.crt. Para LocalSystem, verifique C:\Windows\System32\config\systemprofile\AppData\Roaming\Caddy. Distribua somente o certificado público root.crt por canal administrativo confiável. Confira a impressão digital com o administrador e instale-o em Autoridades de Certificação Raiz Confiáveis dos clientes, por política de grupo ou pelo gerenciador de certificados. Nunca distribua root.key. A confiança nessa autoridade vale para outros certificados que ela assinar.
5. Confira se https://192.0.2.10/agentes abre sem alerta em uma estação. Se o proxy retornar 502, confirme se o InfoMonitor atende no endereço de loopback. No arquivo .env do InfoMonitor, defina os valores abaixo e reinicie o serviço do InfoMonitor.

~~~dotenv
BIND_HOST=127.0.0.1
BIND_PORT=8888
SESSION_COOKIE_SECURE=1
~~~

6. Entre novamente por HTTPS, teste o perfil e as integrações. Verifique de outra estação que a porta 8888 deixou de responder. Atualize os favoritos e qualquer monitor que usava a porta antiga. Se precisar desfazer, restaure as configurações anteriores do InfoMonitor, reinicie-o e pare apenas o serviço InfoMonitorCaddy.

Consulte a documentação do Caddy sobre [HTTPS local](https://caddyserver.com/docs/automatic-https), [TLS interno](https://caddyserver.com/docs/caddyfile/directives/tls) e [serviço Windows](https://caddyserver.com/docs/running).
