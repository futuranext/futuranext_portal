-- Clinic Manager (fase 2): anamnese, prontuário, fotos e documentos, pacotes de sessões e orçamentos.
--
-- Dados de saúde (fichas de anamnese, evolução do prontuário e arquivos do cliente) só são lidos e
-- gravados pelo administrador da clínica ou por usuário do portal ligado a um profissional ativo
-- (clinic_manager.can_clinical). A recepção vê apenas se a anamnese está em dia
-- (clinic_manager.anamnesis_ok), nunca o conteúdo. Fichas e evoluções não podem ser alteradas nem
-- apagadas: uma correção é um novo registro. Arquivos são gravados já cifrados pela API.
-- Nada aqui toca tabelas do Barber Manager.

SET LOCAL search_path = pg_catalog, extensions, public;

ALTER TABLE clinic_manager.professionals ADD COLUMN user_id uuid REFERENCES auth.users (id) ON DELETE SET NULL;
CREATE UNIQUE INDEX professionals_user ON clinic_manager.professionals (tenant_id, user_id) WHERE user_id IS NOT NULL;
GRANT UPDATE (user_id) ON clinic_manager.professionals TO fn_app;

CREATE FUNCTION clinic_manager.can_clinical(org uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT futuranext.can_use_tool(org, 'clinica', true)
        OR (futuranext.can_use_tool(org, 'clinica', false) AND EXISTS (
            SELECT FROM clinic_manager.professionals person
            WHERE person.tenant_id = org AND person.active AND person.user_id = futuranext.actor()
        ))
$$;

-- Modelos de anamnese: perguntas em JSON, versão incrementada a cada alteração.
CREATE TABLE clinic_manager.anamnesis_templates (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES futuranext.organizations (id) ON DELETE CASCADE,
    name text NOT NULL CHECK (length(btrim(name)) BETWEEN 2 AND 120),
    questions jsonb NOT NULL CHECK (jsonb_typeof(questions) = 'array' AND jsonb_array_length(questions) BETWEEN 1 AND 80
        AND pg_column_size(questions) <= 65536),
    version integer NOT NULL DEFAULT 1 CHECK (version >= 1),
    valid_days integer NOT NULL DEFAULT 365 CHECK (valid_days BETWEEN 1 AND 3650),
    active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id)
);

-- Ficha preenchida (imutável). `questions` guarda a cópia das perguntas respondidas.
CREATE TABLE clinic_manager.anamnesis_forms (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL,
    client_id uuid NOT NULL,
    template_id uuid NOT NULL,
    template_version integer NOT NULL,
    questions jsonb NOT NULL CHECK (jsonb_typeof(questions) = 'array' AND pg_column_size(questions) <= 65536),
    answers jsonb NOT NULL CHECK (jsonb_typeof(answers) = 'object' AND pg_column_size(answers) <= 65536),
    alerts text[] NOT NULL DEFAULT '{}' CHECK (cardinality(alerts) <= 80),
    client_acknowledged boolean NOT NULL DEFAULT false,
    valid_until date NOT NULL,
    filled_by uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id),
    FOREIGN KEY (tenant_id, client_id) REFERENCES clinic_manager.clients (tenant_id, id),
    FOREIGN KEY (tenant_id, template_id) REFERENCES clinic_manager.anamnesis_templates (tenant_id, id)
);
CREATE INDEX anamnesis_forms_client ON clinic_manager.anamnesis_forms (tenant_id, client_id, created_at DESC);

-- Evolução do prontuário (imutável).
CREATE TABLE clinic_manager.clinical_notes (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL,
    client_id uuid NOT NULL,
    appointment_id uuid,
    professional_id uuid,
    body text NOT NULL CHECK (length(btrim(body)) BETWEEN 1 AND 10000),
    author_id uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id),
    FOREIGN KEY (tenant_id, client_id) REFERENCES clinic_manager.clients (tenant_id, id),
    FOREIGN KEY (tenant_id, appointment_id) REFERENCES clinic_manager.appointments (tenant_id, id),
    FOREIGN KEY (tenant_id, professional_id) REFERENCES clinic_manager.professionals (tenant_id, id)
);
CREATE INDEX clinical_notes_client ON clinic_manager.clinical_notes (tenant_id, client_id, created_at DESC);

