# Barber Manager — proposta de arquitetura (para aprovação)

Ferramenta `barbearia`, antes chamada "Chatbot para Barbearias". Este documento responde à seção 26 do briefing "FuturaNext Barber": analisa o que já existe, propõe arquitetura, dados, motor de agenda, fluxos da IA, telas, riscos, esforço, custos, backlog e MVP.

**O desenvolvimento completo só começa depois da aprovação deste documento.** Até agora foram entregues apenas a troca de nome e o fluxo de conversação editável (seção 13). Decisões do responsável em 08/12/2026 na seção 14.

Data: 08/12/2026. Base: `main` em `f58b943` + migração `0017_barber_manager`.

---

## 1. O que já existe no repositório

| Área | Estado atual | Aproveitamento |
| --- | --- | --- |
| Multiempresa e RLS | `organizations`, vínculos, `can_use_tool()`, contexto `fn.tenant_id` por transação, auditoria | Integral. Toda tabela nova segue o mesmo padrão |
| Perfis | `super_admin`, `suporte`, `cliente_admin`, `cliente_usuario` | Proprietário = `cliente_admin`. Faltam **recepcionista** e **barbeiro** |
| Agenda (`0005`, `0007`) | Profissionais, serviços (duração e preço), produtos simples, expediente semanal, agendamentos e bloqueios com **restrição de exclusão GiST** (sem sobreposição), idempotência por `request_id`, preço copiado no agendamento, métricas básicas | Base do motor. Evolui para vários serviços por atendimento, reservas temporárias, folgas e feriados |
| Configuração de conversa | `agenda_conversation` (saudação, confirmação, FAQ, antecedência, horizonte) | As regras de prazo continuam; os textos passam para o fluxo (`tool_flows`) |
| WhatsApp | Serviço `whatsapp/` (Evolution), webhook assinado, chaves `wp_`, etiquetas, PDF, opt-out, limites de envio | Canal do bot. A camada de provedor já isola a Evolution |
| Bot com IA (Equinos) | `cotacao/`: webhook → fila `inbound_events` → worker com OpenAI, estado em `bot_sessions`, modo humano | **Modelo de referência** para o worker do Barber Manager |
| Cobrança | Asaas (cliente, faturas, assinatura, checkout) | Base para sinal/pré-pagamento no futuro (fase 8) |
| Frontend | Portal em JS modular + esbuild. Cotação em React + Tailwind compilado pelo mesmo build | O Barber Manager segue o padrão da cotação (seção 2.2) |

A agenda é compartilhada com a ferramenta `clinica` (Estetica Paraiso). As mudanças do motor precisam manter a clínica funcionando (decisão D4).

## 2. Arquitetura proposta

### 2.1 Visão geral

```
WhatsApp ──► whatsapp/ (Evolution) ──webhook assinado──► API /barber/webhooks/whatsapp
                                                         │ grava evento (idempotente)
                                                         ▼
                                           futuranext.barber_inbound_events (fila)
                                                         │ FOR UPDATE SKIP LOCKED
                                                         ▼
                                           bot dentro da API (tarefa em segundo plano)
                                             ├─ lê o fluxo (tool_flows) e as regras
                                             ├─ IA (OpenAI via camada de provedor) com function calling
                                             ├─ ferramentas = funções do backend (motor de agenda, catálogo, CRM)
                                             └─ responde pela API /whatsapp (chave wp_)

Portal (Pages) ──Bearer──► API FastAPI ──► PostgreSQL (Supabase, RLS) ◄── worker (papel próprio, RLS)
```

- **Monólito modular:** um módulo `backend/app/modules/barber/` (rotas, motor de agenda, catálogo, CRM, financeiro, ferramentas da IA).
- **Bot em Python dentro da própria aplicação (D2/D8):** o consumidor da fila roda como tarefa assíncrona iniciada no `lifespan` da API FastAPI, ligada por `FN_BARBER_BOT_ENABLED`. Não há contêiner nem computador externo. A fila no PostgreSQL com `FOR UPDATE SKIP LOCKED` permite, se o volume crescer, separar o mesmo código num segundo processo sem mudar nada além da variável. Chamadas à IA usam `httpx` assíncrono com tempo limite, para não travar as requisições do portal.
- **Fila persistente no PostgreSQL**, como na cotação: sem Redis novo. Retentativas com `attempts` e `next_attempt_at`, deduplicação pelo id da mensagem do WhatsApp.
- **Tarefas agendadas** (lembretes, expiração de reservas, campanhas) na tabela `barber_jobs`, consumida pelo mesmo worker.
- **IA atrás de uma interface** (`LLMProvider`: `complete(messages, tools)`). Começa com OpenAI. A troca de provedor fica restrita à camada.
- **Fuso por empresa:** coluna `timezone` nas configurações. Hoje o código fixa `America/Sao_Paulo`.

### 2.2 Desvios do briefing (para aprovação)

| Briefing | Proposta | Motivo |
| --- | --- | --- |
| Next.js | React + TypeScript + Tailwind compilados pelo esbuild existente, em `frontend/apps/barber/`, servidos pelo Pages em `/portal/barber` | O Pages hospeda arquivos estáticos. Next.js com servidor exigiria outro runtime. A cotação já usa esse padrão |
| Ambientes dev/hml/prod | Dev local (Supabase CLI) e produção já existem. Homologação: projeto Supabase separado + branch `hml` no Pages + Compose com outra porta no Droplet | Baixo custo. Confirmar se cabe na RAM (seção 8) |
| Fila dedicada | Fila em PostgreSQL | Mesmo padrão da cotação, sem componente novo |
| API oficial da Meta | Camada de canal já isola a Evolution. Adaptador Meta Cloud API na fase 8 | O número atual roda na Evolution |

## 3. Modelagem de dados

Todas as tabelas: `tenant_id` + RLS por `can_use_tool(tenant_id, 'barbearia', write)` ou pela permissão granular (seção 4), FKs compostas `(tenant_id, id)` para impedir referências cruzadas entre empresas, gatilho de auditoria e `created_at`/`updated_at`. Dinheiro em `integer` (centavos), duração em `integer` (minutos), instantes em `timestamptz`, horas civis em `time`, datas em `date`. Exclusão lógica por `active` + `archived_at` quando houver histórico.

