-- Barber Manager: atendente de IA que responde pelo WhatsApp da empresa.
--
-- O bot roda dentro da API, sem usuário logado. Ele abre a transação com fn.tenant_id = empresa e
-- fn.bot = 'barbearia' e sem fn.actor_id. A função bot_scope só aceita esse contexto quando a empresa
-- está ativa, tem a licença do Barber Manager e o canal do bot foi criado ao conectar o número.
-- As políticas "bot_*" abaixo dão a esse contexto só o necessário: ler cadastros e agenda,
-- criar/cancelar atendimentos e manter as próprias conversas. Ele não altera cadastros.

CREATE FUNCTION futuranext.bot_scope(org uuid, slug text) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT current_setting('fn.bot', true) = bot_scope.slug
       AND bot_scope.org = futuranext.tenant()
       AND futuranext.actor() IS NULL
       AND EXISTS (
            SELECT FROM futuranext.bot_channels channel
            JOIN futuranext.organizations org_row ON org_row.id = channel.tenant_id AND org_row.active
            JOIN futuranext.tenant_products license ON license.tenant_id = channel.tenant_id
            JOIN futuranext.products product ON product.id = license.product_id
            WHERE channel.tenant_id = bot_scope.org AND channel.tool_slug = bot_scope.slug
              AND product.slug = bot_scope.slug AND product.active AND license.active
              AND license.starts_at <= now() AND (license.ends_at IS NULL OR license.ends_at > now())
       )
