# Operação somente online

A direção atual substitui a proposta anterior de sincronização offline de 30 dias. Não haverá consulta ou gravação de OS sem conexão, fila de sincronização, senha offline ou identificação provisória. Os arquivos atuais não foram migrados.

A interface existente bloqueia operações ao detectar indisponibilidade. Um service worker armazena apenas uma página estática informativa; não armazena dados, anexos ou credenciais. Após timeout de uma gravação, consulte o histórico antes de repetir: ainda não há garantia de idempotência para resultado desconhecido.
