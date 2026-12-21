# Controle de Ordens de Serviço

## Situação da disponibilização online

O sistema atual é uma aplicação web com servidor Python local e dados em arquivos JSON. As operações da API exigem autenticação; continuam públicos somente os arquivos da interface, a verificação básica e as rotas necessárias para login e configuração inicial. Ele ainda não está pronto para publicação na internet: o servidor escuta apenas neste computador e o OneDrive não é um banco de dados transacional. Não publique a pasta do projeto ou seus dados em um repositório público.

O arquivo `.gitignore` relaciona pastas de dados e arquivos sensíveis conhecidos para futuras operações Git. Ele não remove arquivos já rastreados nem protege dados publicados por outros meios; revise o conteúdo antes de qualquer publicação.

Uma versão online dependerá de proteção HTTPS, autorização de usuários e uma estratégia de armazenamento e backups adequada. Os dados oficiais existentes não foram migrados. Até que a nova arquitetura seja implementada e validada, a versão atual deve continuar sendo usada somente localmente.

A direção mais recente é operação somente online, com interface no GitHub Pages, API Python em hospedagem adicional e Supabase/PostgreSQL na nuvem, com backups na Reicon. Conta, implantação, migração e política de backup ainda não foram definidas ou executadas. O modelo anterior de servidor local e Cloudflare Tunnel permanece documentado abaixo apenas como alternativa histórica. Os arquivos JSON existentes não são um banco transacional multiusuário; o bloqueio atual protege apenas uma instância do processo e não resolve conflitos de sincronização do OneDrive.

Para diagnóstico local, `GET /health` verifica se o processo responde e `GET /ready`, restrito a perfis com acesso à Gestão, verifica somente a leitura da configuração e dos três bancos do mês corrente. Uma resposta positiva de `/ready` não comprova gravação, integridade completa, sincronização do OneDrive, disponibilidade de anexos ou prontidão para produção.
Se o diretório configurado em `OS_DATA_DIR` não existir ou estiver inacessível, a inicialização falha em vez de criá-lo silenciosamente. O arquivo de configuração de máquinas e turnos continua sendo lido da pasta do aplicativo. Os logs de requisições não registram URLs ou termos de pesquisa.

### Preparação para acesso remoto — pendente

