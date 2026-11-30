-- Etiquetas do WhatsApp Business e envio de documentos pelo serviço WhatsApp.
--
-- * As etiquetas chegam pelos eventos labels.edit e labels.association da Evolution e são
--   sincronizadas pelo worker (findLabels). Ficam por instância; a associação usa o mesmo HMAC
--   de telefone das mensagens (chat_hash), sem gravar o número em claro.
-- * Contas com endereçamento LID (@lid) associam etiquetas ao LID. O vínculo LID -> telefone é
--   aprendido nas mensagens recebidas (remoteJid @lid + remoteJidAlt) em chat_aliases.
-- * Documentos (PDF) de saída ficam cifrados em message_media até o envio e são apagados depois.

ALTER TABLE whatsapp.gateway_events DROP CONSTRAINT gateway_events_type_check;
ALTER TABLE whatsapp.gateway_events ADD CONSTRAINT gateway_events_type_check CHECK (type IN (
    'connection.update', 'messages.upsert', 'messages.update', 'labels.edit', 'labels.association'));

ALTER TABLE whatsapp.messages ADD COLUMN kind text NOT NULL DEFAULT 'text'
    CHECK (kind IN ('text', 'document'));

CREATE TABLE whatsapp.labels (
    tenant_id uuid NOT NULL,
    instance_id uuid NOT NULL,
    label_id text NOT NULL CHECK (label_id ~ '^[0-9A-Za-z_.:-]{1,64}$'),
    name text NOT NULL CHECK (length(name) BETWEEN 1 AND 100),
    color smallint NOT NULL DEFAULT 0 CHECK (color BETWEEN 0 AND 99),
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, instance_id, label_id),
    FOREIGN KEY (tenant_id, instance_id) REFERENCES whatsapp.instances (tenant_id, id) ON DELETE CASCADE
);

-- Sem FK para labels: a associação pode chegar antes da definição da etiqueta.
CREATE TABLE whatsapp.chat_labels (
    tenant_id uuid NOT NULL,
    instance_id uuid NOT NULL,
    chat_hash text NOT NULL CHECK (chat_hash ~ '^[0-9a-f]{64}$'),
    label_id text NOT NULL CHECK (label_id ~ '^[0-9A-Za-z_.:-]{1,64}$'),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, instance_id, chat_hash, label_id),
    FOREIGN KEY (tenant_id, instance_id) REFERENCES whatsapp.instances (tenant_id, id) ON DELETE CASCADE
);
CREATE INDEX chat_labels_by_label ON whatsapp.chat_labels (tenant_id, instance_id, label_id);

CREATE TABLE whatsapp.chat_aliases (
    tenant_id uuid NOT NULL,
    instance_id uuid NOT NULL,
    alias_hash text NOT NULL CHECK (alias_hash ~ '^[0-9a-f]{64}$'),
    phone_hash text NOT NULL CHECK (phone_hash ~ '^[0-9a-f]{64}$'),
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, instance_id, alias_hash),
    FOREIGN KEY (tenant_id, instance_id) REFERENCES whatsapp.instances (tenant_id, id) ON DELETE CASCADE
);
CREATE INDEX chat_aliases_by_phone ON whatsapp.chat_aliases (tenant_id, instance_id, phone_hash);

CREATE TABLE whatsapp.message_media (
    message_id uuid PRIMARY KEY REFERENCES whatsapp.messages (id) ON DELETE CASCADE,
    tenant_id uuid NOT NULL REFERENCES futuranext.organizations (id) ON DELETE CASCADE,
    data text NOT NULL CHECK (length(data) <= 1500000),
    expires_at timestamptz NOT NULL
);
CREATE INDEX message_media_expiry ON whatsapp.message_media (expires_at);

DO $$
DECLARE
    relation text;
BEGIN
    FOREACH relation IN ARRAY ARRAY['labels', 'chat_labels', 'chat_aliases', 'message_media'] LOOP
        EXECUTE format('ALTER TABLE whatsapp.%I ENABLE ROW LEVEL SECURITY', relation);
        EXECUTE format('ALTER TABLE whatsapp.%I FORCE ROW LEVEL SECURITY', relation);
        EXECUTE format('CREATE POLICY owner_operations ON whatsapp.%I TO %I USING (true) WITH CHECK (true)',
                       relation, current_user);
        EXECUTE format('CREATE POLICY api_tenant ON whatsapp.%I TO wa_api '
                       'USING (tenant_id = whatsapp.tenant()) WITH CHECK (tenant_id = whatsapp.tenant())',
                       relation);
        EXECUTE format('CREATE POLICY worker_all ON whatsapp.%I TO wa_worker USING (true) WITH CHECK (true)',
                       relation);
    END LOOP;
END
$$;

REVOKE ALL ON whatsapp.labels, whatsapp.chat_labels, whatsapp.chat_aliases, whatsapp.message_media FROM PUBLIC;
GRANT SELECT ON whatsapp.labels, whatsapp.chat_labels, whatsapp.chat_aliases TO wa_api;
GRANT INSERT ON whatsapp.message_media TO wa_api;
GRANT SELECT, INSERT, UPDATE, DELETE ON whatsapp.labels, whatsapp.chat_labels, whatsapp.chat_aliases TO wa_worker;
GRANT SELECT, DELETE ON whatsapp.message_media TO wa_worker;

DO $$
DECLARE
    api_role text;
BEGIN
    FOREACH api_role IN ARRAY ARRAY['anon', 'authenticated', 'service_role'] LOOP
        IF EXISTS (SELECT FROM pg_roles WHERE rolname = api_role) THEN
            EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA whatsapp FROM %I', api_role);
        END IF;
    END LOOP;
END
$$;
