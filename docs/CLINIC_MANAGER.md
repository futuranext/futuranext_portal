# Clinic Manager

Produto `clinica` da FuturaNext (antes "Chatbot para Clínicas de Estética"), independente do Barber Manager. Este documento reúne a especificação funcional, a arquitetura, as decisões e o andamento por fase.

## 1. Decisões do responsável (13/12/2026)

| # | Decisão |
| --- | --- |
| C1 | A especificação funcional usa os dados e rotinas comuns em softwares de gestão de clínicas de estética do mercado (seção 3). |
| C2 | O chat de ajuda responde com a base de conhecimento da ferramenta que estiver aberta. Dentro do Clinic Manager, o assistente é o da clínica, com chave, limites e consumo próprios. |
| C3 | No início, um WhatsApp por ferramenta. Como o serviço central tem uma instância por empresa, uma empresa com Barber Manager e Clinic Manager não pode ligar os dois atendentes no mesmo número: o segundo é recusado com orientação. |
| C4 | O responsável cria uma chave OpenAI exclusiva (`FN_CLINIC_OPENAI_API_KEY`). Sem ela, as funções de IA do Clinic Manager ficam indisponíveis e a operação manual continua. |

As diretrizes de independência (não alterar o Barber Manager, schema próprio, chave própria, nenhuma publicação automática) estão no pedido original e valem sobre qualquer item abaixo.

## 2. Arquitetura e isolamento

| Camada | Clinic Manager | Compartilhado (núcleo) |
| --- | --- | --- |
| Banco | Schema privado `clinic_manager` (migrações `0024+`), RLS forçada, grants mínimos ao `fn_app`, sem acesso pela Data API (`anon`, `authenticated`, `service_role` revogados) | `futuranext.organizations`, licença (`futuranext.can_use_tool`) |
| API | `backend/app/modules/clinic_manager/` (rotas em `/api/v1/tenants/{empresa}/clinic`) | Sessão, MFA, `tenant_repository`, `require_tool` |
| Interface | `frontend/js/tools/clinic/` e estilos `.clinic-*` | Registro de ferramentas (`tools/index.js`), componentes de `ui.js` |
| Auditoria | `clinic_manager.audit_log` (quem, quando, tabela, registro e nomes das colunas alteradas, sem valores) | — |

Regras de acesso no banco: cadastros (unidades, salas, equipamentos, profissionais, procedimentos, expediente, configurações) exigem `cliente_admin` da empresa com a ferramenta; clientes e agenda podem ser operados por qualquer usuário da empresa com a ferramenta (recepção). A auditoria só é lida pelo administrador.

O Clinic Manager não importa `barber_bot`, `agenda`, `agenda_models`, `agenda_repository` nem `tool_flow`. As tabelas `futuranext.agenda_*` não recebem dados da clínica.

Alterações no núcleo (fase 1): nome comercial do produto `clinica`, revisão esperada em `database.ready()`, inclusão do router em `main.py` e a linha `clinica` do registro de ferramentas do frontend. A rota antiga `/tools/clinica/agenda` continua no código do módulo compartilhado de agenda (não foi alterado), mas a interface não a usa mais.

**Dados existentes.** Em 13/12/2026, a Estética Paraíso (única empresa com `clinica`) tinha 0 linhas nas tabelas `futuranext.agenda_*`. Não há dados a migrar; a licença e os vínculos foram preservados. Se surgirem dados antes da publicação, a migração precisa de uma etapa própria, restrita a `tool_slug = 'clinica'`, idempotente e conferida por contagem.

## 3. Especificação funcional

Funções comuns no mercado de gestão de clínicas de estética, organizadas pela fase em que entram.

### Fase 1 — base operacional (implementada)

- **Procedimentos:** nome, categoria, descrição, duração, preço, protocolo (sessões recomendadas e intervalo), equipamento usado, necessidade de sala, exigência de anamnese, preparo e cuidados, permissão para agendamento automático e quem realiza.
- **Equipe:** profissionais com especialidade, registro no conselho, contato, comissão padrão e procedimentos que realizam.
- **Expediente:** por profissional e dia da semana, com vários turnos; não sobrepõe; não encolhe se deixar atendimento futuro fora.
- **Estrutura:** unidades (opcional), salas e equipamentos (com próxima manutenção).
- **Clientes:** nome, nome social, celular, e-mail, nascimento, CPF validado e único, gênero, endereço, origem, observações administrativas, autorização de contato por WhatsApp e por e-mail (com data do consentimento), histórico, faltas, último e próximo atendimento, busca por nome, celular ou CPF.
- **Agenda:** horários livres por procedimento (expediente do profissional, agenda, sala livre e equipamento livre), agendamento com escolha automática de sala, encaixe fora do expediente, situações `agendado → confirmado → chegou → concluído`, falta e cancelamento com motivo, remarcação, bloqueios de profissional, sala ou equipamento, quadro do dia por profissional e total previsto. O banco impede sobreposição por profissional, sala e equipamento, e pedidos repetidos (mesmo `request_id`) não duplicam.
- **Configurações:** antecedência mínima (para o atendimento automático), horizonte da agenda, prazo de cancelamento e intervalo entre horários.

