-- Clinic Manager: clube de assinatura, vale-presente, fidelidade (cashback), campanhas segmentadas pelo
-- WhatsApp e junção de cadastros duplicados (itens 4 a 8 avaliados no Avec, 15/12/2026).
SET LOCAL search_path = pg_catalog, extensions, public;

-- --- Fidelidade: cashback em saldo do cliente ----------------------------------------------------
ALTER TABLE clinic_manager.settings
    ADD COLUMN cashback_bp integer NOT NULL DEFAULT 0 CHECK (cashback_bp BETWEEN 0 AND 5000),
    ADD COLUMN cashback_min_cents integer NOT NULL DEFAULT 0 CHECK (cashback_min_cents BETWEEN 0 AND 99999999);

ALTER TABLE clinic_manager.client_credits DROP CONSTRAINT client_credits_kind_check;
ALTER TABLE clinic_manager.client_credits DROP CONSTRAINT client_credits_check;
ALTER TABLE clinic_manager.client_credits ADD CONSTRAINT client_credits_kind_check
    CHECK (kind IN ('importacao', 'ajuste', 'comanda', 'cashback'));
ALTER TABLE clinic_manager.client_credits ADD CONSTRAINT client_credits_check
    CHECK ((kind IN ('comanda', 'cashback')) = (sale_id IS NOT NULL));
DROP INDEX clinic_manager.client_credits_sale;
CREATE UNIQUE INDEX client_credits_sale ON clinic_manager.client_credits (tenant_id, sale_id, kind) WHERE sale_id IS NOT NULL;
DROP POLICY clinic_insert ON clinic_manager.client_credits;
CREATE POLICY clinic_insert ON clinic_manager.client_credits FOR INSERT TO fn_app
    WITH CHECK ((clinic_manager.can_admin(tenant_id) AND kind IN ('importacao', 'ajuste'))
                OR (kind = 'comanda' AND amount_cents < 0 AND clinic_manager.can_read(tenant_id))
                OR (kind = 'cashback' AND amount_cents > 0 AND clinic_manager.can_read(tenant_id)));

-- --- Clube de assinatura -------------------------------------------------------------------------
CREATE TABLE clinic_manager.subscription_plans (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES futuranext.organizations (id) ON DELETE CASCADE,
    name text NOT NULL CHECK (length(btrim(name)) BETWEEN 2 AND 100),
    description text NOT NULL DEFAULT '' CHECK (length(description) <= 500),
    price_cents integer NOT NULL CHECK (price_cents BETWEEN 1 AND 99999999),
    active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id)
);

CREATE TABLE clinic_manager.subscription_plan_items (
    tenant_id uuid NOT NULL,
    plan_id uuid NOT NULL,
    procedure_id uuid NOT NULL,
    sessions integer NOT NULL CHECK (sessions BETWEEN 1 AND 60),
    PRIMARY KEY (tenant_id, plan_id, procedure_id),
    FOREIGN KEY (tenant_id, plan_id) REFERENCES clinic_manager.subscription_plans (tenant_id, id) ON DELETE CASCADE,
    FOREIGN KEY (tenant_id, procedure_id) REFERENCES clinic_manager.procedures (tenant_id, id)
);

CREATE TABLE clinic_manager.client_subscriptions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL,
    client_id uuid NOT NULL,
    plan_id uuid NOT NULL,
    started_on date NOT NULL,
    status text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'paused', 'cancelled')),
    notes text NOT NULL DEFAULT '' CHECK (length(notes) <= 300),
    created_by uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id),
    FOREIGN KEY (tenant_id, client_id) REFERENCES clinic_manager.clients (tenant_id, id),
    FOREIGN KEY (tenant_id, plan_id) REFERENCES clinic_manager.subscription_plans (tenant_id, id)
);
CREATE INDEX client_subscriptions_client ON clinic_manager.client_subscriptions (tenant_id, client_id);

-- --- Vale-presente -------------------------------------------------------------------------------
CREATE TABLE clinic_manager.gift_cards (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL,
    code text NOT NULL CHECK (code ~ '^[A-Z0-9]{8}$'),
    amount_cents integer NOT NULL CHECK (amount_cents BETWEEN 100 AND 99999999),
    buyer_client_id uuid,
    recipient_name text NOT NULL DEFAULT '' CHECK (length(recipient_name) <= 120),
    expires_on date,
    sale_id uuid NOT NULL,
    status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'active', 'cancelled')),
    created_by uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id),
    UNIQUE (tenant_id, code),
    FOREIGN KEY (tenant_id, buyer_client_id) REFERENCES clinic_manager.clients (tenant_id, id),
    FOREIGN KEY (tenant_id, sale_id) REFERENCES clinic_manager.sales (tenant_id, id)
);