| Entidade do briefing | Tabela proposta | Origem |
| --- | --- | --- |
| tenants | `organizations` | existe |
| units | `barber_units` | nova |
| users, user_roles | `profiles`, `organization_memberships` + papéis `recepcionista`, `barbeiro` | existe + novos papéis |
| barbers | `agenda_professionals` + colunas (nome de exibição, foto, contato, unidade, comissão, cor, `user_id` opcional, aceita novos) | evolui |
| barber_working_hours | `agenda_hours` + `unit_id`; intervalos em `barber_breaks` | evolui |
| barber_time_off | `barber_time_off` (folga, férias, ausência, `tstzrange`) | nova |
| barber_services | `barber_services` (habilitação, preço e duração próprios) | nova |
| services, service_categories | `agenda_services` + categoria, descrição, foto, promoção, preparo, ordem, WhatsApp, IA; `barber_service_categories` | evolui |
| service_combinations | `barber_combos` + `barber_combo_items` | nova |
| service_recommendations | `barber_recommendation_rules` (serviço→serviço/produto, prioridade) | nova |
| products, product_categories | `agenda_offerings` + SKU, código de barras, custo, estoque, mínimo, marca, fornecedor; `barber_product_categories`, `barber_suppliers` | evolui |
| inventory_movements | `barber_inventory_movements` (entrada, saída, ajuste, venda) | nova |
| customers, preferences, consents | `barber_customers` (telefone em E.164 + hash para busca), `barber_customer_preferences`, `barber_customer_consents` | nova |
| appointments, appointment_services | `agenda_slots` vira cabeçalho do atendimento; `barber_appointment_items` guarda serviço, barbeiro, preço e duração **contratados** | evolui |
| appointment_status_history | `barber_appointment_events` | nova |
| appointment_holds | status `hold` em `agenda_slots` com `expires_at` (a mesma restrição de exclusão protege reservas temporárias) | evolui |
| calendar_blocks | `agenda_slots` com `kind = 'block'` | existe |
| holidays | `barber_holidays` (por empresa/unidade) | nova |
| waiting_list | `barber_waiting_list` | nova |
| sales, sale_items, payments | `barber_sales`, `barber_sale_items`, `barber_payments` (Pix, dinheiro, cartão; `provider_ref` para Asaas) | nova |
| commissions, expenses | `barber_commissions` (calculada no fechamento), `barber_expenses` | nova |
| conversations, messages | `barber_conversations` (modo IA/humano, classificação), `barber_messages` (texto, papel, tokens) | nova (padrão da cotação) |
| ai_recommendations, ai_usage | `barber_offers` (oferta, motivo, valor, aceita/recusada/realizada), `barber_ai_usage` | nova |
| whatsapp_connections | `whatsapp.instances` (serviço existente) | existe |
| notification_jobs | `barber_jobs` | nova |
| audit_logs | `audit_logs` | existe |
| subscriptions | `tenant_products`, assinaturas Asaas (`0014`) | existe |
| tenant_settings | `agenda_conversation` (regras de agenda) + `tool_flows` (fluxo e IA) + `barber_settings` (fuso, intervalo de oferta, preparo, tolerância) | existe + nova |

**Evolução de `agenda_slots`:** hoje cada agendamento tem um serviço. A migração cria `barber_appointment_items`, copia o serviço atual de cada slot para um item e mantém `service_id`/`service_price_cents` legíveis até a clínica migrar. Os preços e durações dos agendamentos existentes ficam preservados.

## 4. Perfis e permissões

| Papel | Mapeamento | Permissões novas (exemplos) |
| --- | --- | --- |
| Super administrador | `super_admin` | Já administra empresas, planos e licenças; ganha painel de uso de IA e saúde do WhatsApp |
| Proprietário | `cliente_admin` | `barber.*` |
| Recepcionista | novo `recepcionista` | `barber.agenda.write`, `barber.customers.write`, `barber.conversations.handle`, `barber.sales.write` |
| Barbeiro | novo `barbeiro`, vinculado a um `agenda_professionals.user_id` | `barber.agenda.own`, `barber.blocks.own`, `barber.customers.read_limited`, `barber.commissions.own` |

`can_use_tool(..., write)` exige hoje `cliente_admin`. A proposta adiciona `futuranext.can_barber(org, permission)` e políticas RLS por permissão. Para o barbeiro, a política filtra pelo próprio `professional_id`.

## 5. Barbeiros, serviços e agendas

```
barber_units 1─N agenda_professionals (barbeiro) 1─N agenda_hours / barber_breaks / barber_time_off
agenda_professionals N─N agenda_services  via barber_services (habilitado, preço?, duração?)
barber_combos N─N agenda_services via barber_combo_items
agenda_slots (atendimento) 1─N barber_appointment_items ─► serviço + barbeiro + preço/duração contratados
```

- **Preço e duração efetivos** = `barber_services` do barbeiro, senão o padrão do serviço. Promoção vale se `now()` estiver no período.
- **Combo:** usa o preço do combo. A duração é a própria ou a soma dos itens. Um serviço que já está no combo não é cobrado de novo.
- Desativar serviço ou barbeiro impede novas reservas e ofertas. O histórico e os agendamentos futuros continuam, e os futuros entram num aviso no painel ("reagendar ou cancelar").

## 6. Cálculo e bloqueio de horários

**Duração total** = Σ duração efetiva dos itens (por barbeiro) + preparo de cada serviço + higienização configurada. Produtos não somam tempo, salvo atividade configurada.

**Geração de horários** (função pura no backend, também usada pelo portal):

1. Janela pedida ∩ [agora + antecedência mínima, agora + horizonte].
2. Para cada barbeiro ativo e habilitado em **todos** os serviços: expediente do dia da semana − intervalos − folgas/férias/ausências − feriados − bloqueios − atendimentos e reservas ativas.
3. Candidatos a cada `intervalo de oferta` (5/10/15 min), alinhados ao início do expediente. Aceito só se `[início, início + duração)` couber **inteiro** num trecho livre.
4. Ordena por preferência (barbeiro preferido, mais cedo, menos ociosidade) e devolve até N opções.

**Concorrência:** a restrição `EXCLUDE USING gist (tenant, slug, profissional, tstzrange)` em `agenda_slots` continua sendo a garantia final. Ela passa a valer para os status `hold`, `scheduled`, `confirmed`, `arrived` e `in_service`. Toda gravação: `SELECT … FOR NO KEY UPDATE` no barbeiro → expira reservas vencidas dele → revalida expediente/folga → `INSERT`. Duas tentativas simultâneas no mesmo horário: uma grava e a outra recebe 409 com novas opções.

**Reserva temporária:** linha `hold` com `expires_at = now() + N min` (N do fluxo). A confirmação transforma a `hold` em `scheduled` na mesma linha, depois de revalidar. O worker expira as reservas vencidas a cada minuto, e a gravação também expira as do barbeiro antes de inserir. Assim um horário nunca fica preso se o worker parar.

**Idempotência:** `request_id` = id da mensagem do WhatsApp + ação. Uma mensagem reprocessada devolve o mesmo resultado, nunca um segundo agendamento.