### Fase 2 — clínico e comercial (implementada, `0025_clinic_records`)

- **Acesso aos dados de saúde:** só o administrador da clínica e os profissionais ligados a um usuário do portal (campo "Usuário do portal" no cadastro do profissional) leem e gravam anamnese, evolução, fotos e documentos (`clinic_manager.can_clinical`). A recepção vê apenas o aviso "Anamnese pendente" na agenda (`clinic_manager.anamnesis_ok`), nunca o conteúdo. O banco aplica a regra mesmo que a API erre.
- **Anamnese:** modelos por empresa (Configurações) com perguntas sim/não, texto ou escolha, obrigatórias ou não, e perguntas cujo "sim" gera alerta (gestante, alergia, marcapasso…). Alterar as perguntas cria nova versão; a ficha guarda a cópia das perguntas respondidas, os alertas, a confirmação do cliente e a validade (dias do modelo). Fichas não são alteradas nem apagadas.
- **Prontuário:** evolução em texto por cliente (e opcionalmente por atendimento), com o profissional do usuário que escreveu; sem edição nem exclusão — correção é nova anotação.
- **Fotos e documentos:** JPG, PNG, WEBP ou PDF até 5 MB, tipo conferido pelo conteúdo, cifrados com AES-GCM (chave `FN_FISCAL_MASTER_KEY`, associada à empresa e ao arquivo) e servidos com `Cache-Control: no-store`. Só o administrador remove (o conteúdo cifrado é apagado e o registro fica marcado).
- **Pacotes:** venda de N sessões de um procedimento, com valor e validade opcional; o agendamento pode usar uma sessão do pacote (valor zero no atendimento). Sessões concluídas e faltas consomem; agendadas reservam; canceladas devolvem. O banco serializa as reservas da empresa, então não há venda de sessão além do saldo. Pacote com sessão agendada não pode ser cancelado.
- **Orçamentos:** itens (procedimento × sessões × valor), desconto, validade e observações. Aprovar cria um pacote por item, com o desconto repartido proporcionalmente sem perder centavos; orçamento vencido não pode ser aprovado; decidido não muda.

### Fase 3 — financeiro e estoque (implementada, `0026_clinic_finance`)

- **Comanda (aba Comandas e caixa):** aberta pelo botão "Abrir comanda" do atendimento agendado, confirmado, em andamento ou concluído (pedido da LK em 17/12/2026; não exige registrar chegada nem abrir caixa — não há abertura de caixa); ao fechar a comanda, o atendimento que já começou é concluído (uma por atendimento, já com o procedimento, o profissional e a comissão dele) ou avulsa, para venda de produto ou pacote. Itens: procedimento, produto à venda ou pacote do cliente (cobrado uma vez; a sessão de pacote entra com valor zero e sem comissão). Desconto até o subtotal; pagamentos em dinheiro, Pix, débito, crédito à vista ou parcelado (até 24×), nunca acima do valor em aberto. Fecha só com itens e pagamentos que somam o total; fechada ou cancelada não muda mais. A recepção opera a comanda.
- **Caixa do dia:** recebido, taxas e líquido por forma de pagamento, comandas fechadas e abertas.
- **Taxas (Financeiro):** percentual por forma de pagamento, gravado em cada pagamento no momento do registro (alterar a taxa não muda o passado).
- **Comissões:** percentual do profissional (procedimentos e pacotes) e do produto (quando há vendedor), sobre o valor do item menos a parte proporcional do desconto e das taxas, sem perda de centavos.
- **Despesas (Financeiro, só administrador):** categoria, fornecedor, vencimento, pagamento e cancelamento; vencidas não pagas aparecem em destaque.
- **Estoque com lotes:** produtos de uso, de venda ou ambos, unidade, preço, mínimo e comissão. Entradas criam lotes (código, validade, custo); a baixa sai do lote que vence primeiro. A recepção registra consumo em atendimento; a venda baixa ao fechar a comanda; ajuste de contagem e perda são do administrador e pedem motivo. Movimentos são imutáveis; o banco só deixa a recepção baixar saldo existente (`clinic_manager.take_from_lot`), nunca aumentar ou deixar negativo. Avisos de repor e de vencimento em 30 dias.
- **Relatórios (Financeiro, só administrador):** faturamento bruto, descontos, taxas, receita líquida, comissões, despesas pagas e resultado do período; comissões por profissional; faturamento por procedimento e por forma; agenda (concluídos, cancelados, faltas e taxa de faltas); aniversariantes do mês; clientes sem retorno há mais de 90 dias; estoque a repor ou perto do vencimento.

### Fase 4 — atendente pelo WhatsApp (implementada, `0027_clinic_whatsapp`)

