-- Clinic Manager (fase 3): comanda (vendas), pagamentos com taxas, despesas, estoque com lotes.
--
-- * Recepção (qualquer usuário com a ferramenta) abre, lança e fecha comandas e registra consumo
--   de produtos nos atendimentos. Taxas das formas de pagamento, despesas, entradas e ajustes de
--   estoque são do administrador.
-- * Movimentos de estoque são imutáveis; o saldo de cada lote é mantido pela API na mesma
--   transação, e o banco impede saldo negativo.
-- * Valores das comandas fechadas não mudam: itens e pagamentos só entram com a comanda aberta.

SET LOCAL search_path = pg_catalog, extensions, public;

CREATE TABLE clinic_manager.payment_fees (
    tenant_id uuid NOT NULL REFERENCES futuranext.organizations (id) ON DELETE CASCADE,
    method text NOT NULL CHECK (method IN ('dinheiro', 'pix', 'debito', 'credito', 'credito_parcelado', 'outro')),
    fee_bp integer NOT NULL DEFAULT 0 CHECK (fee_bp BETWEEN 0 AND 3000),
    PRIMARY KEY (tenant_id, method)
);

CREATE TABLE clinic_manager.products (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES futuranext.organizations (id) ON DELETE CASCADE,
    name text NOT NULL CHECK (length(btrim(name)) BETWEEN 2 AND 120),
    usage text NOT NULL DEFAULT 'both' CHECK (usage IN ('use', 'sale', 'both')),
    unit text NOT NULL DEFAULT 'un' CHECK (unit IN ('un', 'ml', 'g', 'cx', 'fr')),
    sale_price_cents integer NOT NULL DEFAULT 0 CHECK (sale_price_cents BETWEEN 0 AND 99999999),
    min_stock integer NOT NULL DEFAULT 0 CHECK (min_stock BETWEEN 0 AND 1000000),
    commission_bp integer NOT NULL DEFAULT 0 CHECK (commission_bp BETWEEN 0 AND 10000),
    active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id)
);

CREATE TABLE clinic_manager.stock_lots (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL,
    product_id uuid NOT NULL,
    lot_code text NOT NULL DEFAULT '' CHECK (length(lot_code) <= 60),
    expires_on date,
    unit_cost_cents integer NOT NULL DEFAULT 0 CHECK (unit_cost_cents BETWEEN 0 AND 99999999),
    quantity integer NOT NULL CHECK (quantity >= 0),
    received_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id),
    FOREIGN KEY (tenant_id, product_id) REFERENCES clinic_manager.products (tenant_id, id)
);
CREATE INDEX stock_lots_product ON clinic_manager.stock_lots (tenant_id, product_id, expires_on NULLS LAST);

CREATE TABLE clinic_manager.sales (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL,
    client_id uuid,
    appointment_id uuid,
    status text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed', 'cancelled')),
    discount_cents integer NOT NULL DEFAULT 0 CHECK (discount_cents BETWEEN 0 AND 999999999),
    notes text NOT NULL DEFAULT '' CHECK (length(notes) <= 500),
    created_by uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    closed_at timestamptz,
    closed_by uuid,
    UNIQUE (tenant_id, id),
    FOREIGN KEY (tenant_id, client_id) REFERENCES clinic_manager.clients (tenant_id, id),
    FOREIGN KEY (tenant_id, appointment_id) REFERENCES clinic_manager.appointments (tenant_id, id),
    CHECK ((status = 'closed') = (closed_at IS NOT NULL) OR status = 'cancelled')
);
-- Uma comanda ativa por atendimento.
CREATE UNIQUE INDEX sales_appointment ON clinic_manager.sales (tenant_id, appointment_id)
    WHERE appointment_id IS NOT NULL AND status <> 'cancelled';
CREATE INDEX sales_closed ON clinic_manager.sales (tenant_id, closed_at) WHERE status = 'closed';