$$;
REVOKE ALL ON FUNCTION futuranext.bot_scope(uuid, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION futuranext.bot_scope(uuid, text) TO fn_app;

-- 1. Agenda: leitura dos cadastros; criação e mudança de estado dos atendimentos.
DO $$
DECLARE relation text;
BEGIN
    FOREACH relation IN ARRAY ARRAY[
        'agenda_professionals', 'agenda_services', 'agenda_offerings', 'agenda_hours',
        'agenda_conversation', 'agenda_slots'
    ] LOOP
        EXECUTE format(
            'CREATE POLICY bot_read ON futuranext.%I FOR SELECT TO fn_app
             USING (futuranext.bot_scope(tenant_id, tool_slug))', relation
        );
    END LOOP;
END
$$;
-- SELECT ... FOR UPDATE/SHARE (trava do barbeiro e do serviço ao agendar) exige uma política de
-- UPDATE. WITH CHECK (false) mantém os cadastros somente leitura para o bot.
CREATE POLICY bot_lock ON futuranext.agenda_professionals FOR UPDATE TO fn_app
    USING (futuranext.bot_scope(tenant_id, tool_slug)) WITH CHECK (false);
CREATE POLICY bot_lock ON futuranext.agenda_services FOR UPDATE TO fn_app
    USING (futuranext.bot_scope(tenant_id, tool_slug)) WITH CHECK (false);
CREATE POLICY bot_create ON futuranext.agenda_slots FOR INSERT TO fn_app
    WITH CHECK (futuranext.bot_scope(tenant_id, tool_slug) AND kind = 'appointment' AND status = 'scheduled');
CREATE POLICY bot_update ON futuranext.agenda_slots FOR UPDATE TO fn_app
    USING (futuranext.bot_scope(tenant_id, tool_slug) AND kind = 'appointment')
    WITH CHECK (futuranext.bot_scope(tenant_id, tool_slug) AND kind = 'appointment');

-- 2. Canal e fila de eventos.
CREATE POLICY bot_read ON futuranext.bot_channels FOR SELECT TO fn_app
    USING (futuranext.bot_scope(tenant_id, tool_slug));

-- `contact`: HMAC do telefone (sem o número em claro), para processar cada cliente em ordem.
ALTER TABLE futuranext.bot_inbound_events
    ADD COLUMN contact text CHECK (contact ~ '^[0-9a-f]{40}$'),
    ADD COLUMN locked_until timestamptz,
    ADD COLUMN last_error text CHECK (length(last_error) <= 120);
CREATE INDEX bot_inbound_contact ON futuranext.bot_inbound_events (tenant_id, tool_slug, contact, id)
    WHERE processed_at IS NULL;
GRANT UPDATE (processed_at, attempts, locked_until, last_error) ON futuranext.bot_inbound_events TO fn_app;
CREATE POLICY bot_read ON futuranext.bot_inbound_events FOR SELECT TO fn_app
    USING (futuranext.bot_scope(tenant_id, tool_slug));
CREATE POLICY bot_update ON futuranext.bot_inbound_events FOR UPDATE TO fn_app
    USING (futuranext.bot_scope(tenant_id, tool_slug))
    WITH CHECK (futuranext.bot_scope(tenant_id, tool_slug));

-- Mensagens recebidas antes do atendente existir não são respondidas horas depois.
UPDATE futuranext.bot_inbound_events SET processed_at = now(), last_error = 'BEFORE_BOT'
WHERE processed_at IS NULL;

DROP FUNCTION futuranext.record_bot_event(uuid, text, text, text, bytea);
CREATE FUNCTION futuranext.record_bot_event(
    org uuid, slug text, event text, kind text, sealed bytea, contact_key text
) RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
BEGIN
    IF NOT EXISTS (SELECT FROM futuranext.bot_channels channel
                   WHERE channel.tenant_id = org AND channel.tool_slug = slug) THEN
        RETURN false;
    END IF;
    INSERT INTO futuranext.bot_inbound_events (tenant_id, tool_slug, event_id, event_type, payload, contact)
    VALUES (org, slug, event, kind, sealed, contact_key)
    ON CONFLICT (tenant_id, tool_slug, event_id) DO NOTHING;
    RETURN FOUND;
END
$$;

-- Trabalho pendente de todas as empresas: só identificadores, sem conteúdo. Um cliente com
-- eventos em processamento (lease ativo) fica de fora até terminar, preservando a ordem.
CREATE FUNCTION futuranext.bot_pending_work(max_items integer)
RETURNS TABLE (tenant_id uuid, tool_slug text, contact text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT event.tenant_id, event.tool_slug, event.contact
    FROM futuranext.bot_inbound_events event
    JOIN futuranext.bot_channels channel
        ON channel.tenant_id = event.tenant_id AND channel.tool_slug = event.tool_slug
    JOIN futuranext.organizations org_row ON org_row.id = event.tenant_id AND org_row.active
    WHERE event.processed_at IS NULL
    GROUP BY event.tenant_id, event.tool_slug, event.contact
    HAVING bool_and(event.locked_until IS NULL OR event.locked_until < now())
    ORDER BY min(event.id)
    LIMIT least(greatest(max_items, 1), 100)
$$;

-- Limpeza: eventos processados há mais de 7 dias (o conteúdo já está nas conversas).
CREATE FUNCTION futuranext.bot_prune() RETURNS integer
LANGUAGE sql SECURITY DEFINER SET search_path = '' AS $$
    WITH removed AS (
        DELETE FROM futuranext.bot_inbound_events
        WHERE processed_at < now() - interval '7 days' RETURNING 1
    ) SELECT count(*)::integer FROM removed
$$;

REVOKE ALL ON FUNCTION futuranext.record_bot_event(uuid, text, text, text, bytea, text),
    futuranext.bot_pending_work(integer), futuranext.bot_prune() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION futuranext.record_bot_event(uuid, text, text, text, bytea, text),
    futuranext.bot_pending_work(integer), futuranext.bot_prune() TO fn_app;

-- 3. Nome da empresa e fluxo vigente para o bot: o fluxo da empresa ou, se ela ainda não abriu a
-- tela do fluxo, uma cópia do modelo (sem FAQ, base de conhecimento e observações da Stylus).
CREATE FUNCTION futuranext.bot_profile(org uuid, slug text) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT jsonb_build_object(
        'empresa', org_row.name,
        'flow', coalesce(
            (SELECT own.flow FROM futuranext.tool_flows own
             WHERE own.tenant_id = bot_profile.org AND own.tool_slug = bot_profile.slug),
            (SELECT futuranext.template_flow(template.flow) FROM futuranext.tool_flows template
             WHERE template.tool_slug = bot_profile.slug AND template.is_template)
        )
    )
    FROM futuranext.organizations org_row
    WHERE org_row.id = bot_profile.org AND futuranext.bot_scope(bot_profile.org, bot_profile.slug)
$$;
REVOKE ALL ON FUNCTION futuranext.bot_profile(uuid, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION futuranext.bot_profile(uuid, text) TO fn_app;

-- 4. Atendimento: liga/desliga do bot, clientes (contatos), mensagens e agendamentos feitos pelo bot.
CREATE TABLE futuranext.bot_preferences (
    tenant_id uuid NOT NULL REFERENCES futuranext.organizations(id),
    tool_slug text NOT NULL CHECK (tool_slug IN ('barbearia')),
    enabled boolean NOT NULL DEFAULT true,
    updated_at timestamptz NOT NULL DEFAULT now(),
    updated_by uuid REFERENCES futuranext.profiles(user_id) ON DELETE SET NULL,
    PRIMARY KEY (tenant_id, tool_slug)
);

CREATE TABLE futuranext.bot_contacts (
    tenant_id uuid NOT NULL REFERENCES futuranext.organizations(id),
    tool_slug text NOT NULL CHECK (tool_slug IN ('barbearia')),
    phone text NOT NULL CHECK (phone ~ '^[1-9][0-9]{7,14}$'),
    name text CHECK (length(btrim(name)) BETWEEN 1 AND 100),
    mode text NOT NULL DEFAULT 'bot' CHECK (mode IN ('bot', 'human')),
    mode_reason text CHECK (length(mode_reason) <= 200),
    mode_changed_at timestamptz,
    state jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(state) = 'object' AND octet_length(state::text) <= 16384),
    turns integer NOT NULL DEFAULT 0 CHECK (turns >= 0),
    last_inbound_at timestamptz,
    last_outbound_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, tool_slug, phone)
);
CREATE INDEX bot_contacts_recent ON futuranext.bot_contacts
    (tenant_id, tool_slug, greatest(last_inbound_at, last_outbound_at) DESC NULLS LAST);

CREATE TABLE futuranext.bot_messages (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tenant_id uuid NOT NULL,
    tool_slug text NOT NULL,
    phone text NOT NULL,
    author text NOT NULL CHECK (author IN ('cliente', 'bot', 'equipe')),
    body text NOT NULL CHECK (length(body) BETWEEN 1 AND 4096),
    event_id text CHECK (length(event_id) BETWEEN 1 AND 120),
    created_at timestamptz NOT NULL DEFAULT now(),
    created_by uuid REFERENCES futuranext.profiles(user_id) ON DELETE SET NULL,
    FOREIGN KEY (tenant_id, tool_slug, phone) REFERENCES futuranext.bot_contacts (tenant_id, tool_slug, phone),
    UNIQUE (tenant_id, tool_slug, event_id)
);
CREATE INDEX bot_messages_contact ON futuranext.bot_messages (tenant_id, tool_slug, phone, id DESC);
CREATE INDEX bot_messages_day ON futuranext.bot_messages (tenant_id, tool_slug, created_at)
    WHERE author = 'bot';

-- Um agendamento do bot pode ter vários serviços (um horário por serviço, em sequência).
CREATE TABLE futuranext.bot_bookings (
    slot_id uuid PRIMARY KEY REFERENCES futuranext.agenda_slots(id),
    tenant_id uuid NOT NULL,
    tool_slug text NOT NULL,
    phone text NOT NULL,
    booking_id uuid NOT NULL,
    position smallint NOT NULL CHECK (position BETWEEN 0 AND 9),
    created_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (tenant_id, tool_slug, phone) REFERENCES futuranext.bot_contacts (tenant_id, tool_slug, phone),
    UNIQUE (tenant_id, tool_slug, booking_id, position)
);
CREATE INDEX bot_bookings_contact ON futuranext.bot_bookings (tenant_id, tool_slug, phone);

DO $$
DECLARE relation text;
BEGIN
    FOREACH relation IN ARRAY ARRAY['bot_preferences', 'bot_contacts', 'bot_messages', 'bot_bookings'] LOOP
        EXECUTE format('ALTER TABLE futuranext.%I ENABLE ROW LEVEL SECURITY', relation);
        EXECUTE format('REVOKE ALL ON futuranext.%I FROM PUBLIC', relation);
        EXECUTE format('GRANT SELECT, INSERT ON futuranext.%I TO fn_app', relation);
        -- Equipe da empresa (qualquer usuário do Barber Manager) acompanha as conversas.
        EXECUTE format(
            'CREATE POLICY team_read ON futuranext.%I FOR SELECT TO fn_app
             USING (futuranext.can_use_tool(tenant_id, tool_slug, false))', relation
        );
        EXECUTE format(
            'CREATE POLICY bot_read ON futuranext.%I FOR SELECT TO fn_app
             USING (futuranext.bot_scope(tenant_id, tool_slug))', relation
        );
    END LOOP;
END
$$;

-- Liga/desliga: administrador da empresa.
GRANT UPDATE (enabled, updated_at, updated_by) ON futuranext.bot_preferences TO fn_app;
CREATE POLICY admin_write ON futuranext.bot_preferences FOR INSERT TO fn_app
    WITH CHECK (futuranext.can_use_tool(tenant_id, tool_slug, true));
CREATE POLICY admin_update ON futuranext.bot_preferences FOR UPDATE TO fn_app
    USING (futuranext.can_use_tool(tenant_id, tool_slug, true))
    WITH CHECK (futuranext.can_use_tool(tenant_id, tool_slug, true));

-- Contatos e mensagens: o bot cria e atualiza; a equipe assume/devolve a conversa e responde.
GRANT UPDATE (name, mode, mode_reason, mode_changed_at, state, turns, last_inbound_at,
    last_outbound_at, updated_at) ON futuranext.bot_contacts TO fn_app;
CREATE POLICY bot_create ON futuranext.bot_contacts FOR INSERT TO fn_app
    WITH CHECK (futuranext.bot_scope(tenant_id, tool_slug));
CREATE POLICY bot_update ON futuranext.bot_contacts FOR UPDATE TO fn_app
    USING (futuranext.bot_scope(tenant_id, tool_slug))
    WITH CHECK (futuranext.bot_scope(tenant_id, tool_slug));
CREATE POLICY team_update ON futuranext.bot_contacts FOR UPDATE TO fn_app
    USING (futuranext.can_use_tool(tenant_id, tool_slug, false))
    WITH CHECK (futuranext.can_use_tool(tenant_id, tool_slug, false));

CREATE POLICY bot_create ON futuranext.bot_messages FOR INSERT TO fn_app
    WITH CHECK (futuranext.bot_scope(tenant_id, tool_slug) AND author IN ('cliente', 'bot')
                AND created_by IS NULL);
CREATE POLICY team_create ON futuranext.bot_messages FOR INSERT TO fn_app
    WITH CHECK (futuranext.can_use_tool(tenant_id, tool_slug, false) AND author = 'equipe'
                AND created_by = futuranext.actor() AND event_id IS NULL);

CREATE POLICY bot_create ON futuranext.bot_bookings FOR INSERT TO fn_app
    WITH CHECK (futuranext.bot_scope(tenant_id, tool_slug));

CREATE TRIGGER audit_change AFTER INSERT OR UPDATE OR DELETE ON futuranext.bot_preferences
    FOR EACH ROW EXECUTE FUNCTION futuranext.audit_change();
CREATE TRIGGER audit_change AFTER INSERT OR DELETE ON futuranext.bot_bookings
    FOR EACH ROW EXECUTE FUNCTION futuranext.audit_change();