- **Aba WhatsApp:** aceite por e-mail, QR Code, conexão e desconexão pela tela padrão da plataforma; ao conectar, o servidor cria o webhook próprio da clínica (`/api/v1/integrations/clinic/whatsapp/{empresa}`) e uma chave de envio, guardados cifrados em `clinic_manager.wa_channel`. Webhook e chave nunca aparecem no portal: para empresas com o Clinic Manager, a ferramenta WhatsApp avulsa (que mostra webhook e chaves de API) fica oculta e o link dela leva à aba WhatsApp da clínica, como já acontece com o Barber Manager. A tela também liga ou desliga o atendente, os lembretes (horas antes), o convite a clientes sem retorno (dias), a saudação e um texto livre de informações da clínica. Desde 16/12/2026 a saudação é colocada pelo próprio sistema (não pela IA) no início da primeira resposta de cada conversa nova: sem mensagem enviada ao contato na última 1 h (`wa_contacts.last_outbound_at`, que não muda quando a resposta é refeita). Aceita `{cliente.nome}` e `{empresa.nome}`; vazia, usa "Olá! Aqui é o atendimento virtual da …". O cumprimento curto que a IA puser no começo ("Olá!", "Boa tarde, Ana!") é retirado para não duplicar; o aviso de instabilidade vai sem saudação.
- **Um WhatsApp por ferramenta:** o atendente da clínica não é ligado se a empresa tem o Barber Manager (licença ou canal do atendente) nem se o número já envia eventos a outra integração (webhook da ferramenta WhatsApp); a tela explica o motivo. Se outra integração passar a receber os eventos depois, a tela avisa. Limitação conhecida: o código do Barber Manager não foi alterado, então numa empresa que tenha os dois produtos é ele quem prevalece ao conectar.
- **Fila e worker próprios:** eventos cifrados em `clinic_manager.wa_events` (telefone só como HMAC), processados por cliente em ordem pelo worker `FN_CLINIC_WORKER_ENABLED`, independente do worker do Barber Manager. O atendente roda no contexto `fn.bot = 'clinica'` (`clinic_manager.bot_scope`): lê cadastros, agenda e pacotes, cria clientes e agendamentos de origem WhatsApp e muda a situação deles; não lê prontuário, anamnese, fotos, comandas nem despesas.
- **O que o atendente faz:** informa procedimentos, preços, duração, preparo e cuidados gerais; mostra horários livres (respeitando antecedência mínima, horizonte, expediente, salas e equipamentos); agenda, remarca e cancela **só depois do "sim" do cliente** (a ação fica pendente e não pode ser confirmada na mesma resposta da IA); confirma presença; informa sessões dos pacotes; passa para a equipe quando pedem, em reclamações ou dúvidas de saúde. Nunca diagnostica nem indica tratamento. Áudio e imagem não são processados (pede para escrever).
- **Lembretes e retorno:** lembrete uma vez por agendamento, só para clientes que autorizaram WhatsApp; convite a clientes sem atendimento há N dias, no máximo uma vez a cada N dias. SAIR/PARAR encerra as mensagens automáticas.
- **Aba Atendimentos:** conversas (as com a equipe primeiro), histórico, assumir, devolver ao atendente e responder pelo WhatsApp (responder assume a conversa).
- **Limites e consumo:** `FN_CLINIC_WHATSAPP_DAILY_LIMIT` chamadas de IA por empresa por dia; ao atingir, a conversa vai para a equipe. Cada chamada grava tokens, modelo, tempo e situação em `clinic_manager.ai_usage` (sem o conteúdo).

### Fase 5 — assistente do portal, consumo de IA e e-mails (implementada, `0028_clinic_ai_email`)

- Assistente da clínica no mesmo ícone flutuante de ajuda: dentro do Clinic Manager a janela passa a usar `POST /api/v1/tenants/{id}/clinic/assistant`, com manual próprio (`app/modules/clinic_manager/manual.md`), chave e modelo `FN_CLINIC_OPENAI_*`, limite por empresa (`FN_CLINIC_PORTAL_AI_DAILY_LIMIT`, contado em `ai_usage`) e por pessoa (40/dia), e `FN_CLINIC_PORTAL_AI_ENABLED`. O contexto leva só contagens do dia (atendimentos, comandas abertas, conversas esperando a equipe; para o administrador, recebido no mês e despesas a vencer), nunca nomes, contatos ou dados de saúde. O histórico fica no navegador, separado do chat de ajuda geral.
- A ajuda geral do portal recebe a ferramenta aberta (`?ferramenta=`) e prioriza a parte do manual sobre ela; chave e comportamento existentes mantidos.
- Consumo de IA: cada chamada (WhatsApp e portal) grava empresa, assistente, modelo, tokens de entrada, cache e saída, tempo e situação. Página `/admin/consumo-ia` para a administração da plataforma, com filtros por período, empresa, assistente, modelo e situação, totais e custo estimado pela tabela `clinic_manager.ai_prices` (preço por milhão de tokens, editável por quem gerencia produtos; modelos sem preço aparecem destacados e fora do total). A clínica vê o próprio uso do mês em Configurações, sem custo.
- E-mails pelo Zoho já configurado (`first_access_mailer`, sem mudar os e-mails existentes), com modelos próprios: confirmação e cancelamento (agenda e atendente do WhatsApp), lembrete 24 h antes, vencimento de pacote em 7 dias, orçamento e recibo (botões "Enviar por e-mail"). Fila `clinic_manager.email_outbox` com uma linha por empresa + tipo + referência (sem repetição; remarcar gera nova confirmação). O envio roda sem usuário no contexto `fn.bot = 'clinica-mail'`, só lê o necessário, confere e-mail e autorização do cliente na hora e nunca inclui anamnese, prontuário ou fotos. Situação dos envios em Configurações.