CREATE TABLE clinic_manager.sale_items (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL,
    sale_id uuid NOT NULL,
    kind text NOT NULL CHECK (kind IN ('procedure', 'product', 'package')),
    procedure_id uuid,
    product_id uuid,
    package_id uuid,
    professional_id uuid,
    description text NOT NULL CHECK (length(btrim(description)) BETWEEN 1 AND 160),
    quantity integer NOT NULL CHECK (quantity BETWEEN 1 AND 1000),
    unit_price_cents integer NOT NULL CHECK (unit_price_cents BETWEEN 0 AND 999999999),
    commission_bp integer NOT NULL DEFAULT 0 CHECK (commission_bp BETWEEN 0 AND 10000),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id),
    FOREIGN KEY (tenant_id, sale_id) REFERENCES clinic_manager.sales (tenant_id, id) ON DELETE CASCADE,
    FOREIGN KEY (tenant_id, procedure_id) REFERENCES clinic_manager.procedures (tenant_id, id),
    FOREIGN KEY (tenant_id, product_id) REFERENCES clinic_manager.products (tenant_id, id),
    FOREIGN KEY (tenant_id, package_id) REFERENCES clinic_manager.packages (tenant_id, id),
    FOREIGN KEY (tenant_id, professional_id) REFERENCES clinic_manager.professionals (tenant_id, id),
    CHECK ((kind = 'procedure') = (procedure_id IS NOT NULL) AND (kind = 'product') = (product_id IS NOT NULL)
           AND (kind = 'package') = (package_id IS NOT NULL))
);
CREATE INDEX sale_items_sale ON clinic_manager.sale_items (tenant_id, sale_id);
-- Um pacote é cobrado uma vez (em comanda não cancelada: conferido pela API).
CREATE INDEX sale_items_package ON clinic_manager.sale_items (tenant_id, package_id) WHERE package_id IS NOT NULL;

CREATE TABLE clinic_manager.sale_payments (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL,
    sale_id uuid NOT NULL,
    method text NOT NULL CHECK (method IN ('dinheiro', 'pix', 'debito', 'credito', 'credito_parcelado', 'outro')),
    installments integer NOT NULL DEFAULT 1 CHECK (installments BETWEEN 1 AND 24),
    amount_cents integer NOT NULL CHECK (amount_cents BETWEEN 1 AND 999999999),
    fee_bp integer NOT NULL DEFAULT 0 CHECK (fee_bp BETWEEN 0 AND 3000),
    created_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (tenant_id, sale_id) REFERENCES clinic_manager.sales (tenant_id, id) ON DELETE CASCADE,
    CHECK (method IN ('credito', 'credito_parcelado') OR installments = 1)
);
CREATE INDEX sale_payments_sale ON clinic_manager.sale_payments (tenant_id, sale_id);

CREATE TABLE clinic_manager.stock_movements (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL,
    product_id uuid NOT NULL,
    lot_id uuid,
    kind text NOT NULL CHECK (kind IN ('entry', 'use', 'sale', 'adjust', 'loss')),
    quantity integer NOT NULL CHECK (quantity <> 0 AND quantity BETWEEN -1000000 AND 1000000),
    appointment_id uuid,
    sale_id uuid,
    reason text NOT NULL DEFAULT '' CHECK (length(reason) <= 200),
    actor_id uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (tenant_id, product_id) REFERENCES clinic_manager.products (tenant_id, id),
    FOREIGN KEY (tenant_id, lot_id) REFERENCES clinic_manager.stock_lots (tenant_id, id),
    FOREIGN KEY (tenant_id, appointment_id) REFERENCES clinic_manager.appointments (tenant_id, id),
    FOREIGN KEY (tenant_id, sale_id) REFERENCES clinic_manager.sales (tenant_id, id),
    CHECK ((kind = 'entry') = (quantity > 0) OR kind = 'adjust')
);
CREATE INDEX stock_movements_recent ON clinic_manager.stock_movements (tenant_id, created_at DESC);

CREATE TABLE clinic_manager.expenses (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES futuranext.organizations (id) ON DELETE CASCADE,
    category text NOT NULL CHECK (category IN ('aluguel', 'pessoal', 'produtos', 'equipamentos', 'marketing',
        'impostos', 'servicos', 'outros')),
    description text NOT NULL CHECK (length(btrim(description)) BETWEEN 2 AND 160),
    supplier text NOT NULL DEFAULT '' CHECK (length(supplier) <= 120),
    amount_cents integer NOT NULL CHECK (amount_cents BETWEEN 1 AND 999999999),
    due_on date NOT NULL,
    paid_on date,
    cancelled boolean NOT NULL DEFAULT false,
    created_by uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id)
);
CREATE INDEX expenses_due ON clinic_manager.expenses (tenant_id, due_on);

DO $$
DECLARE
    relation text;
