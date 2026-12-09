# Cotação de Seguros (Equinos) dentro da FuturaNext

O portal de agentes e o bot de cotação da Equinos Seguros vieram de `C:\RPA\RPA_Cotacao_de_Seguro_V1.0` (repositório `joaobuso/Cotacao_de_Seguro`). Agora eles fazem parte da FuturaNext:

- **Acesso:** a ferramenta `cotacao-seguros` abre `/portal/cotacao-seguros`, só para usuários da empresa com a licença e o vínculo ativos, com a mesma conta e o MFA do portal. O login próprio e os agentes do `.env` deixam de existir.
- **Dados:** os dados que ficavam no MongoDB estão no PostgreSQL da FuturaNext, no schema privado `cotacao` (migração `0016_cotacao_seguros`), acessado pelo papel `cotacao_app`.
- **WhatsApp:** em vez de Z-API ou UltraMsg, o bot usa o **WhatsApp FuturaNext** da própria Equinos, pela chave `wp_...` e pelo webhook assinado. As **etiquetas do WhatsApp Business** do número aparecem na lista e no detalhe das conversas, com filtro por etiqueta.

## Onde o bot roda (desde 30/11/2026)

O **bot roda no computador da Equinos**, a partir de `C:\RPA\RPA_Cotacao_de_Seguro_V1.0` (`python main.py`), e não mais no Droplet. Ele usa o mesmo banco e o mesmo WhatsApp:

- lê a fila `cotacao.inbound_events`, alimentada pelo webhook `https://api.futuranext.com.br/cotacao/webhooks/whatsapp` (cotacao-api no Droplet). Não precisa de túnel nem porta aberta;
- grava em `cotacao.*` com o papel `cotacao_app` (TLS `verify-full`, certificado em `certs/supabase-ca.crt` do projeto RPA);
- responde pela API pública `https://api.futuranext.com.br/whatsapp` com a chave `wp_...` da Equinos.

O worker do Droplet fica **desligado** (perfil `worker` no `cotacao/compose.yaml`): só um consumidor pode ler a fila. Com o computador desligado, as mensagens esperam na fila e são respondidas quando o bot voltar. Para o bot voltar ao Droplet, pare o bot local e rode `docker compose --env-file .env -f compose.yaml --profile worker up -d --no-build --wait` em `/opt/futuranext/cotacao`.

A cotacao-api do Droplet continua precisando de `COTACAO_WHATSAPP_API_KEY` (mensagens enviadas pelos agentes e etiquetas) e de `COTACAO_WHATSAPP_WEBHOOK_SECRET` (assinatura do webhook).

## Como funciona

```
Agente (navegador) ── /portal/cotacao-seguros (Pages) ── token + MFA ──► API do portal
API do portal ── licença, perfil e token de serviço ──► cotacao-api:8000 (rede futuranext_default)
Cliente final ── WhatsApp ──► Evolution ──► serviço WhatsApp ── webhook HMAC ──►
      api.futuranext.com.br/cotacao/webhooks/whatsapp (Caddy) ──► cotacao-api ──► cotacao.inbound_events
bot (computador da Equinos) ── lê cotacao.inbound_events ── OpenAI, SwissRe ──► resposta e PDF ──►
      api.futuranext.com.br/whatsapp (chave wp_) ──► cliente final
cotacao-api e bot ── papel cotacao_app ──► Supabase (schema privado cotacao)
```

| Parte | Onde fica |
| --- | --- |
| Telas React (Dashboard, Conversas, Cotações, Regras SwissRe, Envio da cotação, FAQ, Horário do bot) | `frontend/apps/cotacao/`, compiladas por `npm run build` em `dist/portal/cotacao-seguros.html` e `dist/platform/cotacao.{js,css}` |
| API do portal (licença, MFA, perfil) | `backend/app/modules/cotacao.py`, rotas `/api/v1/tenants/{id}/tools/cotacao-seguros/...` |
| Serviço interno e webhook | `cotacao/backend/app/service.py` |
| Bot (fluxo, OpenAI, SwissRe) | Em uso: `C:\RPA\RPA_Cotacao_de_Seguro_V1.0` (`main.py`, `app/futuranext/`, `app/bot/`). Reserva no Droplet: `cotacao/backend/app/worker.py` (desligado) |
| Dados | `cotacao/backend/app/store.py`, migração `backend/alembic/versions/0016_cotacao_seguros.sql` |
| Importação do MongoDB | `cotacao/scripts/import_mongo.py` |