-- --- Comanda: itens de mensalidade e de vale-presente; pagamento com vale ---------------------------
ALTER TABLE clinic_manager.sale_items
    ADD COLUMN subscription_id uuid,
    ADD COLUMN cycle_start date CHECK (cycle_start IS NULL OR extract(day FROM cycle_start) = 1),
    ADD COLUMN gift_card_id uuid;
ALTER TABLE clinic_manager.sale_items ADD CONSTRAINT sale_items_subscription
    FOREIGN KEY (tenant_id, subscription_id) REFERENCES clinic_manager.client_subscriptions (tenant_id, id);
ALTER TABLE clinic_manager.sale_items ADD CONSTRAINT sale_items_gift_card
    FOREIGN KEY (tenant_id, gift_card_id) REFERENCES clinic_manager.gift_cards (tenant_id, id);
ALTER TABLE clinic_manager.sale_items DROP CONSTRAINT sale_items_kind_check;
ALTER TABLE clinic_manager.sale_items DROP CONSTRAINT sale_items_check;
ALTER TABLE clinic_manager.sale_items ADD CONSTRAINT sale_items_kind_check
    CHECK (kind IN ('procedure', 'product', 'package', 'subscription', 'gift_card'));
ALTER TABLE clinic_manager.sale_items ADD CONSTRAINT sale_items_check CHECK (
    (kind = 'procedure') = (procedure_id IS NOT NULL) AND (kind = 'product') = (product_id IS NOT NULL)
    AND (kind = 'package') = (package_id IS NOT NULL)
    AND (kind = 'subscription') = (subscription_id IS NOT NULL AND cycle_start IS NOT NULL)
    AND (kind = 'gift_card') = (gift_card_id IS NOT NULL)
    AND (kind NOT IN ('subscription', 'gift_card') OR quantity = 1)
);
CREATE INDEX sale_items_subscription ON clinic_manager.sale_items (tenant_id, subscription_id, cycle_start)
    WHERE subscription_id IS NOT NULL;
CREATE UNIQUE INDEX sale_items_gift_card ON clinic_manager.sale_items (tenant_id, gift_card_id) WHERE gift_card_id IS NOT NULL;

ALTER TABLE clinic_manager.sale_payments ADD COLUMN gift_card_id uuid;
ALTER TABLE clinic_manager.sale_payments ADD CONSTRAINT sale_payments_gift_card
    FOREIGN KEY (tenant_id, gift_card_id) REFERENCES clinic_manager.gift_cards (tenant_id, id);
ALTER TABLE clinic_manager.sale_payments DROP CONSTRAINT sale_payments_method_check;
ALTER TABLE clinic_manager.sale_payments ADD CONSTRAINT sale_payments_method_check
    CHECK (method IN ('dinheiro', 'pix', 'debito', 'credito', 'credito_parcelado', 'outro', 'saldo_cliente',
                      'vale_presente'));
ALTER TABLE clinic_manager.sale_payments ADD CONSTRAINT sale_payments_gift_card_check
    CHECK ((method = 'vale_presente') = (gift_card_id IS NOT NULL));

-- Sessões da mensalidade: pacote do mês, ligado à assinatura (vence no fim do mês pago).
ALTER TABLE clinic_manager.packages ADD COLUMN subscription_id uuid;
ALTER TABLE clinic_manager.packages ADD CONSTRAINT packages_subscription
    FOREIGN KEY (tenant_id, subscription_id) REFERENCES clinic_manager.client_subscriptions (tenant_id, id);
DROP INDEX clinic_manager.packages_sale_item;
CREATE UNIQUE INDEX packages_sale_item ON clinic_manager.packages (tenant_id, sale_id, procedure_id)
    WHERE sale_id IS NOT NULL AND subscription_id IS NULL;
CREATE UNIQUE INDEX packages_subscription_cycle ON clinic_manager.packages (tenant_id, subscription_id, procedure_id, expires_on)
    WHERE subscription_id IS NOT NULL;

-- --- Campanhas pelo WhatsApp --------------------------------------------------------------------
CREATE TABLE clinic_manager.campaigns (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES futuranext.organizations (id) ON DELETE CASCADE,
    name text NOT NULL CHECK (length(btrim(name)) BETWEEN 2 AND 100),
    message text NOT NULL CHECK (length(btrim(message)) BETWEEN 5 AND 700),
    filters jsonb NOT NULL CHECK (jsonb_typeof(filters) = 'object' AND pg_column_size(filters) <= 4096),
    status text NOT NULL DEFAULT 'sending' CHECK (status IN ('sending', 'done', 'cancelled')),
    created_by uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id)
);