BEGIN
    FOREACH relation IN ARRAY ARRAY['payment_fees', 'products', 'stock_lots', 'sales', 'sale_items', 'sale_payments',
                                    'stock_movements', 'expenses'] LOOP
        EXECUTE format('ALTER TABLE clinic_manager.%I ENABLE ROW LEVEL SECURITY', relation);
        EXECUTE format('ALTER TABLE clinic_manager.%I FORCE ROW LEVEL SECURITY', relation);
        EXECUTE format('CREATE POLICY owner_operations ON clinic_manager.%I TO %I USING (true) WITH CHECK (true)',
                       relation, current_user);
        EXECUTE format('CREATE TRIGGER audit AFTER INSERT OR UPDATE OR DELETE ON clinic_manager.%I
                        FOR EACH ROW EXECUTE FUNCTION clinic_manager.audit()', relation);
    END LOOP;
    -- Leitura e operação pela equipe: produtos (para vender), lotes, comandas e consumo.
    FOREACH relation IN ARRAY ARRAY['payment_fees', 'products', 'stock_lots', 'sales', 'sale_items', 'sale_payments',
                                    'stock_movements'] LOOP
        EXECUTE format('CREATE POLICY clinic_read ON clinic_manager.%I FOR SELECT TO fn_app
                        USING (clinic_manager.can_read(tenant_id))', relation);
    END LOOP;
    FOREACH relation IN ARRAY ARRAY['sales', 'sale_items', 'sale_payments', 'stock_movements'] LOOP
        EXECUTE format('CREATE POLICY clinic_staff_insert ON clinic_manager.%I FOR INSERT TO fn_app
                        WITH CHECK (clinic_manager.can_read(tenant_id))', relation);
    END LOOP;
    -- Cadastros e financeiro do administrador.
    FOREACH relation IN ARRAY ARRAY['payment_fees', 'products', 'stock_lots', 'expenses'] LOOP
        EXECUTE format('CREATE POLICY clinic_admin_insert ON clinic_manager.%I FOR INSERT TO fn_app
                        WITH CHECK (clinic_manager.can_admin(tenant_id))', relation);
        EXECUTE format('CREATE POLICY clinic_admin_update ON clinic_manager.%I FOR UPDATE TO fn_app
                        USING (clinic_manager.can_admin(tenant_id)) WITH CHECK (clinic_manager.can_admin(tenant_id))',
                       relation);
    END LOOP;
END
$$;

CREATE POLICY clinic_admin_read ON clinic_manager.expenses FOR SELECT TO fn_app
    USING (clinic_manager.can_admin(tenant_id));
CREATE POLICY clinic_staff_update ON clinic_manager.sales FOR UPDATE TO fn_app
    USING (clinic_manager.can_read(tenant_id)) WITH CHECK (clinic_manager.can_read(tenant_id));
CREATE POLICY clinic_staff_delete ON clinic_manager.sale_items FOR DELETE TO fn_app
    USING (clinic_manager.can_read(tenant_id));
CREATE POLICY clinic_staff_delete ON clinic_manager.sale_payments FOR DELETE TO fn_app
    USING (clinic_manager.can_read(tenant_id));

-- Baixa de estoque pela recepção (venda e consumo): só a quantidade do lote muda, sem ficar negativa.
CREATE FUNCTION clinic_manager.take_from_lot(org uuid, lot uuid, amount integer) RETURNS boolean
LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = '' AS $$
    UPDATE clinic_manager.stock_lots SET quantity = quantity - amount
    WHERE tenant_id = org AND id = lot AND amount > 0 AND quantity >= amount
      AND clinic_manager.can_read(org)
    RETURNING true
$$;

REVOKE ALL ON ALL TABLES IN SCHEMA clinic_manager FROM PUBLIC;
REVOKE ALL ON FUNCTION clinic_manager.take_from_lot(uuid, uuid, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION clinic_manager.take_from_lot(uuid, uuid, integer) TO fn_app;
GRANT SELECT, INSERT ON clinic_manager.payment_fees, clinic_manager.products, clinic_manager.stock_lots,
    clinic_manager.sales, clinic_manager.sale_items, clinic_manager.sale_payments, clinic_manager.stock_movements,
    clinic_manager.expenses TO fn_app;
GRANT UPDATE (fee_bp) ON clinic_manager.payment_fees TO fn_app;
GRANT UPDATE (name, usage, unit, sale_price_cents, min_stock, commission_bp, active) ON clinic_manager.products TO fn_app;
GRANT UPDATE (quantity, lot_code, expires_on) ON clinic_manager.stock_lots TO fn_app;
GRANT UPDATE (status, discount_cents, notes, closed_at, closed_by) ON clinic_manager.sales TO fn_app;
GRANT DELETE ON clinic_manager.sale_items, clinic_manager.sale_payments TO fn_app;
GRANT UPDATE (category, description, supplier, amount_cents, due_on, paid_on, cancelled) ON clinic_manager.expenses TO fn_app;

DO $$
DECLARE
    api_role text;
BEGIN
    FOREACH api_role IN ARRAY ARRAY['anon', 'authenticated', 'service_role'] LOOP
        IF EXISTS (SELECT FROM pg_roles WHERE rolname = api_role) THEN
            EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA clinic_manager FROM %I', api_role);
            EXECUTE format('REVOKE ALL ON ALL FUNCTIONS IN SCHEMA clinic_manager FROM %I', api_role);
        END IF;
    END LOOP;
END
$$;