### Importação de dados e saldo do cliente (implementada, `0030_clinic_import_credit`)

- Aba "Importar dados" (só administrador): recebe os relatórios em Excel/CSV do Avec — 0004 clientes, 0051 agendamentos, 0067 pacotes ativos, 0006 créditos e dívidas e a lista de serviços — e reconhece cada arquivo pelas colunas (`importer.py`, até 6 arquivos, 3 MB cada e 6 MB somados). `POST /clinic/import/preview` confere sem gravar e lista os serviços da agenda sem procedimento e os profissionais, com sugestão; `POST /clinic/import/apply` grava tudo numa transação, sob trava por empresa.
- Cada registro importado fica em `import_links` (origem + chave externa → id local), então importar de novo não duplica. Clientes são casados por CPF, celular + nome ou nome único; entram sem autorização de WhatsApp e e-mail. Serviços viram procedimentos fora do agendamento online, ligados a todos os profissionais ativos. Agendamentos entram com origem `importacao` (cancelados e passados não concluídos ficam de fora, a não ser que se escolha importá-los como concluídos); se um encaixe do Avec colidir com o atendimento seguinte, é encurtado até ele. Pacotes entram só com as sessões restantes e valor zero. Cada importação gera um resumo em `import_runs`.
- Saldo do cliente (`client_credits`): crédito positivo, dívida negativa, só inclusão (nunca edição). Origens: importação, lançamento manual do administrador (aba "Saldo" da ficha) e uso na comanda. Na comanda, a forma "Saldo do cliente" aparece quando há crédito; não tem taxa, e ao fechar a comanda o valor usado é debitado (com nova conferência do saldo, sob trava do cliente).
- Encaixe simultâneo (decisão de 15/12/2026): o encaixe, feito só pela equipe, pode ficar fora do expediente e no mesmo horário de outro atendimento do profissional (a restrição de sobreposição ignora encaixes). Atendimentos comuns e os do atendente do WhatsApp só entram em horário livre: a API confere, sob a trava do profissional, que não caiam sobre outro atendimento, encaixe incluído. Sala e equipamento continuam sem sobreposição. Não haverá link de agendamento online: o atendente do WhatsApp agenda sozinho os procedimentos marcados "Pode ser agendado pelo atendimento automático" (na importação, os que têm preço).
- Testes: `tests/test_clinic_import_postgres.py` (leitura dos formatos, prévia sem gravar, escolhas obrigatórias, importação e reimportação idempotente, permissões, saldo usado na comanda).

### Pré-venda de sessões e nova navegação (implementada, `0031_clinic_prepaid`)

- Pedido da LK (15/12/2026): o cliente compra sessões avulsas (ex.: 2 limpezas), faz uma hoje e deixa a outra paga. Na comanda, o item de procedimento tem "das quais para depois (pré-venda)"; ao fechar a comanda, essas sessões viram um crédito de sessões do cliente (pacote com `sale_id`, valor = sessões × preço do item), que não pode ser cobrado de novo.
- Baixa automática: ao agendar, a sessão já paga (pacote ou pré-venda, a que vence primeiro) vem escolhida; ao abrir a comanda de um atendimento sem pacote, se o cliente tem sessão paga daquele procedimento ela é baixada (item com valor zero e `session_package_id`); ao incluir o procedimento à mão na comanda, a opção "usar sessão já paga" vem marcada. Cancelar a comanda devolve a sessão. O saldo de sessões soma atendimentos concluídos/faltas e baixas em comandas não canceladas.
- Navegação em dois níveis (Agenda, Clientes, Caixa e estoque, Marketing, WhatsApp, Cadastros, Configurações) e tela mais larga no portal. Agenda com visão de dia (grade de horários por profissional, expediente destacado, linha da hora atual, encaixes simultâneos lado a lado e detalhes num painel lateral), semana e mês.
- Busca digitável (palavras em qualquer ordem, sem acento; `localSearch` sobre o `combobox` compartilhado, sem alterá-lo) do procedimento no novo agendamento e do item na comanda; Cadastros › Procedimentos com busca por nome/categoria e paginação (10/25/50/todos, Anterior/Próxima). Pedido da LK, 17/12/2026.
- Ficha do cliente em janela (pop-up, `openClientDialog`), aberta pela lista de clientes e pelo botão "Ficha do cliente" do painel do atendimento na agenda (pedido da LK, 17/12/2026). Lista de clientes com filtros de procedimento (atendimento não cancelado ou pacote do procedimento), "Só com pacote ativo" (pacote ativo, não vencido, com sessões livres), quantidade 10 (padrão)/25/50/todos (`GET /clients?limit=0` = todos; sem `limit` continua 200 para as outras buscas) e coluna de sessões livres; cada linha traz `total` (quantos atendem ao filtro).
- Celular (até 640px): ficha e comanda em janela de tela cheia, abas da ficha em grade de 3 colunas e tabelas do Clinic Manager (`table()` em `common.js`, com `data-label` por célula) viram cartões com o nome da coluna ao lado do valor, sem rolagem lateral (18/12/2026).

