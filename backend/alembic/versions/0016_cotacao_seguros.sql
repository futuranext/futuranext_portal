-- Cotação de Seguros (Equinos): dados do bot e do portal de agentes, antes no MongoDB.
--
-- * Schema privado `cotacao`, fora da Data API. Somente o papel de runtime cotacao_app (criado
--   aqui sem LOGIN; `python -m app.db_admin setup-cotacao-role` define senha e LOGIN) e o dono
--   das migrações têm acesso.
-- * cotacao_app só enxerga a empresa da transação (`cotacao.tenant_id`, definido pelo serviço a
--   partir do token do portal ou da configuração do bot). RLS forçada em todas as tabelas.
-- * Mapa das coleções MongoDB: messages -> messages, conversations -> handoff_events,
--   quotations -> quotations, pdfs -> quotation_pdfs, attendance_modes -> attendance_modes,
--   faq_topics -> faq_topics, bot_work_schedule e swissre_rules -> settings. A coleção agents
--   não é migrada: os agentes passam a ser usuários da empresa no portal FuturaNext.
-- * `legacy_id` guarda o _id do MongoDB para a importação poder ser repetida sem duplicar.

CREATE SCHEMA cotacao;
REVOKE ALL ON SCHEMA cotacao FROM PUBLIC;

DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'cotacao_app') THEN
        CREATE ROLE cotacao_app NOLOGIN;
    END IF;
END
$$;

GRANT USAGE ON SCHEMA cotacao TO cotacao_app;

CREATE FUNCTION cotacao.tenant() RETURNS uuid
LANGUAGE sql STABLE SET search_path = '' AS $$
    SELECT nullif(current_setting('cotacao.tenant_id', true), '')::uuid
$$;

-- Histórico de mensagens exibido no portal (user, bot e agent).
CREATE TABLE cotacao.messages (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES futuranext.organizations (id) ON DELETE CASCADE,
    phone text NOT NULL CHECK (phone ~ '^[0-9]{8,15}$'),
    sender text NOT NULL CHECK (sender IN ('user', 'bot', 'agent', 'human')),
    message text NOT NULL CHECK (length(message) <= 20000),
    message_type text NOT NULL DEFAULT 'text' CHECK (length(message_type) BETWEEN 1 AND 40),
    agent_email text CHECK (length(agent_email) <= 320),
    created_at timestamptz NOT NULL DEFAULT now(),
    legacy_id text UNIQUE CHECK (length(legacy_id) <= 64)
);
CREATE INDEX messages_by_phone ON cotacao.messages (tenant_id, phone, created_at, id);
CREATE INDEX messages_recent ON cotacao.messages (tenant_id, created_at DESC);

-- Eventos de transferência e atendimento (antes: coleção conversations).
CREATE TABLE cotacao.handoff_events (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES futuranext.organizations (id) ON DELETE CASCADE,
    phone text NOT NULL CHECK (phone ~ '^[0-9]{8,15}$'),
    message text NOT NULL DEFAULT '' CHECK (length(message) <= 20000),
    response text NOT NULL DEFAULT '' CHECK (length(response) <= 20000),
    message_type text NOT NULL CHECK (message_type IN ('bot', 'human', 'user')),
    agent_email text CHECK (length(agent_email) <= 320),
    needs_human boolean NOT NULL DEFAULT false,
    created_at timestamptz NOT NULL DEFAULT now(),
    legacy_id text UNIQUE CHECK (length(legacy_id) <= 64)
);
CREATE INDEX handoff_events_by_phone ON cotacao.handoff_events (tenant_id, phone, created_at);

