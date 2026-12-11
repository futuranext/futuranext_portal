-- Barber Manager, fase 2: telefone do cliente no atendimento, limite de faltas e bloqueio.

-- 1. Telefone do cliente no atendimento (opcional nos manuais; o bot grava o do WhatsApp).
ALTER TABLE futuranext.agenda_slots
    ADD COLUMN client_phone text
        CONSTRAINT agenda_slots_client_phone_check CHECK (
            client_phone IS NULL OR (kind = 'appointment' AND client_phone ~ '^[1-9][0-9]{7,14}$'));
UPDATE futuranext.agenda_slots slot SET client_phone = booking.phone
    FROM futuranext.bot_bookings booking
    WHERE booking.slot_id = slot.id AND slot.kind = 'appointment' AND booking.phone ~ '^[1-9][0-9]{7,14}$';
CREATE INDEX agenda_slots_client ON futuranext.agenda_slots (tenant_id, tool_slug, client_phone)
    WHERE client_phone IS NOT NULL;
GRANT UPDATE (client_phone) ON futuranext.agenda_slots TO fn_app;

-- O barbeiro opera a comanda, mas trocar o telefone (quem é o cliente) segue com o administrador.
CREATE OR REPLACE FUNCTION futuranext.agenda_slot_operator_guard() RETURNS trigger
LANGUAGE plpgsql SET search_path = '' AS $$
BEGIN
    IF current_user = 'fn_app'
        AND NOT futuranext.can_use_tool(NEW.tenant_id, NEW.tool_slug, true)
        AND NOT futuranext.bot_scope(NEW.tenant_id, NEW.tool_slug) THEN
        IF (NEW.starts_at, NEW.ends_at) IS DISTINCT FROM (OLD.starts_at, OLD.ends_at) THEN
            RAISE EXCEPTION 'Somente o administrador remarca atendimentos.' USING ERRCODE = '42501';
        END IF;
        IF NEW.client_phone IS DISTINCT FROM OLD.client_phone THEN
            RAISE EXCEPTION 'Somente o administrador altera o telefone do cliente.' USING ERRCODE = '42501';
        END IF;
    END IF;
    RETURN NEW;
END
$$;

-- 2. Limite de faltas que gera o alerta (sem linha = 3).
CREATE TABLE futuranext.agenda_client_policy (
    tenant_id uuid NOT NULL REFERENCES futuranext.organizations(id),
    tool_slug text NOT NULL CHECK (tool_slug IN ('barbearia', 'clinica')),
    no_show_limit smallint NOT NULL CHECK (no_show_limit BETWEEN 1 AND 20),
    PRIMARY KEY (tenant_id, tool_slug)
);

-- 3. Clientes bloqueados (bloqueio manual do administrador; desbloquear apaga a linha).
CREATE TABLE futuranext.agenda_client_blocks (
    tenant_id uuid NOT NULL REFERENCES futuranext.organizations(id),
    tool_slug text NOT NULL CHECK (tool_slug IN ('barbearia', 'clinica')),
    phone text NOT NULL CHECK (phone ~ '^[1-9][0-9]{7,14}$'),
    reason text NOT NULL DEFAULT '' CHECK (length(reason) <= 200),
    blocked_at timestamptz NOT NULL DEFAULT now(),
    blocked_by uuid REFERENCES futuranext.profiles(user_id) ON DELETE SET NULL,
    PRIMARY KEY (tenant_id, tool_slug, phone)
);

DO $$
DECLARE relation text;
BEGIN
    FOREACH relation IN ARRAY ARRAY['agenda_client_policy', 'agenda_client_blocks'] LOOP
        EXECUTE format('ALTER TABLE futuranext.%I ENABLE ROW LEVEL SECURITY', relation);
        EXECUTE format('REVOKE ALL ON futuranext.%I FROM PUBLIC', relation);
        EXECUTE format('GRANT SELECT, INSERT ON futuranext.%I TO fn_app', relation);
        EXECUTE format(
            'CREATE POLICY agenda_read ON futuranext.%I FOR SELECT TO fn_app
             USING (futuranext.can_use_tool(tenant_id, tool_slug, false))', relation);
        -- O atendente do WhatsApp consulta o bloqueio para passar a conversa à equipe.
        EXECUTE format(
            'CREATE POLICY bot_read ON futuranext.%I FOR SELECT TO fn_app
             USING (futuranext.bot_scope(tenant_id, tool_slug))', relation);
        EXECUTE format(
            'CREATE TRIGGER audit_change AFTER INSERT OR UPDATE OR DELETE ON futuranext.%I
             FOR EACH ROW EXECUTE FUNCTION futuranext.audit_change()', relation);
    END LOOP;
END
$$;

GRANT UPDATE (no_show_limit) ON futuranext.agenda_client_policy TO fn_app;
CREATE POLICY agenda_create ON futuranext.agenda_client_policy FOR INSERT TO fn_app
    WITH CHECK (futuranext.can_use_tool(tenant_id, tool_slug, true));
CREATE POLICY agenda_update ON futuranext.agenda_client_policy FOR UPDATE TO fn_app
    USING (futuranext.can_use_tool(tenant_id, tool_slug, true))
    WITH CHECK (futuranext.can_use_tool(tenant_id, tool_slug, true));

GRANT UPDATE (reason) ON futuranext.agenda_client_blocks TO fn_app;
GRANT DELETE ON futuranext.agenda_client_blocks TO fn_app;
CREATE POLICY agenda_create ON futuranext.agenda_client_blocks FOR INSERT TO fn_app
    WITH CHECK (futuranext.can_use_tool(tenant_id, tool_slug, true) AND blocked_by = futuranext.actor());
CREATE POLICY agenda_update ON futuranext.agenda_client_blocks FOR UPDATE TO fn_app
    USING (futuranext.can_use_tool(tenant_id, tool_slug, true))
    WITH CHECK (futuranext.can_use_tool(tenant_id, tool_slug, true));
CREATE POLICY agenda_delete ON futuranext.agenda_client_blocks FOR DELETE TO fn_app
    USING (futuranext.can_use_tool(tenant_id, tool_slug, true));
