# Arquitetura: situação e proposta

## Atual

A interface web comunica-se com uma API Python local. Dados, anexos e relatórios estão em arquivos locais; JSON não oferece transações entre arquivos ou coordenação entre processos. A API atual não deve ser publicada na internet. O único recurso offline preparado é uma página estática de indisponibilidade, sem dados operacionais.

## Direção escolhida

Preparar a interface para GitHub Pages, PostgreSQL no Supabase e API Python em hospedagem online adicional, independentes do computador atual, preservando as regras de OS e os perfis existentes. Operações serão somente online; os planos anteriores de sincronização offline foram abandonados. Manter cópias de segurança controladas pela Reicon. A hospedagem da API, a região, as cotas, o plano e os custos ainda não foram aprovados. Não há projeto Supabase configurado.

A migração deve ocorrer primeiro com dados fictícios e depois com uma cópia autorizada: inventariar JSON e anexos, validar a importação e a restauração, comparar contagens e integridade, testar concorrência e prever janela de parada. Os arquivos originais devem permanecer intactos. Uma reversão após escrita no novo banco exige reconciliação das operações feitas nesse intervalo; retornar apenas à cópia antiga perderia essas operações.

O armazenamento de anexos deve ser privado e ter autorização por arquivo. A geração e consulta de PDF também devem respeitar permissões. Nunca colocar credenciais privilegiadas no cliente. O acesso ao banco deve combinar regras de negócio no backend e RLS corretamente configurada; credenciais que ignoram RLS não devem ser expostas ao cliente nem tratadas como prova de que RLS foi aplicada.

O frontend possui manifesto e página estática de indisponibilidade, sem operação offline, e eventualmente poderá ser empacotado para dispositivos móveis. Nenhuma sincronização offline será implementada no escopo atual.

## Verificação pendente

Testar transações, anexos, isolamento por perfil, migração e reversão, restauração de backup, idempotência e carga com a concorrência definida pela Reicon. Mais de 50 usuários cadastrados não implica 50 operações simultâneas; a capacidade necessária ainda precisa ser medida.
