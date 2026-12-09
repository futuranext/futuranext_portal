-- Cotação de Seguros (Equinos): a corretora escolhe se o bot envia o PDF da SwissRe, a cotação no
-- modelo da corretora (template Word preenchido pelo bot) ou os dois.
-- * settings ganha a chave quotation_delivery (opções de envio, IOF e parcelas da Opção 1).
-- * quotation_template guarda o template Word (.docx) editável no portal; um por empresa.

ALTER TABLE cotacao.settings DROP CONSTRAINT settings_key_check;
ALTER TABLE cotacao.settings ADD CONSTRAINT settings_key_check
    CHECK (key IN ('bot_schedule', 'swissre_rules', 'quotation_delivery'));

CREATE TABLE cotacao.quotation_template (
    tenant_id uuid PRIMARY KEY REFERENCES futuranext.organizations (id) ON DELETE CASCADE,
    filename text NOT NULL CHECK (length(filename) BETWEEN 1 AND 200),
    content bytea NOT NULL CHECK (octet_length(content) BETWEEN 1 AND 10485760),
    updated_at timestamptz NOT NULL DEFAULT now(),
    updated_by text CHECK (length(updated_by) <= 320)
);

ALTER TABLE cotacao.quotation_template ENABLE ROW LEVEL SECURITY;
ALTER TABLE cotacao.quotation_template FORCE ROW LEVEL SECURITY;
DO $$
BEGIN
    EXECUTE format('CREATE POLICY owner_operations ON cotacao.quotation_template TO %I '
                   'USING (true) WITH CHECK (true)', current_user);
END
$$;
CREATE POLICY app_tenant ON cotacao.quotation_template TO cotacao_app
    USING (tenant_id = cotacao.tenant()) WITH CHECK (tenant_id = cotacao.tenant());

REVOKE ALL ON cotacao.quotation_template FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON cotacao.quotation_template TO cotacao_app;

DO $$
DECLARE
    api_role text;
BEGIN
    FOREACH api_role IN ARRAY ARRAY['anon', 'authenticated', 'service_role'] LOOP
        IF EXISTS (SELECT FROM pg_roles WHERE rolname = api_role) THEN
            EXECUTE format('REVOKE ALL ON cotacao.quotation_template FROM %I', api_role);
        END IF;
    END LOOP;
END
$$;
