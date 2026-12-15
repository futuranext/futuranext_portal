-- Clinic Manager: certificado digital e parâmetros próprios (ferramenta clinica) e NFS-e por comanda.

ALTER TABLE futuranext.fiscal_tool_settings DROP CONSTRAINT fiscal_tool_settings_tool_slug_check,
    ADD CONSTRAINT fiscal_tool_settings_tool_slug_check CHECK (tool_slug IN ('nfse', 'nfse-consulta', 'clinica'));
ALTER TABLE futuranext.fiscal_certificates DROP CONSTRAINT fiscal_certificates_tool_slug_check,
    ADD CONSTRAINT fiscal_certificates_tool_slug_check CHECK (tool_slug IN ('nfse', 'nfse-consulta', 'clinica'));

CREATE TABLE clinic_manager.invoices (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES futuranext.organizations(id) ON DELETE CASCADE,
    sale_id uuid NOT NULL,
    environment text NOT NULL CHECK (environment IN ('restrita', 'producao')),
    status text NOT NULL CHECK (status IN ('enviando', 'emitida', 'rejeitada', 'verificar')),
    taker_document text NOT NULL CHECK (taker_document ~ '^([0-9]{11}|[0-9]{14})$'),
    taker_name text NOT NULL CHECK (char_length(taker_name) BETWEEN 1 AND 300),
    amount_cents integer NOT NULL CHECK (amount_cents > 0),
    description text NOT NULL DEFAULT '' CHECK (char_length(description) <= 2000),
    dps_series text NOT NULL CHECK (dps_series ~ '^[0-9]{1,5}$'),
    dps_number bigint NOT NULL CHECK (dps_number >= 1),
    dps_id text NOT NULL,
    nfse_number text,
    access_key text,
    nfse_xml bytea CHECK (octet_length(nfse_xml) <= 1048576),
    message text NOT NULL DEFAULT '' CHECK (char_length(message) <= 2000),
    created_by uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    issued_at timestamptz,
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id),
    FOREIGN KEY (tenant_id, sale_id) REFERENCES clinic_manager.sales (tenant_id, id)
);
-- Uma nota viva por comanda; a rejeitada pode ser refeita.
CREATE UNIQUE INDEX invoices_sale ON clinic_manager.invoices (tenant_id, sale_id) WHERE status <> 'rejeitada';
CREATE UNIQUE INDEX invoices_dps ON clinic_manager.invoices (tenant_id, dps_id);
CREATE INDEX invoices_recent ON clinic_manager.invoices (tenant_id, created_at DESC);

-- Numeração da DPS da clínica, separada da ferramenta Emissor Nacional (use outra série se usar as duas).
CREATE TABLE clinic_manager.invoice_counters (
    tenant_id uuid REFERENCES futuranext.organizations(id) ON DELETE CASCADE,
    series text CHECK (series ~ '^[0-9]{1,5}$'),
    next_number bigint NOT NULL CHECK (next_number BETWEEN 1 AND 999999999999999),
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, series)
);

DO $$
DECLARE relation text;
BEGIN
    FOREACH relation IN ARRAY ARRAY['invoices', 'invoice_counters'] LOOP
        EXECUTE format('ALTER TABLE clinic_manager.%I ENABLE ROW LEVEL SECURITY', relation);
        EXECUTE format('ALTER TABLE clinic_manager.%I FORCE ROW LEVEL SECURITY', relation);
        EXECUTE format('CREATE POLICY owner_operations ON clinic_manager.%I TO %I USING (true) WITH CHECK (true)',
                       relation, current_user);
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
-- A nota traz dados do tomador: fica fora da auditoria genérica, como no Emissor Nacional.
CREATE TRIGGER audit AFTER INSERT OR UPDATE OR DELETE ON clinic_manager.invoice_counters
    FOR EACH ROW EXECUTE FUNCTION clinic_manager.audit();

GRANT SELECT, INSERT ON clinic_manager.invoices, clinic_manager.invoice_counters TO fn_app;
GRANT UPDATE (status, nfse_number, access_key, nfse_xml, message, issued_at, updated_at)
    ON clinic_manager.invoices TO fn_app;
GRANT UPDATE (next_number, updated_at) ON clinic_manager.invoice_counters TO fn_app;

-- O runtime não lê o certificado cifrado; quem atende na clínica o obtém só para emitir a nota.
CREATE FUNCTION clinic_manager.fiscal_certificate(org uuid) RETURNS bytea
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT certificate.sealed_payload FROM futuranext.fiscal_certificates certificate
    WHERE certificate.tenant_id = org AND certificate.tool_slug = 'clinica'
      AND org = futuranext.tenant() AND futuranext.actor() IS NOT NULL
      AND clinic_manager.can_read(org)
$$;
CREATE FUNCTION clinic_manager.fiscal_settings(org uuid) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT settings.settings FROM futuranext.fiscal_tool_settings settings
    WHERE settings.tenant_id = org AND settings.tool_slug = 'clinica' AND clinic_manager.can_read(org)
$$;
REVOKE ALL ON FUNCTION clinic_manager.fiscal_certificate(uuid), clinic_manager.fiscal_settings(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION clinic_manager.fiscal_certificate(uuid), clinic_manager.fiscal_settings(uuid) TO fn_app;