**Inclusão de adicional:** recalcula a duração. Se o novo fim ainda couber, estende a `hold` (UPDATE na mesma linha, protegido pela exclusão). Se não couber, oferece outros horários ou mantém o pedido original.

## 7. Fluxos da IA

O fluxo fica em `futuranext.tool_flows` (seção 13) e é editável no portal. A cada mensagem, o worker:

1. Carrega o fluxo, as regras e o estado da conversa (`barber_conversations`).
2. Monta o prompt de sistema com tom, personalidade, objetivo da etapa atual, regras de segurança **fixas no código** e a lista de ferramentas permitidas **na etapa**. Não entram preços, nomes nem horários.
3. A IA responde ou chama ferramentas. O backend valida argumentos (Pydantic), autorização e regras, executa e devolve o resultado.
4. Operações de agenda exigem uma confirmação registrada: o backend só executa `confirmar_agendamento`, `reagendar_atendimento` ou `cancelar_agendamento` se a última mensagem do cliente for classificada como "sim" para o resumo que ele recebeu (`pending_confirmation` no estado).
5. A mensagem de sucesso só é enviada depois do retorno do backend.
6. Modo humano pausa a IA. "Devolver à IA" reativa.
7. Se a IA falhar ou passar do tempo limite, o bot envia `mensagens.ia_indisponivel` e transfere a conversa.

**Proteção contra prompt injection:** a IA não tem SQL nem acesso a IDs de outra empresa. O tenant vem da instância do WhatsApp e nunca do texto. As ferramentas recebem nomes e datas, e o backend resolve os IDs no escopo da empresa. As saídas das ferramentas vão como dados (JSON). Textos do fluxo não substituem as regras fixas.

**Áudio:** transcrição (Whisper ou equivalente) antes da interpretação, com limite de duração e custo registrado em `barber_ai_usage`.

## 8. Telas

Aplicativo `/portal/barber` com menu lateral recolhível, tema claro/escuro e paleta preto/cinza/branco/dourado:

1. Dashboard
2. Agenda (dia/semana/mês, por barbeiro e consolidada, arrastar para remarcar, encaixe, lista de espera)
3. Atendimentos (central de conversas, assumir/devolver, notas, classificação)
4. Clientes (CRM, histórico, segmentos)
5. Cadastros: barbeiros, serviços, categorias, combos, produtos, categorias de produtos, fornecedores, unidades
6. Estoque
7. Financeiro (caixa, pagamentos, despesas, fechamentos)
8. Comissões
9. Campanhas
10. Inteligência artificial (**fluxo de conversação**, FAQ, base de conhecimento, uso e custo)
11. Relatórios (Excel/PDF)
12. Configurações (agenda, unidades, feriados, WhatsApp)

Todas as listas com busca, filtros, ordenação, paginação no servidor e estados de carregamento, vazio e erro.

## 9. Riscos técnicos

| Risco | Impacto | Mitigação |
| --- | --- | --- |
| **Opt-out "CANCELAR"** (resolvido em D5) | Cliente que digitava "cancelar" para desmarcar ficava bloqueado | CANCELAR saiu do opt-out (SAIR, PARAR e STOP continuam). O bot pergunta "Deseja cancelar o atendimento com o barbeiro X em DATA às HORA?" e só cancela depois do sim |
| Número compartilhado entre empresas | Dois bots no mesmo número | Descartado pelo responsável (D6): cada empresa terá o próprio número |
| Evolution (API não oficial) | Bloqueio do número pelo WhatsApp em volume alto | Limites de envio já existem; adaptador Meta Cloud API na fase 8 |
| RAM do Droplet (2 GB) | Homologação no mesmo host pode esgotar a memória | Bot dentro do processo da API (sem memória extra relevante); medir antes de criar homologação no mesmo host |
| Bot e portal no mesmo processo | Pico de mensagens deixa o portal lento | Concorrência limitada no consumidor, chamadas assíncronas com tempo limite; separar em processo próprio se necessário |
| Custo de IA por conversa longa | Margem do plano | Modelo pequeno por padrão, histórico resumido, limite de tokens por conversa, painel de custo |
| Alucinação de preço/horário | Promessa errada ao cliente | Preço/horário só aparecem a partir do resultado de ferramenta. Teste automatizado que compara a resposta com os cadastros |
| Migração da agenda compartilhada com a clínica | Regressão na Estetica Paraiso | Evolução compatível (colunas novas, `service_id` mantido) e testes das duas ferramentas |
| LGPD | Telefone e histórico são dados pessoais | Consentimentos, exportação/exclusão por cliente, retenção configurável, telefone com hash para busca |

## 10. Esforço estimado (1 desenvolvedor experiente + IA)

| Fase | Conteúdo | Estimativa |
| --- | --- | --- |
| 1 Fundação | Papéis novos, permissões granulares, módulo `barber`, app React, fuso por empresa | 5–7 dias |
| 2 Cadastros | Barbeiros, serviços, categorias, combos, produtos, fornecedores, clientes, unidades | 8–10 dias |
| 3 Motor de agenda | Itens por atendimento, duração por barbeiro, reservas, folgas, feriados, lista de espera, telas de agenda | 10–12 dias |
| 4 WhatsApp + IA | Webhook, fila, worker, ferramentas, estado, central de atendimento, áudio | 10–12 dias |
| 5 Inteligência comercial | Regras, ofertas, registro de conversão | 5–6 dias |
| 6 Gestão | Dashboard, financeiro, estoque, comissões, relatórios, assistente gerencial | 12–15 dias |
| 7 Fidelização | Lembretes, aniversário, inativos, campanhas, cupons, fidelidade | 6–8 dias |
| 8 SaaS | Planos/limites, sinal via Asaas, adaptador Meta | 6–8 dias |

Total aproximado: **62–78 dias úteis**. O MVP (seção 12) cobre cerca de 30–35 dias.

## 11. Custos operacionais (ordem de grandeza, confirmar as tabelas vigentes)

| Item | Estimativa | Observação |
| --- | --- | --- |
| Droplet | já pago (2 GB) | O worker cabe no plano atual |
| Supabase | plano atual | Dados de barbearia são pequenos (milhares de linhas/mês por cliente) |
| IA (texto) | ~10–30 mil tokens por agendamento completo | Com um modelo pequeno, fica em poucos centavos de real por agendamento; o painel mede o valor real |
| Áudio | por minuto transcrito | Opcional por empresa (`aceitar_audio`) |
| WhatsApp | Evolution sem custo por mensagem; Meta cobra por conversa | Relevante só se migrar para a API oficial |

## 12. Backlog e MVP

**MVP (proposto):** fases 1–4 enxutas, o suficiente para a Barbearia Stylus agendar pelo WhatsApp com segurança.

