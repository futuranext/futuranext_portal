# Assistente de cadastros do chat de ajuda

Para administradores (`cliente_admin`) do Barber Manager e do Clinic Manager. Dentro da ferramenta, o chat de ajuda
mostra "Tirar dúvida" e "Cadastrar ou agendar". No segundo modo o pedido vai por texto, áudio gravado no navegador
(ou arquivo MP3/M4A/OGG/WAV, até 8 MB) ou imagem (JPG/PNG/WEBP, reduzida no navegador, até 5 MB).

## Fluxo
1. `POST /api/v1/tenants/{tenant}/assistant/{barbearia|clinica}/interpret`: transcreve o áudio (`gpt-4o-mini-transcribe`),
   envia texto e imagem ao modelo de chat com o catálogo da empresa (nomes e ids de profissionais e serviços) e
   ferramentas que só **propõem** (profissional, serviço/procedimento, produto, cliente da clínica, agendamento,
   cancelamento) ou **consultam** (próximos agendamentos de um cliente; clientes da clínica). Nada é gravado.
2. O chat mostra cada proposta como formulário editável.
3. `POST .../confirm`: grava chamando as mesmas funções das rotas das telas (`agenda.py` do Barber; rotas do Clinic
   Manager), com as mesmas validações, permissões e regras de agenda. O id da proposta é o `request_id` do
   agendamento: confirmar duas vezes não duplica. Erros de regra voltam como mensagem para o formulário.
4. `GET .../assistant/{tool}` diz ao chat se mostra o modo (administrador e IA configurada).

## Chaves, limites e privacidade
- Barber Manager: `FN_BOT_OPENAI_API_KEY` / `FN_BOT_OPENAI_MODEL`; consumo registrado no log (`barber_admin_assistant`).
- Clinic Manager: `FN_CLINIC_OPENAI_API_KEY` / `FN_CLINIC_OPENAI_MODEL`, `FN_CLINIC_PORTAL_AI_ENABLED`, limite
  `FN_CLINIC_PORTAL_AI_DAILY_LIMIT` e consumo em `clinic_manager.ai_usage` (assistente "portal", inclusive transcrição).
- Limites em memória: 60 pedidos por pessoa e 400 por empresa por dia.
- Áudio e imagem não são guardados no servidor nem no navegador. No Clinic Manager o prompt proíbe registrar dados de
  saúde e recusa imagens de anamnese, prontuário ou do corpo; o chat orienta a não enviar esse tipo de foto.
- Barber Manager: sem cadastro de cliente separado (o cliente nasce no agendamento); nenhuma regra, tabela ou tela do
  Barber Manager foi alterada — o assistente apenas chama as rotas existentes.

## Testes
`tests/test_admin_assistant_postgres.py`: só administradores, chave certa por ferramenta, áudio transcrito, imagem
enviada ao modelo, nada gravado antes de confirmar, confirmação idempotente, conflito e fora do expediente recusados,
cancelamento só de agendamento encontrado, cliente novo e existente na clínica, consumo da clínica registrado, formatos
e tamanhos recusados.