### Marketing, fidelidade, duplicados e relatórios (implementada, `0032_clinic_growth`)

- Clube de assinatura: planos (mensalidade + sessões por mês de cada procedimento, administrador) e assinaturas dos clientes (recepção). A mensalidade é um item da comanda ("Mensalidade do clube", uma por mês de referência); ao fechar, as sessões do mês viram pacote com `subscription_id`, valor rateado e validade no fim do mês. Pausar/cancelar não apaga sessões pagas.
- Vale-presente: vendido na comanda (código de 8 caracteres, pendente até a comanda fechar), usado como forma de pagamento "Vale-presente" com o código, até o saldo; sem taxa. Cancelamento pelo administrador.
- Cashback (programa de fidelidade): percentual e valor mínimo em Marketing › Fidelidade; ao fechar a comanda, credita no saldo do cliente o percentual do que foi pago (sem contar saldo do cliente e vale-presente).
- Campanhas segmentadas pelo WhatsApp (administrador): filtros combinados (fez/nunca fez procedimentos, dias desde o último atendimento, mínimo de atendimentos, aniversário, origem, pacote ativo, sem horário futuro), prévia, envio gradual (10 por rodada do atendente) só para clientes com WhatsApp autorizado e sem "SAIR"; cancelável.
- Cadastros repetidos (administrador): grupos por celular ou nome; a junção (`clinic_manager.merge_clients`) move agenda, prontuário, comandas, pacotes, saldo, assinaturas e conversas para o cadastro mantido, completa dados em branco e inativa o repetido.
- Clientes › Relacionamento (`GET /client-insights`, recepção e administrador, sem valores): aniversariantes do mês do período, clientes sem retorno há 90 dias, taxa de retorno, mapa de calor de horários (dia da semana × hora) e origem dos novos clientes. O Financeiro fica só com dinheiro e estoque.

### Nota fiscal por comanda (implementada, `0033_clinic_invoices`)

- Configurações › Nota fiscal: certificado A1 e parâmetros próprios da ferramenta `clinica` (mesmo cofre e mesmos campos do Emissor Nacional; enviar o certificado exige verificação em duas etapas) e numeração própria da DPS (`clinic_manager.invoice_counters`; usar série diferente da ferramenta Emissor Nacional).
- Na comanda fechada, "Emitir nota fiscal": só serviços (procedimentos, pacotes, mensalidades) com desconto rateado; tomador = cliente com CPF ou CPF/CNPJ informado. Sem resposta do Emissor Nacional a nota fica "Sem resposta" e a próxima tentativa consulta a DPS antes de reenviar. XML da NFS-e para download.

## 4. Configuração (fases 4 e 5)

```env
FN_CLINIC_OPENAI_API_KEY=
FN_CLINIC_OPENAI_MODEL=gpt-4o-mini
FN_CLINIC_WHATSAPP_BOT_ENABLED=true
FN_CLINIC_PORTAL_AI_ENABLED=true
FN_CLINIC_WORKER_ENABLED=true
FN_CLINIC_WHATSAPP_DAILY_LIMIT=3000
FN_CLINIC_PORTAL_AI_DAILY_LIMIT=500
FN_CLINIC_OPENAI_MAX_OUTPUT_TOKENS=1000
FN_CLINIC_OPENAI_TIMEOUT_SECONDS=30
```

Nenhuma dessas variáveis recorre às chaves `FN_BOT_*` do Barber Manager.

## 5. Testes e preservação

