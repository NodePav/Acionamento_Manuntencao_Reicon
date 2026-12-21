# Auditoria inicial — OS e Preventivas

Data: 18/12/2026

## Situação na auditoria inicial

- Interface HTML, CSS e JavaScript; API Python usando `http.server`.
- Dados operacionais em arquivos JSON, anexos e relatórios na pasta de dados local sincronizada pelo OneDrive. Não há banco transacional ou migrações de esquema.
- A aplicação possui OS, fila, preventivas, indicadores, gestão de perfis, imagens e relatórios. A API exige sessão nas operações; login, configuração inicial e saúde básica têm rotas públicas necessárias.
- A sessão expira após oito horas e é armazenada em memória no servidor. O navegador guarda o token em `sessionStorage`.
- A interface atual bloqueia a operação ao detectar indisponibilidade. Não existem fila persistente, IndexedDB, manifesto PWA ou service worker.
- Não há repositório Git neste diretório, nem projeto Node ou arquivos de build multiplataforma. Python 3.15.1 foi identificado; `requirements.txt` lista Matplotlib e Pillow.
- Os 31 testes existentes passaram com `py -m unittest discover -s tests -q`. Isso não comprova segurança de produção, capacidade para 50 usuários nem compatibilidade móvel.

## Ponto de restauração

Foi criado e verificado por SHA-256 um arquivo ZIP com 16 arquivos de código, interface, testes e documentação na pasta de artefatos da sessão. Ele **não contém os dados operacionais, anexos, configuração da empresa ou credenciais** e não substitui backup dos dados.

## Riscos e incompatibilidades

1. A API e o banco atuais dependem deste computador; não há sincronização com ele desligado.
2. O bloqueio de escrita é por processo; operações envolvendo vários arquivos não são transações. A sincronização do OneDrive não coordena alterações concorrentes.
3. Não há versionamento de entidade, chaves de idempotência, tombstones, resolução de conflitos ou trilha de sincronização.
4. Existem códigos de acesso de apenas três dígitos e limitação de tentativas em memória. Sessões revogadas não podem ser verificadas por um dispositivo totalmente desconectado.
5. O navegador pode recusar armazenamento persistente ou apagá-lo conforme a plataforma, configuração, espaço disponível ou ação do usuário. Uma PWA, sozinha, não garante retenção de 30 dias. Fonte: [MDN — armazenamento e descarte](https://developer.mozilla.org/en-US/docs/Web/API/Storage_API/Storage_quotas_and_eviction_criteria).
6. Armazenamento offline de registros, imagens e credenciais nos aparelhos amplia a exposição em caso de perda, uso compartilhado ou revogação. A política de dados e a autorização offline precisam ser definidas antes de salvar dados reais nos clientes.
7. Uma chave de acesso offline válida por 30 dias não permite garantir revogação imediata enquanto o dispositivo está sem comunicação. A sincronização deve sempre revalidar a autorização no servidor.
8. Não foi feita auditoria de segurança completa, teste de carga, validação em Android/iOS ou publicação. A aplicação atual não deve ser exposta diretamente à internet.

## Avaliação de arquitetura

- **Interface:** a interface existente pode evoluir para PWA, sem reescrita imediata. Cloudflare Pages pode servir ativos; isso não transforma a API Python e os arquivos locais em backend disponível.
- **Servidor:** uma API e um banco transacional precisam estar disponíveis independentemente deste computador para aceitar sincronizações enquanto ele estiver desligado. Isso exige outro servidor da Reicon sempre disponível ou autorização para persistência em infraestrutura externa; ambas as opções dependem de aprovação e configuração.
- **Dados:** PostgreSQL no servidor escolhido é uma opção para transações e concorrência, com migração e restauração testadas antes de substituir os JSONs. O local definitivo e a relação com o OneDrive ainda dependem da decisão de infraestrutura.
- **Sincronização:** avaliar PowerSync auto-hospedado, que usa serviço de sincronização e SQLite no cliente, frente a uma implementação própria de fila/versionamento. A adoção exige banco compatível, autenticação, integração com as regras existentes, verificação de licenças e custos e testes; não está instalada ou escolhida. Fonte: [arquitetura do cliente PowerSync](https://docs.powersync.com/architecture/client-architecture).
- **Plataformas:** avaliar IndexedDB e persistência solicitada pelo navegador para web, e armazenamento próprio dos aplicativos empacotados para dispositivos móveis. O uso de Capacitor ou outra tecnologia ainda não foi decidido. A compilação iOS exige ambiente Apple compatível.

## Plano e complexidade relativa

1. **Decisões de infraestrutura e política offline — alta:** definir local da fonte oficial, dados permitidos e validade da autorização desconectada.
2. **Banco, migração e autenticação — alta:** esquema versionado, cópia/restauração, permissões e testes sem alterar dados reais.
3. **Sincronização — muito alta:** identificadores estáveis, idempotência, versões, conflitos, anexos, exclusões e fila durável; testar quedas, duplicações e reinícios.
4. **PWA e segurança dos aparelhos — alta:** cache somente dos recursos permitidos, política de dados locais, limites de retenção e testes reais de armazenamento.
5. **Empacotamento e publicação — alta:** carga, testes em Windows/Android/iOS, assinatura e implantação autorizada. Não há prazo confiável sem definir infraestrutura e escopo detalhado.

O projeto permanece bloqueado para publicação. Nenhuma conta foi criada, nenhum serviço foi contratado e nenhum dado real foi publicado nesta auditoria.

## Decisões e trabalho posterior

Foi escolhida a preparação para Supabase/PostgreSQL em nuvem, com backups na Reicon. Também foram escolhidos o uso de senha forte adicional para desbloquear os dados locais e a aceitação de que uma revogação não seja verificável durante o período offline. As OS criadas offline terão identificação provisória, com número oficial atribuído na sincronização. A recuperação dos dados locais usará chave sob custódia da Reicon; seus responsáveis e procedimentos, a política detalhada de dados locais, os custos e a implantação ainda precisam ser definidos. Não foi criada conta ou serviço.

Foi adicionado um manifesto e uma página de indisponibilidade armazenada pelo service worker. Ela não armazena dados das OS e não implementa operação offline ou sincronização. O restante desta auditoria descreve a situação encontrada antes dessa preparação.

**Decisão posterior:** a operação será somente online, com interface no GitHub Pages, banco Supabase/PostgreSQL e API Python em hospedagem adicional. As decisões anteriores sobre fila, senha e recuperação offline não fazem mais parte do escopo atual. Nenhuma hospedagem foi criada ou publicada.