1. Papéis recepcionista e barbeiro.
2. Cadastros: barbeiros (expediente, intervalos, folgas, serviços habilitados, preço/duração próprios), serviços com categoria, combos, produtos com estoque simples, clientes.
3. Motor de agenda com vários serviços, reservas temporárias, feriados, concorrência e idempotência; agenda diária/semanal por barbeiro.
4. Bot no WhatsApp com o fluxo editável: agendar, informar valores, remarcar, cancelar, transferir; central de conversas com assumir/devolver.
5. Uma oferta adicional por atendimento, com registro de aceite.
6. Dashboard básico: agendamentos, ocupação, faturamento previsto/realizado, conversas e custo de IA.
7. Testes dos critérios de aceite 1–21, 23–25.

**Depois do MVP:** financeiro completo e comissões, relatórios Excel/PDF, assistente gerencial, campanhas/fidelidade, lista de espera automática, multiunidade completa, adaptador Meta e sinal via Asaas.

## 13. Já entregue: nome e fluxo de conversação editável

- **Nome:** o produto `barbearia` passa a se chamar **Barber Manager** (migração `0017_barber_manager`; o downgrade restaura o nome anterior). O slug continua `barbearia`, então licenças e rotas não mudam.
- **Fluxo no perfil do cliente:** tabela `futuranext.tool_flows` (uma linha por empresa e ferramenta, JSON validado, versão para evitar sobrescrita concorrente, auditoria).
  - O fluxo inicial (`backend/alembic/versions/0017_barber_manager.json`) foi gravado no perfil da **Barbearia Stylus** como **modelo** (`is_template`).
  - Empresa nova com licença do Barber Manager recebe uma **cópia** do modelo no primeiro acesso. Depois disso, cada empresa edita a própria cópia sem afetar o modelo nem as outras.
  - "Restaurar o fluxo modelo" troca a cópia da empresa pela versão atual do modelo.
  - Editar o fluxo da Stylus altera o modelo para as **próximas** empresas. As que já têm cópia não mudam.
- **Onde editar:**
  - **Administração → Empresas → (empresa) → Fluxo de conversação · Barber Manager** (administrador global; aparece quando a empresa tem licença ativa).
  - **Ferramentas → Barber Manager → Fluxo de conversação** (administrador do cliente edita; usuário comum só lê).
  - Há edição por campos (assistente, regras, etapas, intenções, mensagens, FAQ) e edição avançada em JSON para incluir ou remover etapas.
- **Garantias na validação (backend):** só aceita as 21 ferramentas do briefing e as variáveis listadas (`{{cliente.nome}}`, `{{atendimento.valor}}`…). Etapas que agendam, remarcam, cancelam ou colocam na lista de espera precisam exigir confirmação. `confirmacao_explicita` não pode ser desligada. A etapa `atendimento_humano` é obrigatória. Campos desconhecidos são recusados.
- **API:** `GET/PUT /api/v1/tenants/{id}/tools/barbearia/flow` e `POST …/flow/reset`; administração em `/api/v1/admin/clients/{id}/flows/barbearia`. O `PUT` recebe `{flow, version}` e devolve 409 se outra pessoa salvou antes.
- O bot ainda não lê o fluxo, porque o worker é da fase 4. Até lá, o fluxo é a especificação editável do atendimento.

### Estrutura do fluxo

| Bloco | Conteúdo |
| --- | --- |
| `assistente` | Nome, tom, personalidade, emojis, boas-vindas |
| `regras` | Reserva temporária, opções por resposta, limite e intervalo de ofertas, áudio, falhas antes de transferir, horário humano, política de cancelamento |
| `etapas` | `id`, título, objetivo (instrução à IA), mensagem modelo, ferramentas permitidas, próximas etapas, exige confirmação |
| `intencoes` | Exemplos de frases → etapa de destino |
| `transferencia_humana` | Motivos para transferir |
| `mensagens` | Transferência, fora do horário, sem horário, reserva expirada, recusa, não entendi, IA indisponível |
| `faq`, `base_conhecimento` | Respostas gerais do estabelecimento |

Etapas do modelo: saudação → entender o pedido → serviços → profissional → horário → reserva temporária → oferta adicional → confirmação → confirmado; além de valores, remarcar, cancelar, produtos, dúvidas, lista de espera e transferência.

## 13.1 WhatsApp incluso e exclusão de cadastros (0018)

- **Plano padrão com WhatsApp:** a licença do Barber Manager libera o WhatsApp no serviço (`whatsapp.tenant_licensed`). Não é preciso licenciar a ferramenta "Conexão WhatsApp".
- **Aba WhatsApp no Barber Manager:** aceite por e-mail, QR Code, situação e desconexão. Não há campos de webhook nem chaves de API.
- **Integração automática:** quando o número fica conectado e um administrador do cliente abre a aba, a API:
  1. cadastra o webhook do bot em `FN_PUBLIC_API_URL/api/v1/integrations/barber/whatsapp/{empresa}`;
  2. cria uma chave `wp_` ("Barber Manager (automática)");
  3. guarda os dois cifrados em `futuranext.bot_channels`, presos à empresa e ao campo.
  Os segredos nunca aparecem na tela nem na resposta da API. Se a criação for repetida, a chave anterior é revogada.
- **Recebimento:** o webhook confere a assinatura HMAC (janela de 5 minutos) e grava o evento cifrado em `futuranext.bot_inbound_events`, uma única vez por evento. O bot da fase 4 consome essa fila.
- **Modelo:** a cópia do fluxo da Stylus para outra empresa sai sem perguntas frequentes, base de conhecimento e observações, que são dados da Stylus. "Restaurar o fluxo modelo" também preserva esses três campos da empresa.
- **Exclusão:** serviços e produtos têm o botão **Excluir** em Cadastros. Um serviço que já aparece em agendamentos não pode ser excluído; o portal orienta a desativá-lo, para manter o histórico.
- **Pendência:** a chave `wp_` vale 365 dias. A renovação automática ainda não existe; reconectar o número pela aba WhatsApp gera uma nova.

## 13.2 Atendente de IA pelo WhatsApp (0019)

O bot roda **dentro da API** (decisões D2/D8), numa thread em segundo plano iniciada com a aplicação. Ele só liga com `FN_BOT_OPENAI_API_KEY` (a mesma chave OpenAI do bot da Equinos), `FN_FISCAL_MASTER_KEY` e `FN_WHATSAPP_SERVICE_URL`. Sem a chave, as mensagens continuam sendo guardadas e aparecem na tela Atendimentos, sem resposta automática.

**Caminho de uma mensagem**