- `tests/test_clinic_manager_postgres.py`: renomeação sem tocar no Barber Manager, permissões de recepção e administrador, horários livres, agendamento, sobreposição, encaixe, fluxo de situação, remarcação, auditoria sem valores, concorrência e idempotência, salas e bloqueios, expediente protegido, validação e busca de clientes, isolamento entre empresas e entre produtos, e ausência de linhas da clínica nas tabelas `agenda_*`.
- `tests/test_clinic_records_postgres.py`: prontuário invisível à recepção (API e banco), profissional ligado ao usuário, usuário de fora recusado, fichas com obrigatórias e alertas, evolução imutável, auditoria sem conteúdo, arquivos cifrados com checagem de tipo e remoção, saldo de pacotes, cancelamento protegido e aprovação de orçamento com desconto repartido.
- `tests/test_clinic_finance_postgres.py`: lotes por validade, consumo pela recepção, saldo protegido no banco, ajuste e perda do administrador, comanda do atendimento até o fechamento com desconto, parcelas e taxas, baixa de estoque na venda, caixa, despesas e relatório com comissões exatas, pacote cobrado uma vez e sessão sem valor, isolamento entre empresas.
- `tests/test_clinic_whatsapp_postgres.py`: webhook com assinatura e canal próprios, evento cifrado sem telefone em claro e fora da fila do Barber Manager, agendamento só após a confirmação do cliente, consumo registrado, conversa assumida pela equipe sem resposta automática, atendente sem acesso a prontuário e comandas, contexto do Barber Manager sem acesso à clínica, transferência, limite diário, SAIR, lembrete único e bloqueio quando a empresa usa o Barber Manager.
- `tests/test_clinic_assistant_postgres.py`: assistente com manual e indicadores sem nomes ou telefones, recepção sem números financeiros, limite diário da empresa, consumo gravado com tokens em cache, desligamento por variável, painel e preços restritos à plataforma com custo exato, uso da própria clínica, ajuda geral priorizando a ferramenta, e-mails só com autorização, sem repetição, cancelamento, lembrete, vencimento de pacote e recibo sem dados de saúde.
- `tests/test_clinic_availability.py`: cálculo de horários livres, sala, equipamento e alinhamento do passo.
- A cada fase: suíte completa, lint e comparação das assinaturas (sha256) dos arquivos do Barber Manager e das migrações com o estado de referência (`cfaec24`).

## 6. Publicação e reversão

Pré-venda: migração `0031_clinic_prepaid`, nova imagem da API e site. Reversão: `alembic downgrade 0030_clinic_import_credit` (as pré-vendas continuam como pacotes comuns; baixas feitas direto na comanda deixam de contar no saldo de sessões).

Importação e saldo: migração `0030_clinic_import_credit`, nova imagem da API, Caddy (limite de 13 MB para `clinic/import/(preview|apply)`) e site. Reversão: `alembic downgrade 0029_fiscal_emission` apaga saldos e vínculos de importação (os clientes, procedimentos e agendamentos importados continuam); fazer só a partir do backup.


Publicar só com autorização. As fases 1 a 5 exigem backup, migrações `0024_clinic_manager` a `0028_clinic_ai_email`, atualização da revisão conferida pelo script de aplicação (hoje `0023_barber_clients`) e nova imagem da API e do site; o atendente e o assistente só funcionam com `FN_CLINIC_OPENAI_API_KEY` configurada, e os e-mails usam o Zoho já configurado (sem ele, os pedidos ficam na fila). Antes de usar o painel de consumo, cadastrar os preços vigentes do modelo em `/admin/consumo-ia`. Reversão: `alembic downgrade 0023_barber_clients` remove o schema `clinic_manager` (inclusive fichas, evoluções e arquivos) e devolve o nome antigo do produto; depois, voltar a imagem anterior da API. Com dados reais de clientes, fazer a reversão só a partir do backup.

## 6.1 Ajustes de 16/12/2026

- **Atendente do WhatsApp, cliente sem cadastro**: em 15/12 um cliente novo informou o nome e o atendente respondeu que "houve um erro" e não agendou. Causa provável (reproduzida em teste; os logs daquela hora se perderam com a troca do contêiner): com o nome, a IA preparou o agendamento e chamou `confirmar` na mesma resposta; a regra exige o sim depois do resumo e recusa, e a IA tratou a recusa como erro. Correção: a recusa explica que não é erro e manda mostrar o resumo e perguntar; o prompt diz que um sim anterior (antes do nome) não vale e que `confirmar` nunca vem na mesma resposta; recusas de ferramentas vão para o log como `clinic_bot_tool_refused` (só ferramenta e motivo fixo, sem dados do cliente). Teste: `test_clinic_whatsapp_newclient_postgres.py`.
- **Tela cheia**: botão no cabeçalho (Fullscreen API sobre `.clinic-manager`, inclusive o painel de detalhes; sem a API, como no iPhone, ou se o navegador recusar, a classe `clinic-kiosk` fixa a ferramenta sobre a janela inteira), relógio, atualização da agenda a cada minuto em tela cheia e Wake Lock. Sem estilo inline (CSP). Não usa código do Barber Manager.

### Confirmação pelo WhatsApp enviada pela equipe (21/12/2026, `0038_clinic_confirmation`)

Pedido de 21/12/2026. No painel do atendimento **agendado e futuro**, o bloco "Confirmação pelo WhatsApp" traz o texto pronto (`confirmation_text`: nome, clínica, procedimento, profissional, dia e hora, com emojis), editável, e o botão "Enviar confirmação" (`GET`/`POST /clinic/whatsapp/appointments/{id}/confirmation`). Decisões do responsável:
- a equipe confirma à mão: ao enviar, a conversa passa para a equipe (`mode = 'human'`, motivo "Confirmação enviada pela equipe"), então o "SIM" do cliente não é tratado pelo atendente nem muda a situação; a equipe clica em "Confirmar" na agenda;
- pode enviar a cliente sem autorização de WhatsApp no cadastro (a tela avisa); quem respondeu SAIR/PARAR continua bloqueado;
- a mensagem fica na conversa como autor `equipe` (`event_id = confirmacao:<atendimento>:<pedido>`, sem duplicar ao repetir o pedido) e marca `reminded_at`, para o lembrete automático não sair de novo.