-- Fotos (antes/depois) e documentos (termos, exames, receitas). Conteúdo cifrado (AES-GCM) pela API.
CREATE TABLE clinic_manager.client_files (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL,
    client_id uuid NOT NULL,
    appointment_id uuid,
    kind text NOT NULL CHECK (kind IN ('before', 'after', 'photo', 'consent', 'document')),
    title text NOT NULL CHECK (length(btrim(title)) BETWEEN 1 AND 120),
    content_type text NOT NULL CHECK (content_type IN ('image/jpeg', 'image/png', 'image/webp', 'application/pdf')),
    size_bytes integer NOT NULL CHECK (size_bytes BETWEEN 1 AND 5242880),
    sealed bytea NOT NULL CHECK (octet_length(sealed) <= 5242880 + 64),
    uploaded_by uuid,
    removed_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id),
    FOREIGN KEY (tenant_id, client_id) REFERENCES clinic_manager.clients (tenant_id, id),
    FOREIGN KEY (tenant_id, appointment_id) REFERENCES clinic_manager.appointments (tenant_id, id)
);
CREATE INDEX client_files_client ON clinic_manager.client_files (tenant_id, client_id, created_at DESC);

-- Orçamentos e seus itens (procedimento × sessões).
CREATE TABLE clinic_manager.budgets (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL,
    client_id uuid NOT NULL,
    status text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'approved', 'rejected')),
    valid_until date NOT NULL,
    discount_cents integer NOT NULL DEFAULT 0 CHECK (discount_cents BETWEEN 0 AND 99999999),
    notes text NOT NULL DEFAULT '' CHECK (length(notes) <= 1000),
    created_by uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    decided_at timestamptz,
    UNIQUE (tenant_id, id),
    FOREIGN KEY (tenant_id, client_id) REFERENCES clinic_manager.clients (tenant_id, id)
);
CREATE INDEX budgets_recent ON clinic_manager.budgets (tenant_id, created_at DESC);

CREATE TABLE clinic_manager.budget_items (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL,
    budget_id uuid NOT NULL,
    procedure_id uuid NOT NULL,
    sessions integer NOT NULL CHECK (sessions BETWEEN 1 AND 60),
    unit_price_cents integer NOT NULL CHECK (unit_price_cents BETWEEN 0 AND 99999999),
    FOREIGN KEY (tenant_id, budget_id) REFERENCES clinic_manager.budgets (tenant_id, id) ON DELETE CASCADE,
    FOREIGN KEY (tenant_id, procedure_id) REFERENCES clinic_manager.procedures (tenant_id, id)
);
CREATE INDEX budget_items_budget ON clinic_manager.budget_items (tenant_id, budget_id);

-- Pacote de sessões vendido. O saldo é calculado pelos atendimentos ligados ao pacote.
CREATE TABLE clinic_manager.packages (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL,
    client_id uuid NOT NULL,
    procedure_id uuid NOT NULL,
    budget_id uuid,
    sessions_total integer NOT NULL CHECK (sessions_total BETWEEN 1 AND 60),
    price_cents integer NOT NULL CHECK (price_cents BETWEEN 0 AND 999999999),
    expires_on date,
    status text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'cancelled')),
    notes text NOT NULL DEFAULT '' CHECK (length(notes) <= 500),
    created_by uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id),
    FOREIGN KEY (tenant_id, client_id) REFERENCES clinic_manager.clients (tenant_id, id),
    FOREIGN KEY (tenant_id, procedure_id) REFERENCES clinic_manager.procedures (tenant_id, id),
    FOREIGN KEY (tenant_id, budget_id) REFERENCES clinic_manager.budgets (tenant_id, id)
);
CREATE INDEX packages_client ON clinic_manager.packages (tenant_id, client_id);

ALTER TABLE clinic_manager.appointments ADD COLUMN package_id uuid;
ALTER TABLE clinic_manager.appointments ADD CONSTRAINT appointments_package
    FOREIGN KEY (tenant_id, package_id) REFERENCES clinic_manager.packages (tenant_id, id);
CREATE INDEX appointments_package ON clinic_manager.appointments (tenant_id, package_id) WHERE package_id IS NOT NULL;

