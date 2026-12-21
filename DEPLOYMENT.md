# Implantação: ainda não executada

Foi escolhida a preparação para GitHub Pages, Supabase/PostgreSQL e hospedagem Python adicional, sem autorização para criar contas, serviços ou cobranças automaticamente. Antes da implantação, a Reicon deve definir responsáveis, região, hospedagem da API, domínio, plano, custos e limites de armazenamento, conexões, pausa por inatividade e transferência. Confirmar os termos e cotas vigentes diretamente com o provedor.

A interface usa caminhos relativos para funcionar em um subdiretório do GitHub Pages. A meta `reicon-api-origin` em `web/index.html` aceita apenas a origem HTTPS pública da API, sem caminhos ou credenciais; vazia, usa a mesma origem local e impede chamadas a uma API não configurada em `github.io`. Essa configuração não implementa o backend remoto: a API precisará aceitar somente origens autorizadas, tratar preflight CORS, autenticação e autorização, usar o banco transacional e proteger anexos. Não exponha a API Python local atual.

O repositório ainda será criado pelo usuário. Não envie a pasta inteira: ela contém dados, configurações e backups corporativos. Revise cuidadosamente o conteúdo e os arquivos já rastreados antes de publicar; `.gitignore` sozinho não protege dados já enviados. O GitHub Pages pode servir conteúdo publicamente mesmo quando a intenção é restringir o uso; restrinja os dados por autenticação e autorização no servidor, não pela ocultação do frontend.

O fluxo `.github/workflows/publicar-interface.yml` é apenas uma preparação: envia exclusivamente o conteúdo de `web` ao Pages e só é iniciado manualmente em Actions. Ele não cria o repositório nem protege arquivos sensíveis incluídos em um commit. Antes de acioná-lo, configure a API HTTPS aprovada, revise o conteúdo da interface e valide segurança, autenticação e permissões do backend. No repositório, configure Pages para usar GitHub Actions e execute o fluxo manualmente após aprovação. Nenhuma publicação foi realizada ou testada.

Preparar em ambiente de teste separado: migrações versionadas, autenticação, RLS, proteção de anexos, armazenamento de segredos, HTTPS, monitoramento e um processo de atualização e reversão. Aplicar migrações e executar testes primeiro com dados fictícios. Não exportar dados reais ou credenciais para repositórios.

Definir backups consistentes do banco e dos anexos privados, retenção e cópias protegidas na Reicon. Testar restauração integral em ambiente separado e verificar registros e arquivos antes de considerar o backup válido. Sincronização do OneDrive por si só não garante consistência do banco.

PWA exige origem segura em produção e testes por navegador. Instalação Android, empacotamento e assinatura precisam de ferramentas e dispositivos apropriados; iOS requer ambiente Apple e validação em aparelhos. Nada disso foi gerado ou validado neste projeto.