A `0038` só cria a política que deixa a equipe abrir o contato (`wa_contacts`) de um cliente que nunca escreveu; antes só o atendente criava. Reversão: `alembic downgrade 0037_mfa_opt_in`. Teste: `test_team_sends_appointment_confirmation`.

### Vários procedimentos no mesmo atendimento (21/12/2026, `0039_clinic_appointment_groups`)

Pedido de 21/12/2026 (opção B: reservar a agenda de cada profissional, não só incluir na comanda). Depois de agendar, o painel "Novo agendamento" oferece "+ Adicionar outro procedimento a este atendimento": o cliente fica fixo, o procedimento e a profissional podem ser outros, e os horários livres começam no fim do anterior ("Mostrar o dia todo" libera o mesmo horário com outra profissional; o encaixe também vale). "Concluir atendimento" encerra.
- Banco: `appointments.group_id` aponta para o primeiro horário (o grupo é `coalesce(group_id, id)`); juntar por um horário extra aponta para o primeiro. Só o mesmo cliente; atendimento cancelado ou com comanda fechada não recebe mais procedimentos.
- Cada horário continua sendo um atendimento na agenda da sua profissional, com regras de expediente, sobreposição, sala e equipamento próprias; remarcar e cancelar são por horário. O cartão mostra o selo "N procedimentos".
- Comanda: uma só, presa ao primeiro horário (o índice único `sales_appointment` continua valendo). "Abrir comanda" em qualquer horário do grupo abre a mesma, com um item por procedimento (profissional e comissão de cada um; sessão de pacote ou já paga como no atendimento único). Procedimento agendado com a comanda já aberta entra nela. Fechar conclui todos os horários que já começaram.
- A confirmação pelo WhatsApp lista todos os procedimentos do atendimento, com hora e profissional. O e-mail de confirmação continua saindo por horário.
- Reversão: `alembic downgrade 0038_clinic_confirmation` (os horários ficam como atendimentos separados). Teste: `test_several_procedures_in_one_visit_share_one_sale`.

### Dados da clínica: endereço, Google Maps e contatos (22/12/2026, `0040_clinic_contact`)

Pedido de 22/12/2026. Em Configurações, o administrador da clínica preenche "Dados da clínica": endereço, link do Google Maps, como chegar (referência, estacionamento), telefone, Instagram, site e e-mail (`PUT /clinic/settings/contact`; a visão geral devolve `contact`). Os dados são da empresa, não de clientes, e ficam no Clinic Manager (colunas novas em `clinic_manager.settings`, sem mexer no perfil da plataforma nem no Barber Manager).
- Validação: o link do Maps precisa ser `https://` de um domínio do Google (`maps.app.goo.gl`, `goo.gl`, `google.*`, `g.page`); o Instagram é guardado como `@perfil` (aceita o link do perfil); site sem `https://` ganha o prefixo; e-mail em minúsculas.
- Uso: endereço (📍) e link do Maps (🗺️ Como chegar) entram na mensagem de confirmação enviada pela equipe e no lembrete automático (`location_lines`); o atendente virtual recebe todos os dados no bloco "DADOS DA CLÍNICA" (`contact_block`) e só informa endereço e contatos que estão ali. O e-mail de confirmação continua usando o endereço da unidade.
- Reversão: `alembic downgrade 0039_clinic_appointment_groups`. Teste: `test_admin_saves_clinic_contact_for_messages_and_bot` (e o link do Maps em `test_reminder_is_sent_once` e `test_team_sends_appointment_confirmation`).

## 7. Sugestões futuras (não implementadas)

- Módulo compartilhado de agenda (`agenda_models.AgendaSlug`) ainda aceita `clinica`; pode ser restringido a `barbearia` numa mudança separada do Barber Manager, se o responsável quiser.

### Agendamento pelo WhatsApp que não se efetivava (16/12/2026)

Caso: depois do "Sim" do cliente, o atendente respondeu "não consegui localizar o procedimento". Os códigos (id) de procedimento e profissional vêm das ferramentas e não ficam no histórico da conversa; numa mensagem seguinte a IA passou os nomes e `agendar`/`horarios` só aceitavam códigos. Agora:
- `agendar` e `horarios` aceitam o código ou o nome (sem acento/maiúsculas; igual ou contido sem ambiguidade), só entre procedimentos ativos com agendamento pelo WhatsApp e profissionais que fazem o procedimento.
- A ação preparada guarda o resumo, e as instruções da IA mostram "AÇÃO PREPARADA, AGUARDANDO O SIM DO CLIENTE" enquanto vale (30 min): com o sim, ela chama só `confirmar`.
- O cadastro do cliente novo é criado só depois de o horário passar pelas verificações (antes era criado mesmo quando o agendamento era recusado).

### Saudação também no "Oi" (16/12/2026)

