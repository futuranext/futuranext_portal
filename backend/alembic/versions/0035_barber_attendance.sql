-- Barber Manager: painel gerenciável (docs/BARBER_MANAGER.md, seção 17).
-- 1. Início real do atendimento ("Iniciar atendimento") e espera pelo cliente atrasado
--    ("Aguardar mais 10 minutos"). Quem atende (usuário comum) grava pela política agenda_operate.
ALTER TABLE futuranext.agenda_slots
    ADD COLUMN started_at timestamptz,
    ADD COLUMN wait_until timestamptz,
    ADD CONSTRAINT agenda_slots_attendance_check CHECK (
        kind = 'appointment' OR (started_at IS NULL AND wait_until IS NULL));
GRANT UPDATE (started_at, wait_until) ON futuranext.agenda_slots TO fn_app;

-- 2. Serviços extras lançados na comanda (chegou para o corte e fez a barba também). O preço fica
-- gravado no lançamento e entra em agenda_slots.service_price_cents (valor dos serviços do
-- atendimento), que já alimenta o total a receber, a comissão de serviço e os relatórios.
CREATE TABLE futuranext.agenda_slot_services (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL,
    tool_slug text NOT NULL CHECK (tool_slug = 'barbearia'),
    slot_id uuid NOT NULL,
    service_id uuid NOT NULL,
    price_cents integer NOT NULL CHECK (price_cents BETWEEN 0 AND 99999999),
    request_id uuid NOT NULL,
    created_by uuid DEFAULT futuranext.actor(),
    created_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (tenant_id, tool_slug, slot_id)
        REFERENCES futuranext.agenda_slots(tenant_id, tool_slug, id),
    FOREIGN KEY (tenant_id, tool_slug, service_id)
        REFERENCES futuranext.agenda_services(tenant_id, tool_slug, id),
    UNIQUE (tenant_id, tool_slug, request_id)
);
CREATE INDEX agenda_slot_services_slot ON futuranext.agenda_slot_services (tenant_id, tool_slug, slot_id);

ALTER TABLE futuranext.agenda_slot_services ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON futuranext.agenda_slot_services FROM PUBLIC;
GRANT SELECT, INSERT, DELETE ON futuranext.agenda_slot_services TO fn_app;
CREATE POLICY agenda_read ON futuranext.agenda_slot_services FOR SELECT TO fn_app
    USING (futuranext.can_use_tool(tenant_id, tool_slug, false));
CREATE POLICY agenda_operate_insert ON futuranext.agenda_slot_services FOR INSERT TO fn_app
    WITH CHECK (futuranext.can_use_tool(tenant_id, tool_slug, false));
CREATE POLICY agenda_operate_delete ON futuranext.agenda_slot_services FOR DELETE TO fn_app
    USING (futuranext.can_use_tool(tenant_id, tool_slug, false));
CREATE TRIGGER audit_change AFTER INSERT OR UPDATE OR DELETE ON futuranext.agenda_slot_services
    FOR EACH ROW EXECUTE FUNCTION futuranext.audit_change();

-- Soma e desconta o extra no valor dos serviços do atendimento, na mesma transação.
CREATE FUNCTION futuranext.agenda_extra_service_price() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    extra futuranext.agenda_slot_services%ROWTYPE;
    change integer;
BEGIN
    IF TG_OP = 'INSERT' THEN
        extra := NEW;
        change := NEW.price_cents;
    ELSE
        extra := OLD;
        change := -OLD.price_cents;
    END IF;
    UPDATE futuranext.agenda_slots SET service_price_cents = coalesce(service_price_cents, 0) + change
    WHERE tenant_id = extra.tenant_id AND tool_slug = extra.tool_slug AND id = extra.slot_id;
    RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION futuranext.agenda_extra_service_price() FROM PUBLIC;
CREATE TRIGGER agenda_extra_service_price AFTER INSERT OR DELETE ON futuranext.agenda_slot_services
    FOR EACH ROW EXECUTE FUNCTION futuranext.agenda_extra_service_price();
