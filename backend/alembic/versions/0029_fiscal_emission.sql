-- Emissor Nacional (ferramenta nfse): lotes de planilha, notas emitidas, numeração da DPS e titular do certificado.

ALTER TABLE futuranext.fiscal_certificates
    ADD COLUMN holder text CHECK (char_length(holder) <= 300),
    ADD COLUMN holder_cnpj text CHECK (holder_cnpj ~ '^[0-9A-Z]{14}$');

GRANT SELECT (holder, holder_cnpj), UPDATE (holder, holder_cnpj) ON futuranext.fiscal_certificates TO fn_app;

CREATE TABLE futuranext.fiscal_batches (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES futuranext.organizations(id) ON DELETE CASCADE,
    tool_slug text NOT NULL DEFAULT 'nfse' CHECK (tool_slug = 'nfse'),
    file_name text NOT NULL CHECK (char_length(file_name) BETWEEN 1 AND 200),
    layout text NOT NULL CHECK (layout IN ('ccp', 'generico')),
    environment text NOT NULL CHECK (environment IN ('restrita', 'producao')),
    status text NOT NULL DEFAULT 'pronto'
        CHECK (status IN ('pronto', 'emitindo', 'interrompido', 'concluido', 'descartado')),
    message text CHECK (char_length(message) <= 1000),
    skipped_rows integer NOT NULL DEFAULT 0 CHECK (skipped_rows >= 0),
    stop_requested boolean NOT NULL DEFAULT false,
    source_file bytea NOT NULL CHECK (octet_length(source_file) BETWEEN 1 AND 5242880),
    created_by uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    started_at timestamptz,
    heartbeat_at timestamptz,
    finished_at timestamptz
);
CREATE INDEX fiscal_batches_tenant ON futuranext.fiscal_batches (tenant_id, created_at DESC);

CREATE TABLE futuranext.fiscal_emissions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    batch_id uuid NOT NULL REFERENCES futuranext.fiscal_batches(id) ON DELETE CASCADE,
    tenant_id uuid NOT NULL REFERENCES futuranext.organizations(id) ON DELETE CASCADE,
    row_number integer NOT NULL CHECK (row_number >= 2),
    reference text NOT NULL DEFAULT '' CHECK (char_length(reference) <= 100),
    taker_document text NOT NULL DEFAULT '' CHECK (char_length(taker_document) <= 14),
    taker_name text NOT NULL DEFAULT '' CHECK (char_length(taker_name) <= 300),
    student_name text NOT NULL DEFAULT '' CHECK (char_length(student_name) <= 300),
    amount numeric(15, 2),
    due_date date,
    competence date,
    description text NOT NULL DEFAULT '' CHECK (char_length(description) <= 2000),
    nbs text NOT NULL DEFAULT '' CHECK (nbs ~ '^([0-9]{9})?$'),
    cep text NOT NULL DEFAULT '' CHECK (cep ~ '^([0-9]{8})?$'),
    address_number text NOT NULL DEFAULT '' CHECK (char_length(address_number) <= 60),
    fingerprint text NOT NULL,
    status text NOT NULL CHECK (status IN (
        'pendente', 'invalida', 'duplicada', 'enviando', 'emitida', 'rejeitada', 'verificar', 'pulada'
    )),
    message text NOT NULL DEFAULT '' CHECK (char_length(message) <= 2000),
    dps_series text,
    dps_number bigint,
    dps_id text,
    nfse_number text,
    access_key text,
    nfse_xml bytea CHECK (octet_length(nfse_xml) <= 1048576),
    issued_at timestamptz,
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (batch_id, row_number)
);
CREATE UNIQUE INDEX fiscal_emissions_dps ON futuranext.fiscal_emissions (tenant_id, dps_id) WHERE dps_id IS NOT NULL;
CREATE INDEX fiscal_emissions_batch ON futuranext.fiscal_emissions (batch_id, row_number);
CREATE INDEX fiscal_emissions_issued ON futuranext.fiscal_emissions (tenant_id, issued_at DESC) WHERE status = 'emitida';
CREATE INDEX fiscal_emissions_fingerprint ON futuranext.fiscal_emissions (tenant_id, fingerprint) WHERE status = 'emitida';

CREATE TABLE futuranext.fiscal_dps_counters (
    tenant_id uuid REFERENCES futuranext.organizations(id) ON DELETE CASCADE,
    series text CHECK (series ~ '^[0-9]{1,5}$'),
    next_number bigint NOT NULL CHECK (next_number BETWEEN 1 AND 999999999999999),
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, series)
);