### Perfis

| FuturaNext | Equivale a | Pode |
| --- | --- | --- |
| `cliente_usuario` com a ferramenta | Agente | Ver painel, conversas, cotações e PDFs. Assumir ou devolver o atendimento, responder e finalizar cotação |
| `cliente_admin` | Admin do portal Equinos | Tudo acima, mais editar FAQ, horário do bot e regras SwissRe |

### Mapa MongoDB → PostgreSQL

| MongoDB (`equinos_seguros`) | PostgreSQL (`cotacao`) | Observação |
| --- | --- | --- |
| `messages` | `messages` | Histórico do chat (cliente, bot e agente) |
| `conversations` | `handoff_events` | Eventos de transferência e atendimento humano. Os 9 documentos de cabeçalho antigos ficam de fora |
| `quotations` | `quotations` | |
| `pdfs` (base64) | `quotation_pdfs` (bytea) | Até 5 MB por PDF |
| `attendance_modes` | `attendance_modes` | Bot ou humano por telefone |
| `faq_topics` | `faq_topics` | |
| `bot_work_schedule`, `swissre_rules` | `settings` (`bot_schedule`, `swissre_rules`) | Documentos JSON |
| — (memória do processo) | `bot_sessions` | Estado da conversa do bot. Agora sobrevive a reinícios |
| — | `inbound_events` | Caixa de entrada do webhook, processada pelo worker |
| `agents` | não migrado | Os agentes passam a ser usuários da Equinos no portal |

A importação foi validada em banco local com os dados reais: 5.214 mensagens, 23 eventos, 75 cotações, 269 PDFs, 2 modos de atendimento, 20 temas de FAQ e 2 configurações. Ficaram de fora 5 mensagens com remetente ou telefone inválido e os 9 cabeçalhos antigos. A importação pode ser repetida sem duplicar.

## Antes de começar

1. O **WhatsApp FuturaNext** precisa estar publicado ([WHATSAPP_PUBLICACAO.md](WHATSAPP_PUBLICACAO.md)). Esta release também atualiza o serviço WhatsApp (etiquetas e envio de PDF).
2. Na **Administração › Licenças**, a Equinos Seguros precisa de **Cotação de Seguros** e de **Conexão WhatsApp** ativas.
3. Em **Administração › Usuários**, cadastre os agentes da Equinos (`cliente_usuario`) e quem administra (`cliente_admin`). As senhas MD5 da coleção `agents` não são aproveitadas.
4. Tenha à mão, do `.env` do projeto antigo, `OPENAI_API_KEY`, `CLIENT_ID`, `CLIENT_SECRET`, `CPF`, `SUCCPD`, `cod_plano_Simplificado`, `cod_plano_Padrao`, `valor_maximo_lazer` e `MONGO_URI`. Os IDs de cobertura (`id_*`, `valor_*`, `product_*`) não são mais usados: as regras vêm de `swissre_rules`.
5. **Volume de envios:** a Equinos chegou a 75 mensagens num dia (média de 23). O teto padrão do WhatsApp FuturaNext é 100 por empresa por dia e 1 a cada 5 segundos por número. Acima disso as mensagens esperam na fila. Em produção, `WA_DAILY_SEND_LIMIT=500` desde 30/11/2026.

## Publicação (console do Droplet)

Mesmas regras de [ATUALIZAR_API.md](ATUALIZAR_API.md): cole um bloco por vez e confira o ✅.

### C1. Passos 1, 2 e 3 do ATUALIZAR_API.md

