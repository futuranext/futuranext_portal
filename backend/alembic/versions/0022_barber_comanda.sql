-- Barber Manager, fase 1 (docs/BARBER_MANAGER.md, seção 15): comanda do atendimento.
-- Forma de pagamento com a taxa da maquininha, comissão do barbeiro sobre o valor sem a taxa,
-- produtos consumidos com baixa no estoque e aviso de estoque mínimo.
-- Percentuais em pontos-base (4000 = 40%).

-- 1. Comissão por profissional (serviço e produto).
ALTER TABLE futuranext.agenda_professionals
    ADD COLUMN commission_bp integer NOT NULL DEFAULT 0
        CONSTRAINT agenda_professionals_commission_check CHECK (commission_bp BETWEEN 0 AND 10000),
    ADD COLUMN product_commission_bp integer NOT NULL DEFAULT 0
        CONSTRAINT agenda_professionals_product_commission_check CHECK (product_commission_bp BETWEEN 0 AND 10000);
GRANT UPDATE (commission_bp, product_commission_bp) ON futuranext.agenda_professionals TO fn_app;

-- 2. Estoque dos produtos. Os produtos já cadastrados começam sem controle de estoque, para não
-- travar a comanda antes de o administrador informar o saldo; os novos começam com controle.
ALTER TABLE futuranext.agenda_offerings
    ADD COLUMN track_stock boolean NOT NULL DEFAULT false,
    ADD COLUMN stock_quantity integer NOT NULL DEFAULT 0
        CONSTRAINT agenda_offerings_stock_check CHECK (stock_quantity >= 0),
    ADD COLUMN min_stock integer NOT NULL DEFAULT 0
        CONSTRAINT agenda_offerings_min_stock_check CHECK (min_stock BETWEEN 0 AND 1000000),
    ADD CONSTRAINT agenda_offerings_scope_key UNIQUE (tenant_id, tool_slug, id);
ALTER TABLE futuranext.agenda_offerings ALTER COLUMN track_stock SET DEFAULT true;
GRANT UPDATE (track_stock, stock_quantity, min_stock) ON futuranext.agenda_offerings TO fn_app;

-- 3. Taxa de cada forma de pagamento (sem linha = 0%).
CREATE TABLE futuranext.agenda_payment_fees (
    tenant_id uuid NOT NULL REFERENCES futuranext.organizations(id),
    tool_slug text NOT NULL CHECK (tool_slug IN ('barbearia', 'clinica')),
    method text NOT NULL CHECK (method IN ('dinheiro', 'pix', 'debito', 'credito')),
    fee_bp integer NOT NULL CHECK (fee_bp BETWEEN 0 AND 10000),
    PRIMARY KEY (tenant_id, tool_slug, method)
);
ALTER TABLE futuranext.agenda_payment_fees ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON futuranext.agenda_payment_fees FROM PUBLIC;
GRANT SELECT, INSERT ON futuranext.agenda_payment_fees TO fn_app;
GRANT UPDATE (fee_bp) ON futuranext.agenda_payment_fees TO fn_app;
CREATE POLICY agenda_read ON futuranext.agenda_payment_fees FOR SELECT TO fn_app
    USING (futuranext.can_use_tool(tenant_id, tool_slug, false));
CREATE POLICY agenda_create ON futuranext.agenda_payment_fees FOR INSERT TO fn_app
    WITH CHECK (futuranext.can_use_tool(tenant_id, tool_slug, true));
CREATE POLICY agenda_update ON futuranext.agenda_payment_fees FOR UPDATE TO fn_app
    USING (futuranext.can_use_tool(tenant_id, tool_slug, true))
    WITH CHECK (futuranext.can_use_tool(tenant_id, tool_slug, true));
CREATE TRIGGER audit_change AFTER INSERT OR UPDATE ON futuranext.agenda_payment_fees
    FOR EACH ROW EXECUTE FUNCTION futuranext.audit_change();

-- 4. Pagamento do atendimento. Taxa e percentuais ficam gravados no momento do pagamento:
-- mudar o cadastro depois não altera o histórico.
ALTER TABLE futuranext.agenda_slots
    ADD COLUMN payment_method text CHECK (payment_method IN ('dinheiro', 'pix', 'debito', 'credito')),
    ADD COLUMN payment_fee_bp integer CHECK (payment_fee_bp BETWEEN 0 AND 10000),
    ADD COLUMN commission_bp integer CHECK (commission_bp BETWEEN 0 AND 10000),
    ADD COLUMN product_commission_bp integer CHECK (product_commission_bp BETWEEN 0 AND 10000),
    ADD COLUMN paid_at timestamptz,
    ADD CONSTRAINT agenda_slots_payment_check CHECK (
        (payment_method IS NULL AND payment_fee_bp IS NULL AND commission_bp IS NULL
            AND product_commission_bp IS NULL AND paid_at IS NULL)
        OR (payment_method IS NOT NULL AND payment_fee_bp IS NOT NULL AND commission_bp IS NOT NULL
            AND product_commission_bp IS NOT NULL AND paid_at IS NOT NULL
            AND kind = 'appointment' AND status = 'completed')
    ),
    ADD CONSTRAINT agenda_slots_scope_key UNIQUE (tenant_id, tool_slug, id);