CREATE TABLE cotacao.quotations (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES futuranext.organizations (id) ON DELETE CASCADE,
    phone text NOT NULL CHECK (phone ~ '^[0-9]{8,15}$'),
    cotacao_id text CHECK (cotacao_id ~ '^[A-Za-z0-9_-]{1,80}$'),
    client_data jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(client_data) = 'object'),
    pdf_path text CHECK (length(pdf_path) <= 500),
    status text NOT NULL CHECK (length(status) BETWEEN 1 AND 40),
    completed_by text CHECK (length(completed_by) <= 40),
    agent_email text CHECK (length(agent_email) <= 320),
    created_at timestamptz NOT NULL DEFAULT now(),
    completed_at timestamptz,
    legacy_id text UNIQUE CHECK (length(legacy_id) <= 64)
);
CREATE INDEX quotations_recent ON cotacao.quotations (tenant_id, created_at DESC);
CREATE INDEX quotations_by_phone ON cotacao.quotations (tenant_id, phone, created_at DESC);

-- PDFs das cotações (antes: coleção pdfs em base64). Até 5 MB por arquivo.
CREATE TABLE cotacao.quotation_pdfs (
    tenant_id uuid NOT NULL REFERENCES futuranext.organizations (id) ON DELETE CASCADE,
    cotacao_id text NOT NULL CHECK (cotacao_id ~ '^[A-Za-z0-9_-]{1,80}$'),
    filename text NOT NULL CHECK (length(filename) BETWEEN 1 AND 200),
    content bytea NOT NULL CHECK (octet_length(content) BETWEEN 1 AND 5242880),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, cotacao_id)
);

-- Modo de atendimento por telefone: bot responde ou pessoa assumiu.
CREATE TABLE cotacao.attendance_modes (
    tenant_id uuid NOT NULL REFERENCES futuranext.organizations (id) ON DELETE CASCADE,
    phone text NOT NULL CHECK (phone ~ '^[0-9]{8,15}$'),
    mode text NOT NULL CHECK (mode IN ('bot', 'human')),
    updated_at timestamptz NOT NULL DEFAULT now(),
    updated_by text CHECK (length(updated_by) <= 320),
    source text CHECK (length(source) <= 40),
    reason text CHECK (length(reason) <= 80),
    PRIMARY KEY (tenant_id, phone)
);

CREATE TABLE cotacao.faq_topics (
    tenant_id uuid NOT NULL REFERENCES futuranext.organizations (id) ON DELETE CASCADE,
    id integer NOT NULL CHECK (id BETWEEN 1 AND 100000),
    titulo text NOT NULL CHECK (length(titulo) BETWEEN 1 AND 200),
    resumo text NOT NULL DEFAULT '' CHECK (length(resumo) <= 10000),
    palavras_chave text[] NOT NULL DEFAULT '{}' CHECK (cardinality(palavras_chave) <= 200),
    ativo boolean NOT NULL DEFAULT true,
    ordem integer NOT NULL DEFAULT 0,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    updated_by text CHECK (length(updated_by) <= 320),
    PRIMARY KEY (tenant_id, id)
);

-- Configurações editáveis no portal: horário do bot e regras SwissRe (documentos JSON).
CREATE TABLE cotacao.settings (
    tenant_id uuid NOT NULL REFERENCES futuranext.organizations (id) ON DELETE CASCADE,
    key text NOT NULL CHECK (key IN ('bot_schedule', 'swissre_rules')),
    value jsonb NOT NULL CHECK (jsonb_typeof(value) = 'object' AND pg_column_size(value) <= 1048576),
    updated_at timestamptz NOT NULL DEFAULT now(),
    updated_by text CHECK (length(updated_by) <= 320),
    PRIMARY KEY (tenant_id, key)
);

-- Estado da conversa do bot por telefone (antes só em memória do processo).
CREATE TABLE cotacao.bot_sessions (
    tenant_id uuid NOT NULL REFERENCES futuranext.organizations (id) ON DELETE CASCADE,
    phone text NOT NULL CHECK (phone ~ '^[0-9]{8,15}$'),
    state jsonb NOT NULL CHECK (jsonb_typeof(state) = 'object' AND pg_column_size(state) <= 262144),
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, phone)
);