Ao final você tem `$release`, `$short` e `$image`. Não faça o Passo 4 daquele guia.

### C2. Conferir a migração e fazer o backup

Use o bloco `migrate()` e o backup do **W2** de [WHATSAPP_PUBLICACAO.md](WHATSAPP_PUBLICACAO.md#w2-conferir-a-migração-e-fazer-o-backup-do-banco).

✅ `migrate current` mostra `0014_commercial` e `migrate heads` mostra `0016_cotacao_seguros (head)`. Backup `pre-deploy.dump` com tamanho maior que zero, copiado para fora do Droplet.

### C3. Pasta, Compose e `.env` da cotação (somente na primeira vez)

```bash
install -d -m 700 /opt/futuranext/cotacao
install -m 644 "$release/source/cotacao/compose.yaml" /opt/futuranext/cotacao/compose.yaml
ca=$(docker inspect futuranext-api-1 --format '{{range .Mounts}}{{if eq .Destination "/run/futuranext/supabase-ca.crt"}}{{.Source}}{{end}}{{end}}')
[ -z "$ca" ] && ca=$(grep '^SUPABASE_CA_FILE=' /opt/futuranext/whatsapp/.env | cut -d= -f2)
python3 - "$ca" <<'PY'
import os, secrets
from pathlib import Path
from sys import argv
from urllib.parse import unquote, urlencode, urlsplit, urlunsplit

target = Path("/opt/futuranext/cotacao/.env")
if target.exists():
    raise SystemExit("JA_EXISTE: mantendo os segredos atuais.")
runtime = Path("/opt/futuranext/futuranext_portal/.env.runtime").read_text().splitlines()
raw = next(line.split("=", 1)[1] for line in runtime if line.startswith("FN_DATABASE_URL="))
url = urlsplit(raw.strip().strip(chr(34)).strip(chr(39)).replace("postgresql+psycopg://", "postgresql://", 1))
user = unquote(url.username or "")
if not user.startswith("fn_app") or not url.hostname or not argv[1]:
    raise SystemExit("ERRO: FN_DATABASE_URL ou CA inesperadas. Envie a mensagem para análise.")
password = secrets.token_hex(24)
query = urlencode({"sslmode": "verify-full", "sslrootcert": "/run/futuranext/supabase-ca.crt"})
dsn = urlunsplit(("postgresql", f"cotacao_app{user[len('fn_app'):]}:{password}@{url.hostname}:{url.port or 5432}",
                  url.path, query, ""))
values = {
    "COTACAO_IMAGE": "futuranext-cotacao:pendente", "COTACAO_DATABASE_URL": f"'{dsn}'",
    "COTACAO_DB_PASSWORD": password, "SUPABASE_CA_FILE": argv[1], "COTACAO_TENANT_ID": "",
    "COTACAO_SERVICE_TOKEN": secrets.token_hex(32), "COTACAO_WHATSAPP_API_KEY": "",
    "COTACAO_WHATSAPP_WEBHOOK_SECRET": "", "OPENAI_API_KEY": "", "CLIENT_ID": "", "CLIENT_SECRET": "",
    "CPF": "", "SUCCPD": "", "cod_plano_Simplificado": "", "cod_plano_Padrao": "", "valor_maximo_lazer": "15000",
}
fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
with os.fdopen(fd, "w") as output:
    output.write("".join(f"{key}={value}\n" for key, value in values.items()))
print("SEGREDOS_CRIADOS")
PY
```

✅ `SEGREDOS_CRIADOS` (ou `JA_EXISTE`).

Preencha o UUID da Equinos e as credenciais da OpenAI e da SwissRe. O UUID sai do SQL Editor do Supabase com `SELECT id FROM futuranext.organizations WHERE slug = 'equinos-seguros';`.

```bash
nano /opt/futuranext/cotacao/.env   # COTACAO_TENANT_ID, OPENAI_API_KEY, CLIENT_ID, CLIENT_SECRET, CPF, SUCCPD, cod_plano_*
grep -cE '^(COTACAO_TENANT_ID|OPENAI_API_KEY|CLIENT_ID|CLIENT_SECRET|CPF)=.+' /opt/futuranext/cotacao/.env
```

✅ `5`. Use aspas simples em valores com `$`.

### C4. Imagens da cotação e do WhatsApp

```bash
cs_image="futuranext-cotacao:$short"
docker build --platform=linux/amd64 --tag "$cs_image" "$release/source/cotacao/backend"
sed -i "s|^COTACAO_IMAGE=.*|COTACAO_IMAGE=$cs_image|" /opt/futuranext/cotacao/.env
wa_image="futuranext-whatsapp:$short"
docker build --platform=linux/amd64 --tag "$wa_image" "$release/source/whatsapp/backend"
grep -h -E '^(COTACAO_IMAGE|WA_IMAGE)=' /opt/futuranext/cotacao/.env /opt/futuranext/whatsapp/.env
```

✅ Os dois builds sem `ERROR`. `COTACAO_IMAGE` já aponta para o commit novo. `WA_IMAGE` muda no C6.

---

> ⚠️ **Daqui em diante a produção é alterada.** Faça C5 a C9 em sequência.

### C5. Migrar o banco e ativar o papel `cotacao_app`

```bash
migrate upgrade head
migrate current
docker run --rm -e PGSSLMODE=require -e PGCONNECT_TIMEOUT=10 --env-file .env.migration \
  --env-file <(grep -E '^COTACAO_DB_PASSWORD=' /opt/futuranext/cotacao/.env) \
  "$image" python -m app.db_admin setup-cotacao-role && echo "PAPEL_OK"
```

✅ `0016_cotacao_seguros (head)` e `PAPEL_OK`. A `0015` cria as tabelas de etiquetas e de PDFs do WhatsApp e a coluna `kind` em `whatsapp.messages`. A `0016` cria o schema `cotacao`. Nenhum dado existente é alterado.

### C6. Atualizar o serviço WhatsApp (etiquetas e PDF)

```bash
install -m 644 "$release/source/whatsapp/compose.yaml" /opt/futuranext/whatsapp/compose.yaml
sed -i "s|^WA_IMAGE=.*|WA_IMAGE=$wa_image|" /opt/futuranext/whatsapp/.env
grep -q '^WA_DAILY_SEND_LIMIT=' /opt/futuranext/whatsapp/.env || echo 'WA_DAILY_SEND_LIMIT=300' >> /opt/futuranext/whatsapp/.env
cd /opt/futuranext/whatsapp
docker compose --env-file .env -f compose.yaml config --quiet && echo "CONFIG_OK"
docker compose --env-file .env -f compose.yaml up -d --no-build --wait --wait-timeout 300
docker compose --env-file .env -f compose.yaml ps --format '{{.Name}} {{.Status}}'
cd /opt/futuranext/futuranext_portal
```

✅ `CONFIG_OK` e os 6 containers `(healthy)`. A Evolution reinicia com `DATABASE_SAVE_DATA_LABELS=true`. Em até 30 segundos, o worker reaplica o webhook das instâncias existentes com os eventos `LABELS_EDIT` e `LABELS_ASSOCIATION`.

### C7. Subir a cotação

```bash
cd /opt/futuranext/cotacao
docker compose --env-file .env -f compose.yaml config --quiet && echo "CONFIG_OK"
docker compose --env-file .env -f compose.yaml up -d --no-build --wait --wait-timeout 180
docker compose --env-file .env -f compose.yaml ps --format '{{.Name}} {{.Status}}'
cd /opt/futuranext/futuranext_portal
docker run --rm --network futuranext_default curlimages/curl:8.11.1 -fsS http://cotacao-api:8000/health/ready; echo
```

✅ `futuranext-cotacao-api-1` e `futuranext-cotacao-worker-1` `(healthy)` e `{"status":"ok"}`. Sem a chave do WhatsApp, o bot ainda não responde. Ela entra no C10.

### C8. API do portal com as variáveis da cotação

1. Faça o **Passo 5** de [ATUALIZAR_API.md](ATUALIZAR_API.md).
2. Acrescente:

   ```bash
   sed -i '/^FN_COTACAO_/d' "$release/env.runtime.next"
   cs_token=$(grep '^COTACAO_SERVICE_TOKEN=' /opt/futuranext/cotacao/.env | cut -d= -f2)
   printf '%s\n' "FN_COTACAO_SERVICE_URL=http://cotacao-api:8000" "FN_COTACAO_SERVICE_TOKEN=$cs_token" >> "$release/env.runtime.next"
   unset cs_token
   grep -c '^FN_COTACAO_' "$release/env.runtime.next"
   ```

   ✅ `2`.

3. Faça os **Passos 6, 7 e 8** de [ATUALIZAR_API.md](ATUALIZAR_API.md).

### C9. Caddy

Repita o **W9** de [WHATSAPP_PUBLICACAO.md](WHATSAPP_PUBLICACAO.md#w9-atualizar-o-caddy) (validar, trocar e reiniciar). Depois:

```bash
curl -s -o /dev/null -w 'WEBHOOK %{http_code}\n' -X POST https://api.futuranext.com.br/cotacao/webhooks/whatsapp
curl -s -o /dev/null -w 'INTERNO %{http_code}\n' https://api.futuranext.com.br/cotacao/service/v1/tenants/x/cotacao/stats
curl -s -o /dev/null -w 'ETIQUETAS %{http_code}\n' https://api.futuranext.com.br/whatsapp/api/v1/labels
```

✅ `WEBHOOK 401` (pede assinatura), `INTERNO 404` (não é publicado) e `ETIQUETAS 401` (pede a chave).

O frontend sai pelo Pages com o push da `main`. Confira o deployment de produção.

### C10. Conectar o número da Equinos (virada)

O mesmo número não deve responder por dois bots. Faça na ordem:

1. **Desligue o bot antigo:** pare o serviço no Render, o `python main.py` local e o túnel `cloudflared`, e remova o webhook do painel da Z-API. Se o número ficar conectado à Z-API, o próprio WhatsApp continua funcionando, mas a Z-API não deve mais chamar o bot.
2. **Importe os dados** (C11) para a conversa continuar com o histórico.
3. **No portal, como `cliente_admin` da Equinos**, abra **Ferramentas › WhatsApp**:
   - envie e confirme o e-mail de aceite;
   - clique em **Conectar WhatsApp** e leia o QR Code com o **WhatsApp Business** do número da Equinos (Aparelhos conectados). Se o aparelho já tiver 4 conexões, remova a da Z-API;
   - **Webhook do bot:** `https://api.futuranext.com.br/cotacao/webhooks/whatsapp`, com **incluir telefone e texto da mensagem** ligado. Guarde o segredo `whsec_...`;
   - **Chave de API:** crie uma chave e guarde o `wp_...`.
4. **No Droplet**, grave os dois valores e recrie a cotação:

   ```bash
   cd /opt/futuranext/cotacao
   nano .env   # COTACAO_WHATSAPP_API_KEY=wp_...  e  COTACAO_WHATSAPP_WEBHOOK_SECRET=whsec_...
   docker compose --env-file .env -f compose.yaml up -d --no-build --wait --wait-timeout 180
   cd /opt/futuranext/futuranext_portal
   ```

5. **Teste:** de outro celular, mande "oi" para o número da Equinos. O menu chega e a conversa aparece em **Portal de cotações › Conversas**. Etiquete esse contato no WhatsApp Business do aparelho. Em até 30 segundos a etiqueta aparece na lista.

### C11. Importar os dados do MongoDB

O script só **lê** o MongoDB e pode ser repetido. Rode de novo logo antes da virada para trazer as últimas conversas. A senha do MongoDB é digitada e não fica salva.

```bash
cd /opt/futuranext/cotacao
read -rs -p 'MONGO_URI: ' MONGO_URI; echo
docker run --rm -i --network host -e MONGO_URI -e MONGO_PDF_COLLECTION=pdfs \
  -e COTACAO_TENANT_ID="$(grep '^COTACAO_TENANT_ID=' .env | cut -d= -f2)" \
  --env-file <(grep '^COTACAO_DATABASE_URL=' .env | sed "s/^COTACAO_DATABASE_URL='\(.*\)'$/COTACAO_DATABASE_URL=\1/") \
  -v "$(grep '^SUPABASE_CA_FILE=' .env | cut -d= -f2):/run/futuranext/supabase-ca.crt:ro" \
  -v "$release/source/cotacao/scripts:/scripts:ro" --entrypoint sh "$(grep '^COTACAO_IMAGE=' .env | cut -d= -f2)" \
  -c 'pip install --quiet --user pymongo==4.13.2 && python /scripts/import_mongo.py --dry-run && python /scripts/import_mongo.py'
unset MONGO_URI
cd /opt/futuranext/futuranext_portal
```

✅ Duas linhas `{"lidos": ...}` e uma `{"no_postgresql": ...}` com totais iguais ou maiores que os lidos. A leitura dos 269 PDFs do Atlas pode levar alguns minutos.

## Envio da cotação: PDF da SwissRe e modelo da corretora (09/12/2026)

Na tela **Envio da cotação** do portal (`#/delivery`), a corretora escolhe o que o cliente recebe pelo WhatsApp quando a cotação fica pronta:

- **PDF da SwissRe**: o documento oficial da seguradora, como antes;
- **Cotação no modelo da corretora**: o template Word da Equinos preenchido com os valores da SwissRe;
- os dois. Se o modelo não puder ser gerado (template ausente, PDF fora do padrão, Word indisponível ou PDF acima de 512 KB), o bot envia o PDF da SwissRe, para o cliente não ficar sem a cotação.

Regras de cálculo (corretora, 09/12/2026), com IOF e parcelas editáveis na mesma tela:

| Campo | Regra | Exemplo (cotação 026401135081) |
| --- | --- | --- |
| Opção 1 | Prêmio da cobertura Básica (vida) + IOF de 7,38% | 2.303,00 × 1,0738 = **2.472,96**, 6x 412,16 |
| Opção 2 | Prêmio total da cotação SwissRe (todas as coberturas) | **3.193,91**, 6x 532,32 |

- **Template:** um `.docx` por empresa em `cotacao.quotation_template` (até 10 MB; migração `0021_cotacao_template`). Quem administra baixa, edita no Word e envia a nova versão na mesma tela. Os marcadores são `{{NUMERO_COTACAO}}`, `{{NOME_ANIMAL}}`, `{{BASICA_LMI}}`, `{{BASICA_FRANQUIA}}`, `{{OPCAO1_TOTAL}}`, `{{OPCAO1_PARCELA}}`, `{{OPCAO2_TOTAL}}`, `{{OPCAO2_PARCELA}}`, `{{PARCELAS}}` e os demais listados na tela. Marcador desconhecido sai em branco e aparece como aviso.
- **Opções:** `cotacao.settings`, chave `quotation_delivery` (`send_swissre_pdf`, `send_template`, `iof_percent`, `installments`). Padrão: só o PDF da SwissRe.
- **Como o bot preenche:** `app/bot/quote_template.py` (mesmo arquivo no serviço e no bot local) lê o PDF da SwissRe com `pypdf` (número, datas, coberturas com limite, prêmio e franquia/POS, IOF e prêmio total), troca os marcadores no XML do Word (mesmo quando o Word divide o marcador em vários trechos) e converte em PDF com o **Microsoft Word** do computador do bot (`pywin32`, um documento por vez, cerca de 10 s). O PDF gerado fica em `cotacao.quotation_pdfs` como `<cotação>_modelo` e aparece na conversa ao lado do PDF da SwissRe.
- **Limites:** o WhatsApp FuturaNext aceita PDF de até 512 KB. O modelo atual gera cerca de 340 KB. Se a corretora trocar as imagens, use **Arquivo › Compactar imagens** no Word. O Caddy aceita até 11 MB só em `PUT .../cotacao-seguros/delivery/template`; o resto continua com 1 MB.
- **Bot no Droplet (reserva):** o contêiner Linux não tem Word. Com o bot lá, o modelo não é gerado e vai só o PDF da SwissRe.

## Operação

- **Logs:** o bot escreve no terminal do computador da Equinos; `docker logs --tail 80 futuranext-cotacao-api-1` mostra o portal e o webhook. Telefones e textos não vão para o log da API.
- **Mensagem sem resposta:** em `cotacao.inbound_events`, `status = 'failed'` mostra o `error_code`. Um processamento interrompido (reinício no meio de uma cotação) vira `WORKER_INTERRUPTED` e **não é repetido**, porque o bot pode já ter cotado na SwissRe. O agente assume pelo portal.
- **Atualizar só a cotação:** C1, C4 (só a cotação) e `docker compose --env-file .env -f compose.yaml up -d --no-build --wait` em `/opt/futuranext/cotacao`.
- **Etiquetas:** vêm do WhatsApp Business do número. A lista é sincronizada a cada 30 minutos e a cada conexão. As associações chegam por evento. Contatos etiquetados antes da conexão aparecem quando o WhatsApp envia a sincronização inicial ou quando a etiqueta é alterada.

## Voltar atrás

1. **Bot:** `cd /opt/futuranext/cotacao && docker compose --env-file .env -f compose.yaml down` e religue o bot antigo (Render/Z-API). O MongoDB não foi alterado.
2. **API do portal:** "Se precisar voltar à imagem anterior" de [ATUALIZAR_API.md](ATUALIZAR_API.md). A imagem anterior exige `0014_commercial`: rode `migrate downgrade 0014_commercial` (remove os schemas novos e **apaga os dados importados e das etiquetas**) e `ALTER ROLE cotacao_app NOLOGIN;`.
3. **WhatsApp:** volte `WA_IMAGE` para a imagem anterior e o `compose.yaml` salvo na release.

## Problemas comuns

| Sintoma | O que fazer |
| --- | --- |
| "O portal de cotações ainda está sendo configurado" | Faltam `FN_COTACAO_*` na API do portal (C8) |
| "não está liberado para o seu perfil" | Licença **Cotação de Seguros** ou vínculo do usuário com a Equinos |
| Bot não responde | `COTACAO_WHATSAPP_*` vazias (C10), webhook sem "incluir mensagem", modo humano ativo na conversa, ou fora do **Horário do bot** |
| "O WhatsApp da empresa está desconectado" | Reconecte em **Ferramentas › WhatsApp** |
| "Este cliente pediu para não receber mensagens" | O contato respondeu SAIR, PARAR ou STOP (opt-out do WhatsApp FuturaNext) |
| Etiquetas não aparecem | Número precisa ser WhatsApp **Business**. Confira o C6 (`DATABASE_SAVE_DATA_LABELS`) e `docker logs --tail 80 futuranext-whatsapp-worker-1` |
| Etiqueta aplicada antes de 30/11/2026 (18h) não aparece | Até o commit desta correção, a Evolution descartava os eventos de etiqueta quando chegavam junto com atualizações de status (`DATABASE_SAVE_MESSAGE_UPDATE` do `.env` da imagem). No celular, edite a etiqueta (ex.: troque a cor) e retire e aplique de novo na conversa |
| Cliente recebe só o PDF da SwissRe com o modelo ligado | Log do bot: "modelo da corretora não gerado (motivo)". Template enviado em **Envio da cotação**, Word instalado no computador do bot e PDF até 512 KB |
| PDF não chega ao cliente | `kind = 'document'` em `whatsapp.messages` com `status`/`error_code`. Limite de 512 KB por PDF |
| `password authentication failed for user "cotacao_app"` | Repita o último comando do C5 e recrie a cotação |