1. Este computador foi indicado como servidor. A Reicon deve confirmar a conta Windows do serviço, o acesso dessa conta à pasta de dados e a política de armazenamento e backup. A disponibilidade da pasta com o usuário desconectado ainda não foi verificada.
2. Antes de qualquer publicação, é necessário reforçar credenciais e proteção contra abuso, revisar a segurança do servidor e validar a concorrência e a recuperação dos dados. Os códigos curtos e os limites de tentativas em memória existentes não são suficientes para declarar a aplicação segura para exposição externa.
3. Após autorização, a equipe responsável poderá configurar uma conta e um domínio na Cloudflare, instalar o conector no servidor e associar o hostname HTTPS ao serviço local. A [documentação oficial do Cloudflare Tunnel](https://developers.cloudflare.com/tunnel/setup/) descreve os requisitos; a [instalação do conector como serviço Windows](https://developers.cloudflare.com/tunnel/features/locally-managed-tunnels/as-a-service/windows/) exige configuração administrativa. Não há túnel configurado neste projeto. O túnel não substitui a autenticação da aplicação.
4. A inicialização da API como serviço Windows ainda precisa ser implementada e testada separadamente da inicialização do conector. Não exponha a porta diretamente. É preciso definir se a interface será servida pela própria API ou pelo GitHub Pages; neste último caso, as URLs e a política de origens atuais precisam ser adaptadas e testadas.
5. Teste com dados fictícios: autenticação e revogação, dois usuários simultâneos, falha e recuperação da conexão, reinício do servidor e consulta ao histórico. Depois de autorizar a implantação, verifique o acesso HTTPS em Windows, Android e iOS. Nenhuma dessas validações remotas foi concluída.

O arquivo `cloudflared.example.yml` é apenas um modelo com valores fictícios; não possui credenciais nem cria um túnel. A configuração real e o arquivo de credenciais devem permanecer fora do projeto, com acesso restrito. Depois da revisão e autorização, configure conta, domínio sob controle da Reicon, DNS e hostname no painel Cloudflare, crie o túnel, instale o conector e valide o arquivo de ingress conforme a documentação oficial. O conector deve alcançar apenas a API local; não publique arquivos ou bancos diretamente. Não use Quick Tunnel como solução de produção. Nenhuma dessas ações foi executada.

O Cloudflare Access pode adicionar uma camada de identidade e políticas de acesso antes da aplicação, mas não substitui o login e as permissões internas. O provedor de identidade, as políticas e a compatibilidade das sessões no navegador de Windows, Android e iOS precisam ser configurados e testados. Consulte a [documentação do Access](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/self-hosted-public-app/); seus requisitos, retenção de metadados e eventuais custos devem ser aprovados pela Reicon.

### Serviço Windows — configuração manual pendente

O iniciador `.bat` atual abre uma janela e **não** instala serviço. Uma alternativa é usar o NSSM, após aprovação e validação pela equipe de TI. O NSSM não está instalado neste ambiente. Para uma instalação de teste, depois de obter o executável por canal autorizado, um administrador pode executar `nssm install ReiconOS` e preencher:

- **Application:** caminho absoluto do `python.exe` que possui as dependências instaladas; argumento `-u "C:\CAMINHO_DO_APP\app.py"` e diretório inicial da pasta do aplicativo.
- **Environment:** `OS_DATA_DIR` com o caminho de armazenamento autorizado pela Reicon e `OS_APP_PORT=8765`.
- **Exit actions:** reiniciar após falha com intervalo entre tentativas; em **I/O**, usar logs com acesso restrito e rotação. Configure inicialização automática somente depois de testar.
- **Log on:** definir em `services.msc` uma conta de serviço autorizada com acesso ao Python, à configuração e à pasta de dados, inclusive sem sessão interativa. Não coloque a senha da conta em arquivos ou comandos. O código de primeiro gestor é impresso no terminal se ainda não houver gestor: conclua essa configuração antes de direcionar a saída para logs permanentes.

Após configurar, use `Start-Service ReiconOS`, `Stop-Service ReiconOS` ou `Restart-Service ReiconOS` em PowerShell autorizado. Para atualizar, pare o serviço, aplique a versão aprovada e reinicie; para desinstalar, pare-o e use `nssm remove ReiconOS` após confirmação. Teste o serviço e sua recuperação com dados fictícios antes de produção. Estes passos são uma preparação **não executada nem validada**; não instale ou inicie o serviço enquanto a concorrência e a segurança de produção permanecerem pendentes.

Os backups atuais são cópias dos arquivos antes de determinadas gravações, não um backup transacional completo do conjunto de dados, imagens e relatórios. A execução do OneDrive não comprova que os arquivos foram sincronizados.

### Cópia e restauração com o sistema parado

Para uma cópia manual consistente, interrompa todas as instâncias e demais processos que possam alterar os arquivos e confirme que não há sincronização ou edição concorrente. Copie a pasta completa, incluindo configuração, credenciais em hash, bancos, imagens e relatórios, para um local separado com acesso restrito; verifique os arquivos copiados por hash antes de considerá-la válida. Proteja a cópia, pois ela contém dados corporativos e hashes de credenciais.

Para testar a restauração, copie o backup para outro diretório isolado e compare os hashes; não sobrescreva a pasta operacional. Aponte uma instância de teste para a cópia usando `OS_DATA_DIR`, mantendo a configuração de máquinas e turnos necessária na pasta do aplicativo de teste. Um teste automatizado restaurou uma OS fictícia e sua imagem em diretório separado; isso não valida a restauração dos dados reais, nem uma cópia realizada com o sistema ativo.

### Concorrência e possível migração

O bloqueio `WRITE_LOCK` serializa operações somente dentro do mesmo processo. A substituição atômica protege a gravação individual de JSON, mas não garante transações entre arquivos, evita duplicatas após timeout ou coordena outros processos e máquinas. OneDrive pode introduzir conflitos e não deve ser usado para coordenar escritas. O teste de aberturas simultâneas cobre apenas threads de um processo.

Para operação remota multiusuário recomenda-se avaliar PostgreSQL no servidor da Reicon, com banco ativo fora da pasta sincronizada e backups consistentes no caminho definido. Uma migração exige inventário e cópia verificada, importação em ambiente separado, conferência de OS, imagens, relatórios e perfis, testes de concorrência e restauração, além de uma janela de parada. A reversão deve manter os arquivos originais intactos e retornar ao aplicativo anterior somente com o novo sistema parado; operações realizadas após a migração exigiriam reconciliação. Nenhuma migração foi executada ou autorizada.

### Conexão e resultados desconhecidos

Não há fila offline de operações. A interface bloqueia o formulário quando detecta falta de rede ou falha da API; o formulário aberto permanece apenas em memória. Ao verificar a conexão, a sessão é consultada novamente antes de liberar o acesso. A disponibilidade também é verificada periodicamente enquanto há sessão ativa; uma falha ainda não detectada pode permanecer visível até a próxima verificação ou requisição.

Em caso de timeout ou perda da resposta de uma gravação, o servidor pode ter concluído a operação mesmo sem a confirmação chegar ao navegador. Não reenvie automaticamente: consulte o histórico antes de repetir. Ainda não há chave de idempotência para impedir duplicações nesse caso.

### Preparação PWA

Há um manifesto e uma página estática de indisponibilidade, preparada pelo service worker em contexto seguro (HTTPS ou localhost). Se o aplicativo já tiver sido acessado e preparado, a página informa que não é possível consultar ou alterar OS quando o servidor estiver indisponível. Somente essa página estática é armazenada pelo service worker; respostas da API, dados das OS, anexos e credenciais não são colocados nesse cache. A preparação não implementa operação offline, fila ou sincronização e não comprova instalação em Android, iOS ou Windows. A instalação e o comportamento variam conforme o navegador e devem ser testados em aparelhos reais.

## Iniciar

No Windows, abra `Iniciar App OS.bat`. O iniciador abre o navegador automaticamente quando o servidor estiver pronto e reutiliza uma instância já ativa. Mantenha a janela do servidor aberta enquanto usa o sistema. O aplicativo requer Python disponível pelo comando `py`. Antes do primeiro uso, instale as dependências dos relatórios com `py -m pip install -r requirements.txt`.

## Armazenamento

Os dados são gravados nesta pasta do OneDrive, sem alterar a planilha em `Arquivo Base`:

- `Registros OS/ANO/MÊS/OS_AAAA-MM.json`: OS abertas e em atendimento, organizadas pelo mês de abertura.
- `OS Executadas/ANO/MÊS/Executadas_AAAA-MM.json`: registros completos das OS finalizadas, organizados pelo mês de fechamento.
- `OS Executadas/ANO/MÊS/OS_NN_AAAA-MM-DD.pdf`: relatório da OS encerrada, numerado e datado.
- `Registros OS/ANO/MÊS/Imagens/`: imagens das OS ainda em aberto.
- `OS Executadas/ANO/MÊS/Imagens/`: imagens das OS finalizadas.
- `OS Excluidas/ANO/MÊS/`: registros de auditoria e imagens de OS excluídas antes da finalização.
- `Preventivas Programadas/ANO/MÊS/Preventivas_AAAA-MM.json`: atividades programadas e executores.
- `Configuracoes/regras_2027.json`: parâmetros, máquinas, turnos, equipe e aliases importados da planilha-base.
- `Backups/`: snapshots versionados dos bancos antes de cada atualização e cópias de referência da planilha/configuração.

Ao iniciar ou abrir o histórico, o app cria automaticamente os dois bancos JSON vazios do mês corrente. Cada abertura grava imediatamente no banco do mês informado; a numeração é sequencial global (`OS 01`, `OS 02`...) e considera também as OS arquivadas e excluídas. A mesma identificação acompanha a abertura, o início e o encerramento. Na baixa, o PDF, os dados e as imagens são arquivados antes de remover o registro e as imagens da pasta de OS abertas. Os bancos alterados recebem backups antes da gravação.

Na primeira inicialização após esta atualização, OS já encerradas que ainda estejam em `Registros OS` são arquivadas com seus dados e imagens. O app preserva backups dos bancos originais e interrompe o processo com erro se não conseguir arquivar os dados com segurança.

Na abertura e na baixa podem ser anexadas até cinco imagens JPEG ou PNG por etapa, com até 5 MB por imagem. Além da seleção de arquivos, o botão **Usar câmera** solicita uma foto pela câmera do próprio aparelho, quando compatível com o navegador; fotos e arquivos compartilham o mesmo limite. No computador, conforme o navegador e o dispositivo, pode ser exibido um seletor de arquivos em vez da câmera.

Ao encerrar a OS, o app gera um PDF com identidade visual Reicon, identificação, responsáveis, execução, histórico, sessões de atendimento, imagens e numeração de páginas. Gestores, Supervisores e Manutentores autenticados podem visualizar um PDF atualizado também para OS abertas, em execução ou aguardando retomada; os dados de fechamento aparecem quando disponíveis. A consulta fica em **Abertura de OS > Consultar ordens de serviço**; pesquisar `1`, `01` ou `OS 01` encontra a mesma OS. Na fila do Manutentor também há um botão **PDF** para cada OS.

## Indicadores

Escolha a competência no seletor do painel. As visões anuais incluem:

- Resumo mensal do índice de máquina parada, meta/desvio, tempos médios, utilização e registros a revisar.
- Ranking e mapa de calor de máquinas, com pareto de 80%, disponibilidade, horas paradas, prioridade e tempos médios.
- Indicadores por turno, evolução mensal, ocorrências por dia/hora e comparação do ciclo anterior com o vigente desde 01/01/2027.
- Comparativo e mapa de utilização por manutentor, aproveitamento do atendimento, disponibilidade, ociosidade e Top 5 de espera/atuação.
- Preventivas programadas com executores, desconto de intervalo e união de intervalos para não contar sobreposição com OS duas vezes.
- Verificações de consistência e busca no histórico completo, inclusive OS encerradas.

**Regra do índice oficial:** soma das horas de parada das máquinas incluídas no indicador dividida pelas horas de calendário (24 horas por dia) dos meses com OS; a meta importada é 5%. A parada considera somente registros com `Parada = Sim`. Os limites de revisão da planilha são 240 horas para chegada e 24 horas para atuação.

As médias consideram apenas os horários necessários registrados. Quando não há observações suficientes, o painel mostra `—`. A exportação CSV inclui o histórico de OS abertas e encerradas: `/api/export/orders.csv`.

## Revisão da planilha-base

O arquivo em `Arquivo Base` foi lido em modo somente consulta e permanece sem alterações. Ele contém parâmetros e fórmulas, mas nenhuma OS histórica preenchida. A configuração inicial importada para o app inclui seis manutentores, 14 máquinas no índice, 18 fora dele, turnos e limites de validade. Variantes de grafia de máquinas são consolidadas nos KPIs sem alterar o texto original da OS.

Foram encontrados valores `#N/D` em 48 células auxiliares de cada uma das abas `KPI Manutentores` e `KPI Turnos`; as fórmulas correspondentes usam `NA()` intencionalmente para ocultar pontos sem dados nos gráficos. O backup original, verificado por SHA-256, fica em `Backups/Planilhas`.

## Acessos e turnos

- **Abertura de OS:** exige login e permissão `open_os`. Todas as abas operacionais exigem login.

A tela de abertura mostra aos perfis autorizados o resumo das OS ainda abertas: máquina, solicitante, área elétrica ou mecânica, horário, situação e nomes dos participantes. Não mostra observações ou histórico detalhado. A espera começa na abertura e, após passagem de turno, recomeça na passagem; durante atendimento ativo, é exibido "Em atendimento". A lista é atualizada a cada 30 segundos. OS anteriores à inclusão da área aparecem com área não informada.

- **Gestor principal:** acesso total protegido. Pode cadastrar outros gestores principais, gestores e manutentores e definir os acessos individuais de cada perfil. O cadastro de um gestor existente também pode ser promovido a principal.

Qualquer Gestor autenticado pode excluir OS abertas, em execução ou encerradas, após confirmar a ação e a própria credencial. A exclusão retira a OS das filas, histórico, exportação e indicadores, preservando o número, o registro de auditoria e os backups anteriores. As cópias de OS encerradas também são marcadas como excluídas.
- **Gestor:** acessa apenas as áreas e ações concedidas no cadastro, além de poder excluir OS. A permissão de gestão de perfis permite editar os demais perfis, exceto o gestor principal.
- **Supervisor:** visualiza histórico, fila, indicadores e backups; pode abrir/baixar OS e cadastrar manutentores. Não pode alterar níveis/permissões nem excluir perfis.
- **Manutentor:** vê a fila, pode assumir/entrar na equipe, passar turno e dar baixa conforme os acessos concedidos. Não pode abrir OS, e nomes de manutentores cadastrados são recusados como solicitantes.

Na aba Indicadores, o manutentor acessa somente seu desempenho individual, os totais gerais da equipe e a evolução mensal do índice de parada em relação à meta. A API não envia os indicadores individuais dos demais manutentores para esse perfil.

O gráfico anual de índice de parada compara os 12 meses com a meta máxima configurada, seguindo as séries da planilha-base. Meses sem dados não são apresentados como zero e interrompem a linha do índice.

As permissões podem ser concedidas individualmente por um Gestor autorizado; páginas e operações são autorizadas no servidor, não apenas ocultadas na interface. O aplicativo local também recusa POSTs de origens web externas.

Na primeira execução sem Gestor, o servidor imprime um código de bootstrap de uso único no terminal. Use-o para cadastrar o primeiro Gestor. Depois, entre com o perfil criado e use Gestão > Cadastrar pessoa. Para manutentores, selecione a especialidade (Mecânico, Eletricista ou Predial), turno e situação ativa ou inativa. O Gestor pode editar e reativar o cadastro. Um manutentor inativo não consegue entrar nem usar uma sessão anterior.

O código de liberação do manutentor tem de 3 a 12 dígitos, preserva zeros à esquerda e deve ser único entre os manutentores cadastrados, inclusive inativos. Ele permite entrar nas abas Manutentor e Indicadores e deve ser confirmado ao assumir, passar ou encerrar uma OS. Após cada ação, a sessão do manutentor é encerrada. Gestor e Supervisor usam PIN de 6 a 12 dígitos. Códigos e PINs são armazenados como hashes PBKDF2 com salt. Códigos de três dígitos oferecem baixa segurança; prefira códigos mais longos. O código de bootstrap deixa de funcionar depois do primeiro cadastro. Cada login cria uma sessão de até 8 horas; alterações de acesso revogam sessões anteriores. Após cinco tentativas incorretas há bloqueio temporário.

Ao mudar de aba ou sair da página, a sessão do manutentor é encerrada. Para voltar às abas Manutentor ou Indicadores, informe novamente o código de liberação. Alterações feitas por usuários autenticados exigem a confirmação da própria credencial antes de gravar.

Para alterar a senha ou código de um perfil existente, entre na Gestão com um gestor autorizado, selecione "Editar acesso", informe e confirme a nova credencial e salve. Uma alteração de credencial encerra as sessões anteriores desse perfil.

Cada assunção cria uma sessão vinculada ao perfil autenticado. A passagem exige observações e o próximo turno; somente um manutentor designado ao turno consegue retomar a OS. Mais de um manutentor pode trabalhar na mesma OS, cada qual com horários próprios. A baixa final exige PIN do manutentor ativo; Gestor/Supervisor podem fazer baixa de supervisão conforme suas permissões, com autoria registrada e sem atribuir horas técnicas a eles. As sessões e notas alimentam os KPIs individuais de chegada e atuação.

## Sincronização e acesso

A pasta está dentro do OneDrive, que sincroniza os arquivos com a nuvem quando o cliente OneDrive está ativo. O servidor do app, porém, roda neste computador e aceita conexões somente locais. Para evitar números duplicados e conflitos de sincronização, mantenha uma única instância escrevendo nesses arquivos; não inicie outra cópia do app em outro computador usando a mesma pasta sincronizada.

Para uso simultâneo por vários computadores, será necessário hospedar o sistema em um servidor central com acesso compartilhado, em vez de executar uma instância independente em cada PC.