1. O webhook grava o evento cifrado na fila com um identificador do cliente (HMAC do telefone, coluna `contact`).
2. A cada 2 s o worker pede `futuranext.bot_pending_work()` e processa até 4 clientes em paralelo. Um mesmo cliente nunca é processado por duas threads (lease de 5 min no banco), então as mensagens dele são respondidas em ordem; mensagens seguidas viram um único turno.
3. O motor (`backend/app/modules/barber_bot/engine.py`) grava a mensagem em `bot_messages` e confere se deve responder: conversa com a equipe, assistente pausado, SAIR/PARAR/STOP, mensagem com mais de 2 h, mais de 15 mensagens em 10 min ou limite diário (`FN_BOT_DAILY_LIMIT`).
4. Monta as instruções a partir do **fluxo da empresa** (assistente, regras, etapas e modelos de mensagem, intenções, gatilhos de transferência, mensagens padrão, FAQ e base de conhecimento), dos cadastros (serviços com preço e duração, barbeiros e expediente, produtos) e do calendário dos próximos dias. Usa as últimas 20 mensagens.
5. Conversa com a IA (OpenAI, `FN_BOT_OPENAI_MODEL`, padrão `gpt-4o-mini`) com até 6 rodadas de ferramentas e responde pelo WhatsApp da empresa com a chave `wp_` automática. O envio é idempotente por evento.

**Ferramentas da IA** (`tools.py`). A IA nunca escreve no banco direto:

| Ferramenta | O que faz |
| --- | --- |
| `consultar_servicos`, `consultar_barbeiros`, `consultar_produtos` | Cadastros ativos, com códigos curtos (S1, B1, P1) |
| `consultar_disponibilidade` | Horários livres de 15 em 15 min para um ou mais serviços em sequência, respeitando expediente, horários ocupados e bloqueios, antecedência mínima e horizonte. Sem vaga na data, devolve as próximas datas com vaga |
| `salvar_nome_cliente` | Nome usado no agendamento ("Nome · WhatsApp" na agenda) |
| `preparar_agendamento` / `preparar_remarcacao` / `preparar_cancelamento` | Validam e guardam a ação **pendente** no contato. O cancelamento devolve a pergunta da etapa `cancelar` do fluxo (D5) |
| `confirmar_acao` | Executa a ação pendente **somente numa mensagem posterior do cliente** e dentro do tempo de reserva. Erros de conflito (horário ocupado) voltam como orientação para consultar de novo |
| `descartar_acao` | Desiste da ação pendente |
| `consultar_agendamentos` | Agendamentos futuros feitos por aquele WhatsApp (`bot_bookings`) |
| `transferir_atendimento_humano` | Passa a conversa para a equipe; o bot para de responder aquele cliente |

As capacidades seguem o fluxo: sem `confirmar_agendamento` em nenhuma etapa, o bot não agenda; sem `cancelar_agendamento`, não cancela; sem `reagendar_atendimento`, não remarca; sem `consultar_produtos_ativos`/`recomendar_produtos`, não fala de produtos.

**Falhas:** IA indisponível → até 3 tentativas com espera; depois envia `mensagens.ia_indisponivel` e passa a conversa para a equipe. WhatsApp desconectado ou fora do ar → nova tentativa (até 5). Opt-out → não envia.

**Segurança no banco (`0019`).** O worker abre transações com `fn.tenant_id` da empresa e `fn.bot = 'barbearia'`, sem usuário. `futuranext.bot_scope()` só aceita esse contexto para empresa ativa, licenciada e com canal do bot. As políticas `bot_*` deixam o bot ler cadastros e agenda, criar atendimentos e cancelá-los/remarcá-los; ele não altera serviços, barbeiros ou expedientes (`WITH CHECK (false)`), e não enxerga outras empresas.

**Tela Atendimentos** (aba do Barber Manager): situação do assistente, botão **Pausar/Ativar** (administrador), lista de conversas (primeiro as que estão com a equipe), histórico, próximos agendamentos do cliente, **Assumir conversa**, **Devolver ao assistente** e resposta pelo WhatsApp. Responder pela tela assume a conversa. Atualiza sozinha a cada 15 s.

**Fora deste MVP:** lista de espera, lembretes antes do horário, transcrição de áudio, ofertas com estoque, renovação automática da chave `wp_` e o painel React (D1).

## 13.3 Lembrete, resgate e quadro da agenda (0020)

- **Lembrete:** `lembrete_minutos_antes` (padrão 60) antes do horário, o atendente envia `mensagens.lembrete` ao cliente. Vale para agendamentos feitos pelo WhatsApp (só eles têm telefone). Não lembra quem marcou já dentro da janela nem horários a menos de 10 minutos.
- **Resgate:** quem recebeu o resumo de um agendamento e ficou `resgate_apos_minutos` (padrão 30) sem responder recebe **uma única** mensagem `mensagens.resgate` com o horário escolhido. A ação fica pendente por mais 1 hora: um "sim" confirma direto (revalidando o horário). Sem resgate se a conversa está com a equipe, se a última mensagem do cliente tem mais de 20 h ou se o horário escolhido está a menos de 30 minutos (nesse caso o pedido é descartado).
- **Uma vez só:** cada envio é registrado em `futuranext.bot_notifications` antes de sair (tipo + agendamento ou tentativa). A rotina roda a cada minuto no worker. "Pausar assistente" também pausa lembretes e resgates.
- **Configuração:** em **Fluxo de conversação → Regras** (ligar/desligar e minutos) e **Mensagens padrão** (textos com variáveis).
- **Texto simples:** as respostas saem sem asteriscos (a IA é instruída e o texto é limpo antes do envio). A IA prepara o resumo assim que o cliente escolhe o horário, sem pedir confirmação duas vezes.
- **Agenda:** quadro do dia com uma coluna por barbeiro (ocupação do dia, cores por situação, fora do expediente hachurado, linha do horário atual), navegação por dia, filtro por barbeiro (vale também para a lista) e botão **Atualizar agenda**. A tela se atualiza sozinha a cada minuto quando nenhum formulário está aberto.

## 13.4 Configuração de conversa e WhatsApp incluso (09/12/2026)

- **Configuração de conversa vale para o atendente:** os textos dessa aba (saudação, confirmação, cancelamento, encaminhamento à equipe, perguntas frequentes) entram nas instruções da IA. Preenchido, cada texto vale no lugar do equivalente do Fluxo de conversação (saudação → `assistente.boas_vindas`, encaminhamento → `mensagens.transferencia`); a FAQ é somada à do fluxo. Vazio, vale o fluxo. Os números (antecedência, período máximo, antecedência de cancelamento) já eram usados.
- **Saudação em conversa nova:** desde 16/12/2026 o próprio sistema (não a IA) coloca a saudação no início da primeira resposta do primeiro contato e de quando o cliente volta depois de 1 hora sem mensagem enviada a ele (`bot_contacts.last_outbound_at`, que não muda quando a resposta é refeita). O cumprimento curto da IA no começo é retirado para não duplicar; o aviso de instabilidade vai sem saudação. Sem texto configurado: "Olá! Aqui é o atendimento da …".
- **WhatsApp incluso:** empresas com Barber Manager não veem a ferramenta WhatsApp avulsa (webhook e chaves de API) nem a oferta dela; o link `?ferramenta=whatsapp` leva à aba WhatsApp do Barber Manager, que mostra só a conexão pelo QR Code. A API da ferramenta avulsa continua existindo para quem a contrata sozinha.