-- Caixa de entrada dos webhooks do WhatsApp: o webhook só grava; o worker processa em ordem.
CREATE TABLE cotacao.inbound_events (
    event_id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES futuranext.organizations (id) ON DELETE CASCADE,
    phone text NOT NULL CHECK (phone ~ '^[0-9]{8,15}$'),
    message text CHECK (length(message) <= 4096),
    provider_message_id text CHECK (length(provider_message_id) <= 200),
    status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'processing', 'done', 'failed')),
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    lease_until timestamptz,
    error_code text CHECK (length(error_code) <= 80),
    received_at timestamptz NOT NULL DEFAULT now(),
    processed_at timestamptz
);
CREATE INDEX inbound_events_pending ON cotacao.inbound_events (received_at)
    WHERE status IN ('pending', 'processing');
CREATE INDEX inbound_events_done ON cotacao.inbound_events (processed_at) WHERE status IN ('done', 'failed');

DO $$
DECLARE
    relation text;
BEGIN
    FOREACH relation IN ARRAY ARRAY[
        'messages', 'handoff_events', 'quotations', 'quotation_pdfs', 'attendance_modes',
        'faq_topics', 'settings', 'bot_sessions', 'inbound_events'
    ] LOOP
        EXECUTE format('ALTER TABLE cotacao.%I ENABLE ROW LEVEL SECURITY', relation);
        EXECUTE format('ALTER TABLE cotacao.%I FORCE ROW LEVEL SECURITY', relation);
        EXECUTE format('CREATE POLICY owner_operations ON cotacao.%I TO %I USING (true) WITH CHECK (true)',
                       relation, current_user);
        EXECUTE format('CREATE POLICY app_tenant ON cotacao.%I TO cotacao_app '
                       'USING (tenant_id = cotacao.tenant()) WITH CHECK (tenant_id = cotacao.tenant())',
                       relation);
    END LOOP;
END
$$;

-- Licença vigente da ferramenta, com as mesmas regras de futuranext.can_use_tool (sem usuário).
CREATE FUNCTION cotacao.tenant_licensed(org uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT EXISTS (
        SELECT FROM futuranext.organizations organization
        JOIN futuranext.tenant_products license ON license.tenant_id = organization.id
        JOIN futuranext.products product ON product.id = license.product_id
        WHERE organization.id = org AND organization.active
          AND product.slug = 'cotacao-seguros' AND product.active
          AND license.active AND license.starts_at <= now()
          AND (license.ends_at IS NULL OR license.ends_at > now())
    )
$$;

REVOKE ALL ON ALL TABLES IN SCHEMA cotacao FROM PUBLIC;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA cotacao FROM PUBLIC;

GRANT SELECT, INSERT ON cotacao.messages, cotacao.handoff_events TO cotacao_app;
GRANT SELECT, INSERT, UPDATE ON cotacao.quotations TO cotacao_app;
GRANT SELECT, INSERT ON cotacao.quotation_pdfs TO cotacao_app;
GRANT SELECT, INSERT, UPDATE ON cotacao.attendance_modes, cotacao.faq_topics, cotacao.settings TO cotacao_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON cotacao.bot_sessions, cotacao.inbound_events TO cotacao_app;
GRANT EXECUTE ON FUNCTION cotacao.tenant(), cotacao.tenant_licensed(uuid) TO cotacao_app;

DO $$
DECLARE
    api_role text;
BEGIN
    FOREACH api_role IN ARRAY ARRAY['anon', 'authenticated', 'service_role'] LOOP
        IF EXISTS (SELECT FROM pg_roles WHERE rolname = api_role) THEN
            EXECUTE format('REVOKE ALL ON SCHEMA cotacao FROM %I', api_role);
            EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA cotacao FROM %I', api_role);
            EXECUTE format('REVOKE ALL ON ALL SEQUENCES IN SCHEMA cotacao FROM %I', api_role);
            EXECUTE format('REVOKE ALL ON ALL FUNCTIONS IN SCHEMA cotacao FROM %I', api_role);
        END IF;
    END LOOP;
END
$$;