ALTER TABLE futuranext.fiscal_batches ENABLE ROW LEVEL SECURITY;
ALTER TABLE futuranext.fiscal_batches FORCE ROW LEVEL SECURITY;
ALTER TABLE futuranext.fiscal_emissions ENABLE ROW LEVEL SECURITY;
ALTER TABLE futuranext.fiscal_emissions FORCE ROW LEVEL SECURITY;
ALTER TABLE futuranext.fiscal_dps_counters ENABLE ROW LEVEL SECURITY;
ALTER TABLE futuranext.fiscal_dps_counters FORCE ROW LEVEL SECURITY;

DO $$
DECLARE relation text;
BEGIN
    FOREACH relation IN ARRAY ARRAY['fiscal_batches', 'fiscal_emissions', 'fiscal_dps_counters'] LOOP
        EXECUTE format(
            'CREATE POLICY owner_operations ON futuranext.%I TO %I USING (true) WITH CHECK (true)',
            relation, current_user
        );
        EXECUTE format(
            'CREATE POLICY fiscal_read ON futuranext.%I FOR SELECT TO fn_app
             USING (futuranext.can_use_tool(tenant_id, ''nfse'', false))', relation
        );
        EXECUTE format(
            'CREATE POLICY fiscal_insert ON futuranext.%I FOR INSERT TO fn_app
             WITH CHECK (futuranext.can_use_tool(tenant_id, ''nfse'', true))', relation
        );
        EXECUTE format(
            'CREATE POLICY fiscal_update ON futuranext.%I FOR UPDATE TO fn_app
             USING (futuranext.can_use_tool(tenant_id, ''nfse'', true))
             WITH CHECK (futuranext.can_use_tool(tenant_id, ''nfse'', true))', relation
        );
    END LOOP;
    -- Só lotes e numeração entram na auditoria: as linhas das notas carregam dados do tomador.
    FOREACH relation IN ARRAY ARRAY['fiscal_batches', 'fiscal_dps_counters'] LOOP
        EXECUTE format(
            'CREATE TRIGGER audit_change AFTER INSERT OR UPDATE OR DELETE ON futuranext.%I
             FOR EACH ROW EXECUTE FUNCTION futuranext.audit_change()', relation
        );
    END LOOP;
END
$$;

-- Uma linha sempre pertence à mesma empresa do lote.
CREATE FUNCTION futuranext.fiscal_emission_tenant() RETURNS trigger
LANGUAGE plpgsql SET search_path = '' AS $$
BEGIN
    IF NOT EXISTS (SELECT FROM futuranext.fiscal_batches batch
                   WHERE batch.id = NEW.batch_id AND batch.tenant_id = NEW.tenant_id) THEN
        RAISE EXCEPTION 'linha fora da empresa do lote' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER emission_tenant BEFORE INSERT OR UPDATE OF batch_id, tenant_id ON futuranext.fiscal_emissions
    FOR EACH ROW EXECUTE FUNCTION futuranext.fiscal_emission_tenant();

-- O runtime não lê o certificado cifrado. Para emitir, um administrador da ferramenta o obtém por
-- esta função, que confere a empresa da sessão e o papel de administrador.
CREATE FUNCTION futuranext.fiscal_certificate_for_emission(org uuid) RETURNS bytea
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT certificate.sealed_payload FROM futuranext.fiscal_certificates certificate
    WHERE certificate.tenant_id = org AND certificate.tool_slug = 'nfse'
      AND org = futuranext.tenant() AND futuranext.actor() IS NOT NULL
      AND futuranext.can_use_tool(org, 'nfse', true)
$$;

REVOKE ALL ON futuranext.fiscal_batches, futuranext.fiscal_emissions, futuranext.fiscal_dps_counters FROM PUBLIC;
REVOKE ALL ON FUNCTION futuranext.fiscal_certificate_for_emission(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION futuranext.fiscal_emission_tenant() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION futuranext.fiscal_certificate_for_emission(uuid) TO fn_app;
GRANT SELECT, INSERT ON futuranext.fiscal_batches, futuranext.fiscal_emissions, futuranext.fiscal_dps_counters TO fn_app;
GRANT UPDATE (status, message, stop_requested, started_at, heartbeat_at, finished_at)
    ON futuranext.fiscal_batches TO fn_app;
GRANT UPDATE (status, message, dps_series, dps_number, dps_id, nfse_number, access_key, nfse_xml, issued_at,
              competence, description, updated_at)
    ON futuranext.fiscal_emissions TO fn_app;
GRANT UPDATE (next_number, updated_at) ON futuranext.fiscal_dps_counters TO fn_app;
