-- Barber Manager com WhatsApp incluso, integração automática do bot e exclusão de serviços/produtos.

-- 1. A licença do Barber Manager inclui o WhatsApp (mesma instância por empresa).
CREATE OR REPLACE FUNCTION whatsapp.tenant_licensed(org uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT EXISTS (
        SELECT FROM futuranext.products product
        JOIN futuranext.tenant_products license ON license.product_id = product.id
        JOIN futuranext.organizations org_row ON org_row.id = license.tenant_id
        WHERE license.tenant_id = org AND org_row.active
          AND product.slug IN ('whatsapp', 'barbearia') AND product.active
          AND license.active AND license.starts_at <= now()
          AND (license.ends_at IS NULL OR license.ends_at > now())
    )
$$;

-- 2. Canal do bot criado automaticamente quando o número conecta: segredo do webhook e chave wp_
-- ficam cifrados (AES-GCM, chave do runtime) e nunca aparecem na tela.
CREATE TABLE futuranext.bot_channels (
    tenant_id uuid NOT NULL REFERENCES futuranext.organizations(id),
    tool_slug text NOT NULL CHECK (tool_slug IN ('barbearia')),
    instance_id uuid NOT NULL,
    key_id uuid,
    webhook_secret bytea NOT NULL CHECK (octet_length(webhook_secret) BETWEEN 29 AND 512),
    api_key bytea NOT NULL CHECK (octet_length(api_key) BETWEEN 29 AND 512),
    provisioned_at timestamptz NOT NULL DEFAULT now(),
    provisioned_by uuid REFERENCES futuranext.profiles(user_id) ON DELETE SET NULL,
    PRIMARY KEY (tenant_id, tool_slug)
);

ALTER TABLE futuranext.bot_channels ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON futuranext.bot_channels FROM PUBLIC;
GRANT SELECT, INSERT, DELETE ON futuranext.bot_channels TO fn_app;
CREATE POLICY bot_channels_read ON futuranext.bot_channels FOR SELECT TO fn_app
    USING (futuranext.can_use_tool(tenant_id, tool_slug, false));
CREATE POLICY bot_channels_write ON futuranext.bot_channels FOR INSERT TO fn_app
    WITH CHECK (futuranext.can_use_tool(tenant_id, tool_slug, true));
CREATE POLICY bot_channels_delete ON futuranext.bot_channels FOR DELETE TO fn_app
    USING (futuranext.can_use_tool(tenant_id, tool_slug, true));
CREATE TRIGGER audit_change AFTER INSERT OR UPDATE OR DELETE ON futuranext.bot_channels
    FOR EACH ROW EXECUTE FUNCTION futuranext.audit_change();

-- Eventos recebidos do WhatsApp para o bot (fila; o conteúdo fica cifrado). Idempotente por evento.
CREATE TABLE futuranext.bot_inbound_events (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES futuranext.organizations(id),
    tool_slug text NOT NULL CHECK (tool_slug IN ('barbearia')),
    event_id text NOT NULL CHECK (length(event_id) BETWEEN 1 AND 120),
    event_type text NOT NULL CHECK (length(event_type) BETWEEN 1 AND 60),
    payload bytea NOT NULL CHECK (octet_length(payload) <= 262144),
    received_at timestamptz NOT NULL DEFAULT now(),
    processed_at timestamptz,
    attempts integer NOT NULL DEFAULT 0,
    UNIQUE (tenant_id, tool_slug, event_id)
);
CREATE INDEX bot_inbound_pending ON futuranext.bot_inbound_events (tenant_id, tool_slug, id)
    WHERE processed_at IS NULL;

ALTER TABLE futuranext.bot_inbound_events ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON futuranext.bot_inbound_events FROM PUBLIC;
GRANT SELECT ON futuranext.bot_inbound_events TO fn_app;
CREATE POLICY bot_inbound_read ON futuranext.bot_inbound_events FOR SELECT TO fn_app
    USING (futuranext.can_use_tool(tenant_id, tool_slug, true));

-- O webhook chega sem sessão de usuário: só estas duas funções, de escopo explícito, o atendem.
CREATE FUNCTION futuranext.bot_channel_secret(org uuid, slug text)
RETURNS bytea LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT channel.webhook_secret FROM futuranext.bot_channels channel
    JOIN futuranext.organizations org_row ON org_row.id = channel.tenant_id AND org_row.active
    -- Parâmetros qualificados: `slug` sozinho seria a coluna organizations.slug.
    WHERE channel.tenant_id = bot_channel_secret.org AND channel.tool_slug = bot_channel_secret.slug
$$;

CREATE FUNCTION futuranext.record_bot_event(
    org uuid, slug text, event text, kind text, sealed bytea
) RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
BEGIN
    IF NOT EXISTS (SELECT FROM futuranext.bot_channels WHERE tenant_id = org AND tool_slug = slug) THEN
        RETURN false;
    END IF;
    INSERT INTO futuranext.bot_inbound_events (tenant_id, tool_slug, event_id, event_type, payload)
    VALUES (org, slug, event, kind, sealed)
    ON CONFLICT (tenant_id, tool_slug, event_id) DO NOTHING;
    RETURN FOUND;
END
$$;

REVOKE ALL ON FUNCTION futuranext.bot_channel_secret(uuid, text),
    futuranext.record_bot_event(uuid, text, text, text, bytea) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION futuranext.bot_channel_secret(uuid, text),
    futuranext.record_bot_event(uuid, text, text, text, bytea) TO fn_app;

-- 3. A cópia do fluxo modelo não leva FAQ, base de conhecimento nem observações: são dados da
-- empresa que serve de modelo (Barbearia Stylus) e não valem para as outras.
CREATE OR REPLACE FUNCTION futuranext.template_flow(flow jsonb) RETURNS jsonb
LANGUAGE sql IMMUTABLE SET search_path = '' AS $$
    SELECT jsonb_set(
        flow || jsonb_build_object('faq', '[]'::jsonb, 'base_conhecimento', ''),
        '{regras,observacoes}', '""'::jsonb, false
    )
$$;

CREATE OR REPLACE FUNCTION futuranext.ensure_tool_flow(org uuid, slug text)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
BEGIN
    IF NOT futuranext.can_manage_flow(org, slug, false) THEN
        RETURN;
    END IF;
    INSERT INTO futuranext.tool_flows (tenant_id, tool_slug, flow, copied_from, updated_by)
    SELECT org, slug, futuranext.template_flow(template.flow), template.tenant_id,
           (SELECT user_id FROM futuranext.profiles WHERE user_id = futuranext.actor())
    FROM futuranext.tool_flows template
    WHERE template.tool_slug = slug AND template.is_template
    ON CONFLICT (tenant_id, tool_slug) DO NOTHING;
END
$$;

CREATE OR REPLACE FUNCTION futuranext.reset_tool_flow(org uuid, slug text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    template futuranext.tool_flows;
BEGIN
    IF NOT futuranext.can_manage_flow(org, slug, true) THEN
        RETURN false;
    END IF;
    SELECT * INTO template FROM futuranext.tool_flows WHERE tool_slug = slug AND is_template;
    IF NOT FOUND OR template.tenant_id = org THEN
        RETURN false;
    END IF;
    -- Mantém FAQ, base de conhecimento e observações próprias da empresa.
    UPDATE futuranext.tool_flows current
    SET flow = jsonb_set(
            futuranext.template_flow(template.flow)
                || jsonb_build_object('faq', coalesce(current.flow -> 'faq', '[]'::jsonb),
                                      'base_conhecimento', coalesce(current.flow -> 'base_conhecimento', '""'::jsonb)),
            '{regras,observacoes}', coalesce(current.flow #> '{regras,observacoes}', '""'::jsonb), false),
        version = current.version + 1, copied_from = template.tenant_id, updated_at = now(),
        updated_by = (SELECT user_id FROM futuranext.profiles WHERE user_id = futuranext.actor())
    WHERE current.tenant_id = org AND current.tool_slug = slug;
    RETURN FOUND;
END
$$;

REVOKE ALL ON FUNCTION futuranext.template_flow(jsonb) FROM PUBLIC;

-- 4. Exclusão de serviços e produtos. Serviço com agendamentos é protegido pela FK: o portal
-- orienta a desativar para preservar o histórico.
GRANT DELETE ON futuranext.agenda_services, futuranext.agenda_offerings TO fn_app;
CREATE POLICY agenda_delete ON futuranext.agenda_services FOR DELETE TO fn_app
    USING (futuranext.can_use_tool(tenant_id, tool_slug, true));
CREATE POLICY agenda_delete ON futuranext.agenda_offerings FOR DELETE TO fn_app
    USING (futuranext.can_use_tool(tenant_id, tool_slug, true));
DROP TRIGGER audit_change ON futuranext.agenda_services;
DROP TRIGGER audit_change ON futuranext.agenda_offerings;
CREATE TRIGGER audit_change AFTER INSERT OR UPDATE OR DELETE ON futuranext.agenda_services
    FOR EACH ROW EXECUTE FUNCTION futuranext.audit_change();
CREATE TRIGGER audit_change AFTER INSERT OR UPDATE OR DELETE ON futuranext.agenda_offerings
    FOR EACH ROW EXECUTE FUNCTION futuranext.audit_change();