CREATE TABLE clinic_manager.campaign_recipients (
    tenant_id uuid NOT NULL,
    campaign_id uuid NOT NULL,
    client_id uuid NOT NULL,
    status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'sent', 'failed', 'skipped')),
    sent_at timestamptz,
    PRIMARY KEY (tenant_id, campaign_id, client_id),
    FOREIGN KEY (tenant_id, campaign_id) REFERENCES clinic_manager.campaigns (tenant_id, id) ON DELETE CASCADE,
    FOREIGN KEY (tenant_id, client_id) REFERENCES clinic_manager.clients (tenant_id, id)
);
CREATE INDEX campaign_recipients_pending ON clinic_manager.campaign_recipients (tenant_id, campaign_id)
    WHERE status = 'pending';

-- --- RLS e permissões ---------------------------------------------------------------------------
DO $$
DECLARE relation text;
BEGIN
    FOREACH relation IN ARRAY ARRAY['subscription_plans', 'subscription_plan_items', 'client_subscriptions',
                                    'gift_cards', 'campaigns', 'campaign_recipients'] LOOP
        EXECUTE format('ALTER TABLE clinic_manager.%I ENABLE ROW LEVEL SECURITY', relation);
        EXECUTE format('ALTER TABLE clinic_manager.%I FORCE ROW LEVEL SECURITY', relation);
        EXECUTE format('CREATE POLICY owner_operations ON clinic_manager.%I TO %I USING (true) WITH CHECK (true)',
                       relation, current_user);
        EXECUTE format('CREATE POLICY clinic_read ON clinic_manager.%I FOR SELECT TO fn_app
                        USING (clinic_manager.can_read(tenant_id))', relation);
        EXECUTE format('CREATE TRIGGER audit AFTER INSERT OR UPDATE OR DELETE ON clinic_manager.%I
                        FOR EACH ROW EXECUTE FUNCTION clinic_manager.audit()', relation);
    END LOOP;
    -- Cadastro de planos e campanhas: administrador.
    FOREACH relation IN ARRAY ARRAY['subscription_plans', 'subscription_plan_items', 'campaigns', 'campaign_recipients'] LOOP
        EXECUTE format('CREATE POLICY clinic_admin_insert ON clinic_manager.%I FOR INSERT TO fn_app
                        WITH CHECK (clinic_manager.can_admin(tenant_id))', relation);
        EXECUTE format('CREATE POLICY clinic_admin_update ON clinic_manager.%I FOR UPDATE TO fn_app
                        USING (clinic_manager.can_admin(tenant_id)) WITH CHECK (clinic_manager.can_admin(tenant_id))',
                       relation);
    END LOOP;
    -- Assinaturas dos clientes e vales: a recepção vende e acompanha.
    FOREACH relation IN ARRAY ARRAY['client_subscriptions', 'gift_cards'] LOOP
        EXECUTE format('CREATE POLICY clinic_staff_insert ON clinic_manager.%I FOR INSERT TO fn_app
                        WITH CHECK (clinic_manager.can_read(tenant_id))', relation);
        EXECUTE format('CREATE POLICY clinic_staff_update ON clinic_manager.%I FOR UPDATE TO fn_app
                        USING (clinic_manager.can_read(tenant_id)) WITH CHECK (clinic_manager.can_read(tenant_id))',
                       relation);
    END LOOP;
END
$$;
CREATE POLICY clinic_admin_delete ON clinic_manager.subscription_plan_items FOR DELETE TO fn_app
    USING (clinic_manager.can_admin(tenant_id));
CREATE POLICY clinic_staff_delete ON clinic_manager.gift_cards FOR DELETE TO fn_app
    USING (clinic_manager.can_read(tenant_id) AND status = 'pending');
-- O atendente do WhatsApp (contexto do bot) envia as campanhas.
CREATE POLICY bot_read ON clinic_manager.campaigns FOR SELECT TO fn_app USING (clinic_manager.bot_scope(tenant_id));
CREATE POLICY bot_update ON clinic_manager.campaigns FOR UPDATE TO fn_app
    USING (clinic_manager.bot_scope(tenant_id)) WITH CHECK (clinic_manager.bot_scope(tenant_id));
CREATE POLICY bot_read ON clinic_manager.campaign_recipients FOR SELECT TO fn_app
    USING (clinic_manager.bot_scope(tenant_id));
CREATE POLICY bot_update ON clinic_manager.campaign_recipients FOR UPDATE TO fn_app
    USING (clinic_manager.bot_scope(tenant_id)) WITH CHECK (clinic_manager.bot_scope(tenant_id));

GRANT SELECT, INSERT ON clinic_manager.subscription_plans, clinic_manager.subscription_plan_items,
    clinic_manager.client_subscriptions, clinic_manager.gift_cards, clinic_manager.campaigns,
    clinic_manager.campaign_recipients TO fn_app;
GRANT UPDATE (name, description, price_cents, active) ON clinic_manager.subscription_plans TO fn_app;
GRANT DELETE ON clinic_manager.subscription_plan_items TO fn_app;
GRANT UPDATE (status, notes, updated_at) ON clinic_manager.client_subscriptions TO fn_app;
GRANT UPDATE (status) ON clinic_manager.gift_cards, clinic_manager.campaigns TO fn_app;
GRANT DELETE ON clinic_manager.gift_cards TO fn_app;
GRANT UPDATE (status, sent_at) ON clinic_manager.campaign_recipients TO fn_app;
GRANT UPDATE (cashback_bp, cashback_min_cents) ON clinic_manager.settings TO fn_app;

-- --- Juntar cadastros duplicados -----------------------------------------------------------------
-- Move tudo do cadastro `duplicate` para `keeper` e desativa o duplicado. Só o administrador da clínica.
-- SECURITY DEFINER porque fichas e evoluções do prontuário não aceitam UPDATE pelo aplicativo.
CREATE FUNCTION clinic_manager.merge_clients(org uuid, keeper uuid, duplicate uuid) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    kept clinic_manager.clients%ROWTYPE;
    gone clinic_manager.clients%ROWTYPE;
    moved integer := 0;
    total integer;
    relation text;
BEGIN
    IF NOT clinic_manager.can_admin(org) THEN
        RAISE EXCEPTION 'sem permissão' USING ERRCODE = '42501';
    END IF;
    IF keeper = duplicate THEN
        RAISE EXCEPTION 'cadastros iguais' USING ERRCODE = '22023';
    END IF;
    SELECT * INTO kept FROM clinic_manager.clients WHERE tenant_id = org AND id = keeper FOR UPDATE;
    SELECT * INTO gone FROM clinic_manager.clients WHERE tenant_id = org AND id = duplicate FOR UPDATE;
    IF kept.id IS NULL OR gone.id IS NULL THEN
        RAISE EXCEPTION 'cadastro não encontrado' USING ERRCODE = 'P0002';
    END IF;
    FOREACH relation IN ARRAY ARRAY['appointments', 'anamnesis_forms', 'clinical_notes', 'client_files', 'budgets',
                                    'packages', 'sales', 'client_credits', 'client_subscriptions', 'wa_contacts'] LOOP
        EXECUTE format('UPDATE clinic_manager.%I SET client_id = $1 WHERE tenant_id = $2 AND client_id = $3', relation)
            USING keeper, org, duplicate;
        GET DIAGNOSTICS total = ROW_COUNT;
        moved := moved + total;
    END LOOP;
    UPDATE clinic_manager.gift_cards SET buyer_client_id = keeper WHERE tenant_id = org AND buyer_client_id = duplicate;
    DELETE FROM clinic_manager.campaign_recipients WHERE tenant_id = org AND client_id = duplicate;
    UPDATE clinic_manager.import_links SET local_id = keeper
        WHERE tenant_id = org AND kind = 'client' AND local_id = duplicate;
    -- O duplicado sai antes, para o CPF (único por empresa) poder passar ao cadastro mantido.
    UPDATE clinic_manager.clients SET active = false, cpf = NULL, updated_at = now(),
        notes = left(concat_ws(E'\n', nullif(gone.notes, ''), 'Cadastro juntado a ' || kept.full_name || '.'), 2000)
        WHERE tenant_id = org AND id = duplicate;
    UPDATE clinic_manager.clients SET
        phone = coalesce(kept.phone, gone.phone),
        email = coalesce(nullif(kept.email, ''), gone.email),
        cpf = coalesce(kept.cpf, gone.cpf),
        birth_date = coalesce(kept.birth_date, gone.birth_date),
        social_name = coalesce(nullif(kept.social_name, ''), gone.social_name),
        gender = coalesce(nullif(kept.gender, ''), gone.gender),
        address = coalesce(nullif(kept.address, ''), gone.address),
        referral_source = coalesce(nullif(kept.referral_source, ''), gone.referral_source),
        notes = left(concat_ws(E'\n', nullif(kept.notes, ''), nullif(gone.notes, '')), 2000),
        whatsapp_opt_in = kept.whatsapp_opt_in OR gone.whatsapp_opt_in,
        email_opt_in = kept.email_opt_in OR gone.email_opt_in,
        consent_at = coalesce(kept.consent_at, gone.consent_at),
        active = true, updated_at = now()
        WHERE tenant_id = org AND id = keeper;
    RETURN moved;
END
$$;
REVOKE ALL ON FUNCTION clinic_manager.merge_clients(uuid, uuid, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION clinic_manager.merge_clients(uuid, uuid, uuid) TO fn_app;