-- A recepção precisa saber se a anamnese está em dia, sem ler a ficha.
CREATE FUNCTION clinic_manager.anamnesis_ok(org uuid, client uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT futuranext.can_use_tool(org, 'clinica', false) AND EXISTS (
        SELECT FROM clinic_manager.anamnesis_forms form
        WHERE form.tenant_id = org AND form.client_id = client
          AND form.valid_until >= (now() AT TIME ZONE 'America/Sao_Paulo')::date
    )
$$;

DO $$
DECLARE
    relation text;
BEGIN
    FOREACH relation IN ARRAY ARRAY['anamnesis_templates', 'anamnesis_forms', 'clinical_notes', 'client_files',
                                    'budgets', 'budget_items', 'packages'] LOOP
        EXECUTE format('ALTER TABLE clinic_manager.%I ENABLE ROW LEVEL SECURITY', relation);
        EXECUTE format('ALTER TABLE clinic_manager.%I FORCE ROW LEVEL SECURITY', relation);
        EXECUTE format('CREATE POLICY owner_operations ON clinic_manager.%I TO %I USING (true) WITH CHECK (true)',
                       relation, current_user);
        EXECUTE format('CREATE TRIGGER audit AFTER INSERT OR UPDATE OR DELETE ON clinic_manager.%I
                        FOR EACH ROW EXECUTE FUNCTION clinic_manager.audit()', relation);
    END LOOP;
    -- Saúde: só administrador e profissionais.
    FOREACH relation IN ARRAY ARRAY['anamnesis_forms', 'clinical_notes', 'client_files'] LOOP
        EXECUTE format('CREATE POLICY clinic_clinical_read ON clinic_manager.%I FOR SELECT TO fn_app
                        USING (clinic_manager.can_clinical(tenant_id))', relation);
        EXECUTE format('CREATE POLICY clinic_clinical_insert ON clinic_manager.%I FOR INSERT TO fn_app
                        WITH CHECK (clinic_manager.can_clinical(tenant_id))', relation);
    END LOOP;
    -- Comercial (orçamentos, pacotes): toda a equipe com a ferramenta.
    FOREACH relation IN ARRAY ARRAY['budgets', 'budget_items', 'packages'] LOOP
        EXECUTE format('CREATE POLICY clinic_read ON clinic_manager.%I FOR SELECT TO fn_app
                        USING (clinic_manager.can_read(tenant_id))', relation);
        EXECUTE format('CREATE POLICY clinic_staff_insert ON clinic_manager.%I FOR INSERT TO fn_app
                        WITH CHECK (clinic_manager.can_read(tenant_id))', relation);
        EXECUTE format('CREATE POLICY clinic_staff_update ON clinic_manager.%I FOR UPDATE TO fn_app
                        USING (clinic_manager.can_read(tenant_id)) WITH CHECK (clinic_manager.can_read(tenant_id))',
                       relation);
    END LOOP;
END
$$;

-- Modelos de anamnese: leitura pela equipe clínica e pela recepção (para entregar a ficha), edição pelo admin.
CREATE POLICY clinic_read ON clinic_manager.anamnesis_templates FOR SELECT TO fn_app
    USING (clinic_manager.can_read(tenant_id));
CREATE POLICY clinic_admin_insert ON clinic_manager.anamnesis_templates FOR INSERT TO fn_app
    WITH CHECK (clinic_manager.can_admin(tenant_id));
CREATE POLICY clinic_admin_update ON clinic_manager.anamnesis_templates FOR UPDATE TO fn_app
    USING (clinic_manager.can_admin(tenant_id)) WITH CHECK (clinic_manager.can_admin(tenant_id));
-- Arquivo removido: só marca `removed_at` (o conteúdo é apagado pela API na mesma transação).
CREATE POLICY clinic_clinical_update ON clinic_manager.client_files FOR UPDATE TO fn_app
    USING (clinic_manager.can_clinical(tenant_id)) WITH CHECK (clinic_manager.can_clinical(tenant_id));
CREATE POLICY clinic_staff_delete ON clinic_manager.budget_items FOR DELETE TO fn_app
    USING (clinic_manager.can_read(tenant_id));

REVOKE ALL ON ALL TABLES IN SCHEMA clinic_manager FROM PUBLIC;
REVOKE ALL ON FUNCTION clinic_manager.can_clinical(uuid), clinic_manager.anamnesis_ok(uuid, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION clinic_manager.can_clinical(uuid), clinic_manager.anamnesis_ok(uuid, uuid) TO fn_app;

GRANT SELECT, INSERT ON clinic_manager.anamnesis_templates, clinic_manager.anamnesis_forms,
    clinic_manager.clinical_notes, clinic_manager.client_files, clinic_manager.budgets, clinic_manager.budget_items,
    clinic_manager.packages TO fn_app;
GRANT UPDATE (name, questions, version, valid_days, active, updated_at) ON clinic_manager.anamnesis_templates TO fn_app;
GRANT UPDATE (removed_at, sealed) ON clinic_manager.client_files TO fn_app;
GRANT UPDATE (status, valid_until, discount_cents, notes, decided_at) ON clinic_manager.budgets TO fn_app;
GRANT DELETE ON clinic_manager.budget_items TO fn_app;
GRANT UPDATE (status, expires_on, notes) ON clinic_manager.packages TO fn_app;
GRANT UPDATE (package_id) ON clinic_manager.appointments TO fn_app;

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
