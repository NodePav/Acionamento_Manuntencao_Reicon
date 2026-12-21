# Segurança

## Atual

A API local autentica rotas operacionais e aplica permissões. As sessões e os bloqueios de tentativas estão em memória; códigos de manutentor podem ter somente três dígitos. Esses controles não são suficientes para publicação externa. Não publique a API atual nem os diretórios com dados.

## Direção para a nova versão

- Identidade individual, sessões, recuperação, revogação e autorização de todas as operações no servidor; testes específicos para escalonamento de privilégio.
- RLS no PostgreSQL e proteção de anexos privados como camadas adicionais; não confiar em permissões escondidas apenas na interface.
- Credenciais privilegiadas exclusivamente no servidor, fora de código, logs, documentação e Git. Variáveis públicas do aplicativo não devem conter segredos.
- Não habilitar consulta, gravação ou sincronização offline de dados operacionais. Definir retenção e proteção de aparelhos compartilhados e tratamento de perda do aparelho.
- Não registrar senhas, tokens, imagens ou conteúdo sensível em logs. Definir limites persistentes contra abuso e monitoramento antes da exposição.

Estas medidas são requisitos, não controles já implantados. A política detalhada de dispositivos e a avaliação de ameaças permanecem pendentes.
