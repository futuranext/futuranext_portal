-- Barber Manager: mensagens automáticas do atendente (lembrete antes do horário e resgate de
-- agendamento não confirmado). Cada envio é registrado uma única vez por (tipo, referência):
-- o lembrete usa o agendamento; o resgate, a tentativa de agendamento. Assim nunca há repetição.

CREATE TABLE futuranext.bot_notifications (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tenant_id uuid NOT NULL,
    tool_slug text NOT NULL CHECK (tool_slug IN ('barbearia')),
    phone text NOT NULL,
    kind text NOT NULL CHECK (kind IN ('lembrete', 'resgate')),
    ref text NOT NULL CHECK (length(ref) BETWEEN 1 AND 80),
    status text NOT NULL DEFAULT 'sending' CHECK (status IN ('sending', 'sent', 'failed', 'skipped')),
    detail text CHECK (length(detail) <= 120),
    created_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (tenant_id, tool_slug, phone) REFERENCES futuranext.bot_contacts (tenant_id, tool_slug, phone),
    UNIQUE (tenant_id, tool_slug, kind, ref)
);
CREATE INDEX bot_notifications_contact ON futuranext.bot_notifications (tenant_id, tool_slug, phone, created_at);

ALTER TABLE futuranext.bot_notifications ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON futuranext.bot_notifications FROM PUBLIC;
GRANT SELECT, INSERT ON futuranext.bot_notifications TO fn_app;
GRANT UPDATE (status, detail) ON futuranext.bot_notifications TO fn_app;
CREATE POLICY team_read ON futuranext.bot_notifications FOR SELECT TO fn_app
    USING (futuranext.can_use_tool(tenant_id, tool_slug, false));
CREATE POLICY bot_read ON futuranext.bot_notifications FOR SELECT TO fn_app
    USING (futuranext.bot_scope(tenant_id, tool_slug));
CREATE POLICY bot_create ON futuranext.bot_notifications FOR INSERT TO fn_app
    WITH CHECK (futuranext.bot_scope(tenant_id, tool_slug));
CREATE POLICY bot_update ON futuranext.bot_notifications FOR UPDATE TO fn_app
    USING (futuranext.bot_scope(tenant_id, tool_slug))
    WITH CHECK (futuranext.bot_scope(tenant_id, tool_slug));

-- Empresas com o atendente ligado ao WhatsApp (só identificadores), para a rotina de envios.
CREATE FUNCTION futuranext.bot_tenants()
RETURNS TABLE (tenant_id uuid, tool_slug text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT channel.tenant_id, channel.tool_slug FROM futuranext.bot_channels channel
    JOIN futuranext.organizations org_row ON org_row.id = channel.tenant_id AND org_row.active
    ORDER BY channel.tenant_id
$$;
REVOKE ALL ON FUNCTION futuranext.bot_tenants() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION futuranext.bot_tenants() TO fn_app;