Mensagem que é só um cumprimento ("Oi", "Olá", "Bom dia", "Oi, tudo bem?") também conta como conversa nova (`only_salutation`), mesmo menos de 1 h depois da última resposta: a saudação abre a resposta. Caso: "Oi" 1h25 depois da última resposta recebeu só "Olá! Como posso te ajudar hoje?". O intervalo que abre conversa nova passou de 6 h para 1 h (pedido de 16/12/2026).

### Uma confirmação só no WhatsApp (16/12/2026)

Caso (10:21): o cliente precisou dizer "sim" três vezes e, no fim, a IA escreveu "confirmado" sem gravar (log `clinic_bot_replied` com `changed: []`); por isso a reserva não aparecia no portal. Agora:
- Se a última mensagem do atendente perguntou se confirma e o cliente responde um aceite curto ("sim", "pode", "ok", "Sim, pode confirmar"; sem "não" nem outro pedido), o próprio sistema executa a ação preparada, sem a IA, e envia o comprovante ("Pronto, agendamento confirmado! procedimento com profissional em dia às hora, valor …"). Log `clinic_bot_confirmed`.
- Se a IA só escreveu o resumo sem preparar, no "sim" ela pode preparar e confirmar na mesma resposta (o sim já foi dado).
- Se a gravação for recusada (horário ocupado, em cima da hora), a IA explica e oferece outra opção.
- Regras da IA: chamar agendar antes de mostrar o resumo, perguntar uma vez só e nunca dizer "agendado/confirmado" sem a ferramenta.

### Conferência das respostas do atendente (16/12/2026, 10:40)

Caso: com o fluxo de confirmação única no ar, a IA (gpt-4o-mini) ainda escreveu "preparado" e "confirmado" sem chamar nenhuma ferramenta (log só com `clinic_bot_replied`, `changed: []`, sem `tool_ok`/`tool_refused`). Agora, antes de enviar:
- resposta que pede confirmação sem ação preparada (nesta resposta ou ainda válida) volta para a IA uma vez com a correção "[sistema] … chame agendar agora" (`clinic_bot_reply_corrected`, `problem=unprepared`);
- resposta que diz "está agendado/confirmado/cancelado" sem a ferramenta ter gravado volta uma vez (`problem=claimed`); se insistir, não é enviada: o cliente recebe "não consegui concluir o agendamento por aqui…" e a conversa passa para a equipe (`clinic_bot_reply_blocked`);
- cada ferramenta usada vai para o log (`clinic_bot_tool_ok` / `clinic_bot_tool_refused`, só o nome e o motivo fixo);
- recusa na hora de gravar o "sim" (horário ocupado, sala, prazo) é explicada pela IA com o motivo do sistema.

### Códigos curtos e horários sempre atuais (16/12/2026, 11:04)

Caso: a IA repetiu os horários de uma mensagem antiga (11:30 já em cima da hora), inventou outros e depois recebeu "não encontrado" ao copiar os ids longos (UUID). No fim, esgotou as tentativas e disse que a equipe continuaria sem passar a conversa. Agora:
- as ferramentas mostram códigos de 6 caracteres (`code()`, início do UUID) para procedimento, profissional e agendamento; o sistema aceita código curto, UUID ou nome;
- `agendar` recusa na hora um horário em cima da hora ou ocupado ("chame horarios e ofereça os livres agora");
- regra da IA: sempre chamar horarios antes de oferecer ou aceitar horário; nunca repetir horários antigos;
- tentativas esgotadas (agora 8 rodadas) passam de fato a conversa para a equipe (`clinic_bot_rounds_exhausted`).

### Agenda do dia mais espaçada (16/12/2026)

Atendimentos de 30 min ficavam com ~40 px e cortavam o nome. A escala da grade do dia agora acompanha o atendimento mais curto do dia (48 px no mínimo para ele; entre 1,6 e 2,4 px por minuto, antes 1,3 fixo). O cartão mostra início–fim e até 3 linhas de cliente e procedimento.

### Atendimento consultivo e etiqueta "Atendimento humano" (16/12/2026)

Pedido da dona da KA Beauty Clinic: atendimento mais humanizado, sem mandar valor de cara.
- Instruções da IA (seção ATENDIMENTO CONSULTIVO): diante de uma queixa (gordura localizada, flacidez, manchas…), acolher, perguntar a queixa principal e a região, citar até 3 tipos de tratamento sem preço e indicar uma avaliação com a profissional — agendando o procedimento com "avaliação" no nome, se existir, ou passando para a equipe com o motivo "Avaliação: queixa e região". Valores só quando o cliente pergunta (para queixa: depende da avaliação; procedimento já escolhido: informa). O resumo de confirmação mantém o valor. Quem já sabe o que quer agenda direto.
- Etiqueta vermelha "Atendimento humano" (motivo no texto ao lado ou ao passar o mouse) em WhatsApp › Conversas (lista e conversa aberta) e em Clientes (lista e ficha), e contador de conversas com a equipe no grupo WhatsApp e em Conversas. Vem de `wa_contacts.mode = 'human'` (sem quem pediu para sair); some ao tocar em "Devolver ao atendente automático".