## 13.5 Relatório de ocupação (09/12/2026)

- **Aba Ocupação** na agenda (Barber Manager e clínica): período pronto (semana, mês, mês passado, próximos/últimos 30 dias, últimos 90 dias) ou datas livres até 366 dias, filtro por barbeiro e agrupamento por dia, semana ou mês.
- **Indicadores:** ocupação (reservado ÷ disponível), atendimentos, concluídos, faltas, cancelados, faturado e previsto; tabelas por período, por barbeiro e por dia da semana, com barra de ocupação.
- **Cálculo:** disponível = expediente semanal cadastrado (o atual, sem histórico) menos bloqueios; reservado = agendamentos não cancelados, inclusive faltas, contados no dia em que começam.
- **Exportação:** planilha CSV (separador `;`, abre no Excel em português) com uma linha por dia e barbeiro, e impressão/PDF só do relatório.
- **Comparativo por mês:** gráfico de colunas por mês, com o total ou dividido por barbeiro ou por serviço, nas medidas atendimentos, faturamento previsto, faturado (concluídos) ou horas reservadas. Mostra até 6 grupos (os demais somam em "Outros"), com legenda, dica ao passar o mouse e a tabela com os números. Respeita o filtro de barbeiro. Períodos prontos "Últimos 6 meses" e "Este ano".
- **API:** `GET /api/v1/tenants/{id}/tools/{barbearia|clinica}/agenda/occupancy?from=AAAA-MM-DD&to=AAAA-MM-DD` (fim exclusivo; padrão é o mês atual), mesma permissão de leitura da agenda. Traz `rows` (dia × profissional) e `service_rows` (dia × profissional × serviço, agendamentos não cancelados), com `services` incluindo os inativos.

## 14. Decisões (08/12/2026)

| # | Pergunta | Decisão |
| --- | --- | --- |
| D1 | Frontend | **Aprovado:** React + TypeScript + Tailwind com esbuild, no mesmo esquema do portal de cotações da Equinos |
| D2 | Onde roda o bot | **Python dentro da própria aplicação** (tarefa assíncrona da API), fila no PostgreSQL |
| D3 | Papéis `recepcionista` e `barbeiro` no núcleo | Seguir a recomendação (criar no núcleo) — confirmar se houver objeção |
| D4 | Agenda compartilhada com a clínica | Seguir a recomendação (evoluir de forma compatível) — confirmar se houver objeção |
| D5 | Palavra CANCELAR | **Feito:** CANCELAR não bloqueia mais o contato (SAIR, PARAR e STOP continuam). O bot pergunta "Deseja cancelar o atendimento com o barbeiro {{atendimento.profissional}} em {{atendimento.data}} às {{atendimento.horario}}?" e só cancela após o sim. Vale para todas as empresas do WhatsApp FuturaNext |
| D6 | Número compartilhado | Não vai acontecer; cada empresa terá o próprio número |
| D7 | Escopo do MVP | Seguir a seção 12 — confirmar se houver ajuste |
| D8 | Bot no Droplet ou no cliente | Na própria aplicação (mesma decisão de D2) |

## 15. Novas regras pedidas em 10/12/2026 (proposta e decisões)

Cinco pedidos do usuário, agrupados em três fases. Cada fase é publicada separadamente.

| # | Pedido | Decisão (10/12/2026) |
| --- | --- | --- |
| R1 | Forma de pagamento por agendamento, com reflexo na comissão; mudar situação e pagamento clicando no horário da agenda; agenda maior na tela | Cada barbeiro tem % de comissão. Cada forma de pagamento tem a taxa da maquininha. **A comissão é calculada sobre o valor já sem a taxa.** |
| R2 | Bloqueio de cliente que agenda e falta | **Manual + alerta:** o administrador bloqueia e desbloqueia; o sistema conta as faltas e destaca quem passou do limite configurado. Cliente bloqueado que pede horário pelo WhatsApp é **passado para a equipe** com mensagem configurável |
| R3 | Entender áudio dos clientes e responder sempre em texto | Transcrição (OpenAI) antes da IA; resposta só em texto |
| R4 | Plano mensal e anual da FuturaNext para a barbearia; adicional por profissional a partir do 3º mês | Mensal (ex.: R$ 59,90 com 1 profissional) e anual (ex.: R$ 600,00), valores configuráveis. Profissional extra: mensal (ex.: R$ 15,00) a partir do 3º mês; no anual, **valor anual próprio por profissional extra** (configurável), cobrado na renovação ou proporcional quando adicionado no meio do ano |
| R5 | Produtos na comanda do agendamento, com baixa do estoque e aviso do que comprar | Produto com saldo e estoque mínimo; item lançado na comanda debita o saldo; a aba de produtos destaca o que está abaixo do mínimo |

### Fases

1. **Comanda do atendimento (R1 + R5):** clicar no atendimento do quadro abre a comanda: situação, forma de pagamento, produtos consumidos, total e comissão. Taxas por forma de pagamento e % de comissão por barbeiro (serviço e produto) nos Cadastros. Saldo, mínimo e entrada de estoque nos produtos. Aba **Fechamento** com totais por forma de pagamento e por barbeiro. Quadro maior.
2. **Clientes (R2 + R3):** telefone opcional no agendamento manual (necessário para identificar o cliente), lista de clientes com faltas, bloqueio, regra no bot, transcrição de áudio.
3. **Cobrança (R4):** planos mensal/anual no Asaas (`cycle` MONTHLY/YEARLY) com adicional por profissional e carência de 2 meses.

### Regras da comanda (fase 1)

