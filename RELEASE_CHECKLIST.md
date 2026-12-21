# Checklist de publicação

**Veredito: bloqueado por pendências específicas.**

- [ ] Confirmar que todas as operações de dados dependem do servidor online.
- [ ] Implementar backend em nuvem, banco transacional, migração e reversão sem alterar dados reais prematuramente.
- [ ] Implementar e testar identidade, sessão, autorização, RLS, anexos e revogação.
- [ ] Testar concorrência, idempotência e resultados desconhecidos após falhas de conexão.
- [ ] Validar restauração de backup completo em ambiente separado.
- [ ] Testar carga e falhas com concorrência acordada; executar regressão completa.
- [ ] Testar instalação, reinício e bloqueio de operações sem conexão em Windows, Android e iOS reais.
- [ ] Aprovar infraestrutura, custos, domínio e implantação; não expor dados antes da revisão de segurança.

Já executado: auditoria inicial, cópia de restauração apenas do código, suíte de 32 testes e verificação em navegador da página estática com servidor de teste desligado. Isso não valida a operação offline ou a publicação.
