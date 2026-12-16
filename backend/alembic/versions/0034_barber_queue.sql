-- Barber Manager: fila de espera presencial (encaixe na loja) e lista de espera pelo WhatsApp.

CREATE TABLE futuranext.agenda_queue (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES futuranext.organizations(id),
    tool_slug text NOT NULL CHECK (tool_slug = 'barbearia'),
    -- presencial: cliente na loja aguardando o próximo barbeiro livre (um serviço, sempre hoje).
    -- whatsapp: cliente que não achou horário e quer ser avisado quando vagar um.
    channel text NOT NULL CHECK (channel IN ('presencial', 'whatsapp')),
    name text NOT NULL CHECK (length(btrim(name)) BETWEEN 1 AND 80),
    phone text CHECK (phone ~ '^[1-9][0-9]{7,14}$'),
    professional_id uuid,
    service_ids uuid[] NOT NULL CHECK (cardinality(service_ids) BETWEEN 1 AND 5),
    day date NOT NULL,
    after_time time,
    before_time time,
    status text NOT NULL DEFAULT 'aguardando' CHECK (status IN (
        'aguardando', 'oferecido', 'chamado', 'agendado', 'desistiu', 'sem_resposta', 'expirado')),
    offer jsonb,
    declined jsonb NOT NULL DEFAULT '[]'::jsonb,
    slot_id uuid REFERENCES futuranext.agenda_slots(id) ON DELETE SET NULL,
    request_id uuid NOT NULL,
    created_by uuid DEFAULT futuranext.actor() REFERENCES futuranext.profiles(user_id) ON DELETE SET NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (tenant_id, tool_slug, professional_id)
        REFERENCES futuranext.agenda_professionals(tenant_id, tool_slug, id),
    UNIQUE (tenant_id, tool_slug, request_id),
    CHECK (channel = 'presencial' OR phone IS NOT NULL),
    CHECK (channel = 'whatsapp' OR cardinality(service_ids) = 1),
    CHECK (after_time IS NULL OR before_time IS NULL OR after_time <= before_time)
);
CREATE INDEX agenda_queue_open ON futuranext.agenda_queue (tenant_id, tool_slug, day, created_at)
    WHERE status IN ('aguardando', 'oferecido');

ALTER TABLE futuranext.agenda_queue ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON futuranext.agenda_queue FROM PUBLIC;
GRANT SELECT, INSERT ON futuranext.agenda_queue TO fn_app;
GRANT UPDATE (status, offer, declined, slot_id, professional_id, updated_at) ON futuranext.agenda_queue TO fn_app;
-- Recepção e barbeiros (qualquer usuário com a ferramenta) operam a fila.
CREATE POLICY agenda_read ON futuranext.agenda_queue FOR SELECT TO fn_app
    USING (futuranext.can_use_tool(tenant_id, tool_slug, false));
CREATE POLICY agenda_create ON futuranext.agenda_queue FOR INSERT TO fn_app
    WITH CHECK (futuranext.can_use_tool(tenant_id, tool_slug, false));
CREATE POLICY agenda_update ON futuranext.agenda_queue FOR UPDATE TO fn_app
    USING (futuranext.can_use_tool(tenant_id, tool_slug, false))
    WITH CHECK (futuranext.can_use_tool(tenant_id, tool_slug, false));
-- O atendente do WhatsApp inscreve o cliente na lista e oferece os horários que vagarem.
CREATE POLICY bot_read ON futuranext.agenda_queue FOR SELECT TO fn_app
    USING (futuranext.bot_scope(tenant_id, tool_slug));
CREATE POLICY bot_create ON futuranext.agenda_queue FOR INSERT TO fn_app
    WITH CHECK (futuranext.bot_scope(tenant_id, tool_slug) AND channel = 'whatsapp');
CREATE POLICY bot_update ON futuranext.agenda_queue FOR UPDATE TO fn_app
    USING (futuranext.bot_scope(tenant_id, tool_slug) AND channel = 'whatsapp')
    WITH CHECK (futuranext.bot_scope(tenant_id, tool_slug) AND channel = 'whatsapp');
CREATE TRIGGER audit_change AFTER INSERT OR UPDATE ON futuranext.agenda_queue
    FOR EACH ROW EXECUTE FUNCTION futuranext.audit_change();

-- Encaixe de quem está na fila presencial: qualquer usuário da ferramenta registra um atendimento
-- confirmado que começa agora. Agendar para outro horário continua só com o administrador.
CREATE POLICY agenda_walk_in ON futuranext.agenda_slots FOR INSERT TO fn_app
    WITH CHECK (tool_slug = 'barbearia' AND futuranext.can_use_tool(tenant_id, tool_slug, false)
        AND kind = 'appointment' AND status = 'confirmed'
        AND starts_at BETWEEN now() - interval '5 minutes' AND now() + interval '5 minutes');

-- Oferta de horário vago para quem está na lista de espera do WhatsApp (uma por horário oferecido).
ALTER TABLE futuranext.bot_notifications DROP CONSTRAINT bot_notifications_kind_check;
ALTER TABLE futuranext.bot_notifications ADD CONSTRAINT bot_notifications_kind_check
    CHECK (kind IN ('lembrete', 'resgate', 'lista_espera'));