- Formas de pagamento fixas: dinheiro, Pix, débito e crédito. A taxa de cada uma é configurada pelo administrador (padrão 0%).
- Ao registrar o pagamento, o atendimento passa a **Concluído** (se já começou) e a comanda guarda a forma, a taxa e os percentuais de comissão daquele momento. Mudar a taxa ou o % depois não altera o histórico.
- Comissão do serviço = (preço do serviço − taxa) × % do barbeiro. Comissão de produtos = (valor dos produtos − taxa) × % de produto do barbeiro (padrão 0%).
- Produtos podem ser lançados enquanto o atendimento não estiver cancelado ou como falta. O lançamento debita o saldo na mesma transação; sem saldo suficiente, o lançamento é recusado. Remover o item devolve o saldo. Produto pode ser marcado como "sem controle de estoque".
- **Quem faz o quê:** qualquer usuário da empresa com acesso à ferramenta (o barbeiro) muda a situação, registra o pagamento e lança produtos. Cadastros, taxas, comissões, estoque, remarcação e bloqueio de horário continuam só com o administrador. O banco garante isso (gatilho na tabela de agendamentos).

### Fase 1 publicada (11/12/2026, migração `0022_barber_comanda`, API `futuranext-api:bb2cb2e`, backup antes da migração em `/opt/futuranext/deploy-bb2cb2e.vSnUig/pre-deploy.dump`)

- **Agenda:** quadro maior (linhas de 2 rem, colunas de 13 rem, página usa a largura da tela). Clicar no atendimento abre a **Comanda** abaixo do quadro; a lista também tem "Abrir comanda".
- **Comanda:** confirmar, concluir sem pagamento, registrar falta, cancelar; lançar e remover produtos; registrar, alterar ou desfazer a forma de pagamento; totais com taxa e comissão.
- **API (todas sob `/api/v1/tenants/{id}/tools/{barbearia|clinica}/agenda`):** `PUT /appointments/{id}/payment`, `DELETE /appointments/{id}/payment`, `POST /appointments/{id}/items` (com `request_id`), `DELETE /appointments/{id}/items/{item}`, `PUT /payment-fees`, `POST /offerings/{id}/stock`, `GET /closing?from&to` (fim exclusivo, padrão hoje; só administrador). `PATCH /appointments/{id}` com `status` passou a valer para o usuário comum; com `starts_at` continua só do administrador.
- **Cadastros:** comissão de serviços e de produtos no profissional; saldo inicial, estoque mínimo, controle de estoque e entrada/ajuste no produto; taxas das formas de pagamento. Produtos já existentes ficam **sem controle de estoque** até o administrador ligar e informar o saldo. Produtos com saldo menor ou igual ao mínimo aparecem em "Produtos para comprar" e no nome da aba ("Cadastros · N para comprar").
- **Fechamento** (aba só do administrador): recebido, taxas, líquido e comissões; tabela por forma de pagamento, comissão por barbeiro, pendências (atendimentos que já começaram sem forma de pagamento); planilha CSV e impressão.
- **Testes:** `backend/tests/test_barber_comanda_postgres.py` (regra da comissão, baixa e devolução de estoque, idempotência, permissões do barbeiro, gatilho no banco, fechamento e pendências).

### Ajuste de 11/12/2026: comanda em janela e correção da situação (publicado em 11/12/2026, API `futuranext-api:11c7114`, sem migração; backup em `/opt/futuranext/deploy-11c7114.MFYX1h`)

- A pedido do usuário, a comanda abre numa **janela própria do atendimento** (sobre a agenda), ao clicar no atendimento no quadro ou em "Abrir comanda" na lista; fecha com o botão Fechar ou Esc.
- A situação pode ser corrigida em qualquer atendimento: concluído → falta ou cancelado; falta → concluído ou cancelado; cancelado → concluído ou falta (só depois do horário de início). Ao virar falta ou cancelado, o pagamento é desfeito e os produtos voltam ao estoque; a tela avisa antes de confirmar.

### Fase 2 publicada (11/12/2026, migração `0023_barber_clients`, commit d1c3ec8)

Publicada com as imagens `futuranext-api:d1c3ec8` e `futuranext-whatsapp:d1c3ec8` (antes `futuranext-whatsapp:04aa834`). Backup em `/opt/futuranext/deploy-d1c3ec8.zh5Ikw`. Falta confirmar o áudio com uma mensagem de voz real.

**Clientes e bloqueio (R2)**
- O cliente é reconhecido pelo **telefone** (`agenda_slots.client_phone`): o bot grava o número do WhatsApp em cada agendamento (a migração copia o telefone dos agendamentos antigos do bot); no agendamento manual o telefone é opcional, e o administrador pode informar ou corrigir o telefone na janela do atendimento. Formato: só dígitos com DDI (`(11) 98888-7777` → `5511988887777`).
- Aba **Clientes** (só administrador): por telefone, atendimentos, concluídos, faltas, cancelados, último horário e situação; alerta de quem chegou ao **limite de faltas** (padrão 3, configurável de 1 a 20); bloquear/desbloquear com motivo; bloquear um telefone avulso. O nome da aba mostra "Clientes · N com faltas".
- O bloqueio é **manual**. Cliente bloqueado que manda mensagem no WhatsApp recebe a mensagem de encaminhamento e a conversa vai para a equipe (modo humano, motivo "Cliente bloqueado"), sem chamar a IA. A agenda marca "Cliente bloqueado" no quadro e na janela do atendimento; o agendamento manual pede confirmação para telefone bloqueado.
- API: `GET /clients`, `PUT /clients/policy`, `PUT|DELETE /clients/{telefone}/block`, `PUT /appointments/{id}/client`; o retrato da agenda traz `blocked_phones` e `client_alerts`.

**Áudio (R3)**
- O serviço WhatsApp guarda (cifrada, 30 dias) a referência de download do áudio recebido e avisa o bot com `media: {type: audio, seconds}`. O bot baixa o áudio por `GET /api/v1/inbound-media` (chave `wp_` do canal, escopo `messages:read`), transcreve na OpenAI (`FN_BOT_TRANSCRIPTION_MODEL`, padrão `gpt-4o-mini-transcribe`, mesma chave do atendente) e trata o texto como mensagem do cliente (`[Áudio] ...`). A resposta é sempre texto.
- Falha temporária: tenta de novo (até 3 vezes); depois, ou com áudio acima de 5 minutos, o atendente pede para o cliente escrever. Imagens e arquivos continuam sem leitura.
- Publicação exige também a nova imagem do serviço WhatsApp. O download usa a referência da mensagem (`getBase64FromMediaMessage`); se a Evolution recusar, procura a mensagem guardada pelo id.

### Retomada do atendimento parado (11/12/2026, commit 4cd583c, publicada)

Se a última mensagem do assistente foi uma pergunta e o cliente não responde em `regras.retomada_apos_minutos` (padrão 10), o assistente manda uma vez `mensagens.retomada`. Vale uma chamada por pausa; fica de fora conversa com a equipe, agendamento já preparado (usa o resgate, agora com padrão de 10 minutos), cliente que acabou de agendar e conversa sem mensagem do cliente há mais de 20 h. O envio fica em `bot_notifications` com `kind = 'resgate'` e `ref = 'conversa:<id da mensagem>'`. Antes disso, em 4505294, os avisos automáticos de falha da IA saíram do histórico enviado à IA, que passava a repeti-los.