GRANT UPDATE (payment_method, payment_fee_bp, commission_bp, product_commission_bp, paid_at)
    ON futuranext.agenda_slots TO fn_app;

-- O barbeiro (usuário da empresa sem papel de administrador) opera a comanda: situação e
-- pagamento do atendimento. Remarcar continua com o administrador (e com o bot).
CREATE POLICY agenda_operate ON futuranext.agenda_slots FOR UPDATE TO fn_app
    USING (futuranext.can_use_tool(tenant_id, tool_slug, false) AND kind = 'appointment')
    WITH CHECK (futuranext.can_use_tool(tenant_id, tool_slug, false) AND kind = 'appointment');

CREATE FUNCTION futuranext.agenda_slot_operator_guard() RETURNS trigger
LANGUAGE plpgsql SET search_path = '' AS $$
BEGIN
    IF current_user = 'fn_app'
        AND (NEW.starts_at, NEW.ends_at) IS DISTINCT FROM (OLD.starts_at, OLD.ends_at)
        AND NOT futuranext.can_use_tool(NEW.tenant_id, NEW.tool_slug, true)
        AND NOT futuranext.bot_scope(NEW.tenant_id, NEW.tool_slug) THEN
        RAISE EXCEPTION 'Somente o administrador remarca atendimentos.' USING ERRCODE = '42501';
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER agenda_slot_operator_guard BEFORE UPDATE ON futuranext.agenda_slots
    FOR EACH ROW EXECUTE FUNCTION futuranext.agenda_slot_operator_guard();

-- 5. Produtos consumidos no atendimento (comanda). O preço fica gravado no lançamento.
CREATE TABLE futuranext.agenda_slot_items (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL,
    tool_slug text NOT NULL,
    slot_id uuid NOT NULL,
    offering_id uuid NOT NULL,
    quantity integer NOT NULL CHECK (quantity BETWEEN 1 AND 999),
    unit_price_cents integer NOT NULL CHECK (unit_price_cents BETWEEN 0 AND 99999999),
    request_id uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (tenant_id, tool_slug, slot_id)
        REFERENCES futuranext.agenda_slots(tenant_id, tool_slug, id),
    FOREIGN KEY (tenant_id, tool_slug, offering_id)
        REFERENCES futuranext.agenda_offerings(tenant_id, tool_slug, id),
    UNIQUE (tenant_id, tool_slug, request_id)
);
CREATE INDEX agenda_slot_items_slot ON futuranext.agenda_slot_items (tenant_id, tool_slug, slot_id);
CREATE INDEX agenda_slot_items_offering ON futuranext.agenda_slot_items (tenant_id, tool_slug, offering_id);

ALTER TABLE futuranext.agenda_slot_items ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON futuranext.agenda_slot_items FROM PUBLIC;
GRANT SELECT, INSERT, DELETE ON futuranext.agenda_slot_items TO fn_app;
CREATE POLICY agenda_read ON futuranext.agenda_slot_items FOR SELECT TO fn_app
    USING (futuranext.can_use_tool(tenant_id, tool_slug, false));
CREATE POLICY agenda_operate_insert ON futuranext.agenda_slot_items FOR INSERT TO fn_app
    WITH CHECK (futuranext.can_use_tool(tenant_id, tool_slug, false));
CREATE POLICY agenda_operate_delete ON futuranext.agenda_slot_items FOR DELETE TO fn_app
    USING (futuranext.can_use_tool(tenant_id, tool_slug, false));
CREATE TRIGGER audit_change AFTER INSERT OR UPDATE OR DELETE ON futuranext.agenda_slot_items
    FOR EACH ROW EXECUTE FUNCTION futuranext.audit_change();

-- Baixa e devolução do estoque na mesma transação do lançamento. Sem saldo, a restrição
-- agenda_offerings_stock_check recusa o lançamento (o barbeiro não altera o produto direto).
CREATE FUNCTION futuranext.agenda_item_stock() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    item futuranext.agenda_slot_items%ROWTYPE;
    change integer;
BEGIN
    IF TG_OP = 'INSERT' THEN
        item := NEW;
        change := -NEW.quantity;
    ELSE
        item := OLD;
        change := OLD.quantity;
    END IF;
    UPDATE futuranext.agenda_offerings SET stock_quantity = stock_quantity + change
    WHERE tenant_id = item.tenant_id AND tool_slug = item.tool_slug AND id = item.offering_id
        AND track_stock;
    RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION futuranext.agenda_item_stock() FROM PUBLIC;
CREATE TRIGGER agenda_item_stock AFTER INSERT OR DELETE ON futuranext.agenda_slot_items
    FOR EACH ROW EXECUTE FUNCTION futuranext.agenda_item_stock();