## 16. Painel do dia e fila de espera (15/12/2026, migração `0034_barber_queue`)

Pedido de um cliente com 8 barbeiros e muito movimento: totem/TV com as agendas de todos e fila de espera.

- **Aba Painel** (todos os usuários): um cartão por barbeiro ativo com a situação agora (atendendo até HH:MM, livre, pausa, fora do expediente, não trabalha hoje), o expediente de hoje, os próximos 5 horários (só o primeiro nome do cliente) e quantos da fila estão previstos para ele; abaixo, a fila da loja com a previsão. Atualiza a cada 30 s, botão "Tela cheia" (Fullscreen API), Wake Lock para manter a tela ligada e `#painel` no endereço para abrir direto (TV/totem/tablet em modo quiosque). Sem estilo inline (CSP).
- **Fila na loja** (aba Fila de espera, qualquer usuário da ferramenta): `POST .../agenda/queue` (`channel = presencial`, um serviço, sempre hoje, `request_id` idempotente), `GET .../agenda/queue` (fila em ordem de chegada com `estimated_professional_id`/`estimated_start`: cada cliente fica com o barbeiro escolhido ou com o que libera primeiro, considerando a agenda e o expediente de hoje), `POST .../queue/{id}/call` (registra o atendimento **confirmado começando agora**; 409 se o barbeiro estiver ocupado ou se passar do expediente) e `DELETE .../queue/{id}` (desistiu). No banco, a política `agenda_walk_in` libera para o usuário comum só a inserção de atendimento confirmado que começa agora (±5 min); agendar para outro horário continua só com o administrador.
- **Lista de espera pelo WhatsApp**: o cliente entra pela recepção (mesma API, `channel = whatsapp`, telefone obrigatório, data, até 5 serviços, barbeiro e faixa opcionais; até 3 datas por telefone) ou pelo atendente (ferramentas `entrar_lista_espera` e `sair_lista_espera`, com a capacidade "agendar"). A rotina do worker (`Engine.routine` → `Engine.waitlist`, a cada minuto) procura, por ordem de inscrição, um horário livre que sirva (expediente, ocupação, antecedência mínima de pelo menos 15 min, horizonte) e manda a oferta (`bot_notifications.kind = 'lista_espera'`, texto `mensagens.lista_espera` do fluxo ou o padrão), deixando a ação "agendar" pendente no contato. Enquanto a oferta vale (15 min), o horário não vai para outro. "Sim" → `confirmar_acao` agenda (revalida o horário) e a inscrição vira `agendado`; "não" → `descartar_acao` devolve para `aguardando` sem repetir aquele horário (`declined`); sem resposta → `sem_resposta`. Data passada ou faixa encerrada → `expirado`. O resgate e a retomada ignoram a oferta. Quem agenda direto sai da lista daquele dia.
- Testes: `backend/tests/test_barber_queue_postgres.py` (previsão, fila pela API com permissões e RLS, oferta, sim, não, prazo e saída da lista).

## 17. Painel gerenciável e serviços extras (16/12/2026, migração `0035_barber_attendance`)

Pedido do usuário: no painel em tela cheia, navegar para outros dias; no horário do cliente, "Iniciar atendimento" ou "Aguardar mais 10 minutos"; abrir a comanda pelo painel para dar baixa e lançar produto ou serviço. Decisões: situação "em atendimento" pelo início real (sem mexer na agenda); serviço extra soma no valor e na comissão; qualquer usuário da ferramenta opera pelo painel (como a comanda).

- **Banco**: `agenda_slots.started_at` (início real) e `wait_until` (espera pelo atrasado), atualizáveis pelo usuário comum pela política `agenda_operate`; tabela `agenda_slot_services` (só `barbearia`, RLS de leitura/inserção/exclusão para quem usa a ferramenta, auditoria) e o gatilho `agenda_extra_service_price`, que soma/desconta o preço gravado em `agenda_slots.service_price_cents`. Assim total, comissão de serviço, Fechamento, Ocupação e o valor informado pelo atendente do WhatsApp já incluem os extras (no relatório "por serviço", o extra conta no serviço agendado).
- **API** (`barber_attendance.py`, 404 fora do Barber Manager): `POST .../appointments/{id}/start` (só no dia, a partir de 1 h antes; confirma e grava o início; idempotente), `POST .../wait` (+10 min, até 1 h depois do horário; 409 depois disso), `POST .../services` (`service_id`, `request_id` idempotente; serviço ativo; até 10 extras; recusado em falta/cancelado) e `DELETE .../services/{extra}`. Falta ou cancelamento apagam os extras junto com os produtos (`clear_items`). "Chamar agora" da fila já grava o início.
- **Painel**: hoje, cada cartão mostra "Atendendo X desde… até…" com "Comanda / finalizar", ou "X chegou?" com "Iniciar atendimento" e "Aguardar mais 10 minutos" e, depois da espera, "Registrar falta" (duas etapas, sem `confirm()` para não sair da tela cheia); tocar num horário abre a comanda numa janela sobre o painel. "◀ Dia anterior / Hoje / Próximo dia ▶" mostram a agenda inteira do dia escolhido; sem toque por 3 min o painel volta para hoje. A comanda é a mesma da aba Agenda (`comandaPanel`, exportada), com o botão "Iniciar atendimento" e a seção "Serviços".
- Testes: `backend/tests/test_barber_attendance_postgres.py`.

### Tela cheia no celular (16/12/2026)

O iPhone não oferece a Fullscreen API para páginas. Sem a API, ou se o navegador recusar o pedido, "Tela cheia" aplica a classe `barber-kiosk` ao `.barber-panel` (fixo sobre a janela inteira, com áreas seguras do aparelho); "Sair da tela cheia" remove a classe. Com a API (computador, TV, Android), segue como antes.

### Comanda em colunas (16/12/2026)

A janela da comanda (agenda e painel) ficou mais larga e dividida em três colunas (dados e situação · serviços e produtos · pagamento), que viram uma só no celular. O título e o botão "Fechar" ficam presos no topo da janela, sempre visíveis, mesmo quando é preciso rolar.

### Saudação também no "Oi" (16/12/2026)

Mensagem que é só um cumprimento ("Oi", "Olá", "Bom dia", "Oi, tudo bem?") também conta como conversa nova (`only_salutation`), mesmo menos de 1 h depois da última resposta: a saudação abre a resposta. Caso: "Oi" 1h25 depois da última resposta recebeu só "Olá! Como posso te ajudar hoje?". O intervalo que abre conversa nova passou de 6 h para 1 h (pedido de 16/12/2026).
