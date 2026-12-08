-- Barber Manager: novo nome da ferramenta "barbearia" e fluxo de conversação por empresa.
-- O fluxo descreve etapas, textos e ferramentas do bot. Preços, barbeiros, serviços e horários
-- continuam nos cadastros e são consultados pelo backend em cada atendimento.

UPDATE futuranext.products
SET name = 'Barber Manager',
    description = 'Gestão da barbearia com agenda, cadastros e atendimento pelo WhatsApp.'
WHERE slug = 'barbearia';

CREATE TABLE futuranext.tool_flows (
    tenant_id uuid NOT NULL REFERENCES futuranext.organizations(id),
    tool_slug text NOT NULL CHECK (tool_slug IN ('barbearia', 'clinica')),
    flow jsonb NOT NULL CHECK (jsonb_typeof(flow) = 'object' AND octet_length(flow::text) <= 131072),
    version integer NOT NULL DEFAULT 1 CHECK (version >= 1),
    is_template boolean NOT NULL DEFAULT false,
    copied_from uuid REFERENCES futuranext.organizations(id),
    updated_at timestamptz NOT NULL DEFAULT now(),
    updated_by uuid REFERENCES futuranext.profiles(user_id) ON DELETE SET NULL,
    PRIMARY KEY (tenant_id, tool_slug)
);

-- Um único modelo por ferramenta. Novas empresas recebem uma cópia dele no primeiro acesso.
CREATE UNIQUE INDEX tool_flows_one_template ON futuranext.tool_flows (tool_slug) WHERE is_template;

-- Quem usa a ferramenta lê; cliente_admin edita. O administrador global lê e edita pelo
-- perfil da empresa (Administração → Empresas), no contexto daquela empresa.
CREATE FUNCTION futuranext.can_manage_flow(org uuid, slug text, require_write boolean)
RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT futuranext.can_use_tool(org, slug, require_write)
        OR (org = futuranext.tenant() AND futuranext.has_permission('admin.tenant.manage'))
$$;

CREATE FUNCTION futuranext.ensure_tool_flow(org uuid, slug text)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
BEGIN
    IF NOT futuranext.can_manage_flow(org, slug, false) THEN
        RETURN;
    END IF;
    INSERT INTO futuranext.tool_flows (tenant_id, tool_slug, flow, copied_from, updated_by)
    SELECT org, slug, template.flow, template.tenant_id,
           (SELECT user_id FROM futuranext.profiles WHERE user_id = futuranext.actor())
    FROM futuranext.tool_flows template
    WHERE template.tool_slug = slug AND template.is_template
    ON CONFLICT (tenant_id, tool_slug) DO NOTHING;
END
$$;

-- Substitui o fluxo da empresa pela versão atual do modelo. O próprio modelo não é alterado.
CREATE FUNCTION futuranext.reset_tool_flow(org uuid, slug text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    template futuranext.tool_flows;
BEGIN
    IF NOT futuranext.can_manage_flow(org, slug, true) THEN
        RETURN false;
    END IF;
    SELECT * INTO template FROM futuranext.tool_flows WHERE tool_slug = slug AND is_template;
    IF NOT FOUND OR template.tenant_id = org THEN
        RETURN false;
    END IF;
    UPDATE futuranext.tool_flows
    SET flow = template.flow, version = version + 1, copied_from = template.tenant_id,
        updated_at = now(),
        updated_by = (SELECT user_id FROM futuranext.profiles WHERE user_id = futuranext.actor())
    WHERE tenant_id = org AND tool_slug = slug;
    RETURN FOUND;
END
$$;

ALTER TABLE futuranext.tool_flows ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON futuranext.tool_flows FROM PUBLIC;
GRANT SELECT ON futuranext.tool_flows TO fn_app;
GRANT INSERT (tenant_id, tool_slug, flow, updated_by) ON futuranext.tool_flows TO fn_app;
GRANT UPDATE (flow, version, updated_at, updated_by) ON futuranext.tool_flows TO fn_app;

CREATE POLICY tool_flows_read ON futuranext.tool_flows FOR SELECT TO fn_app
    USING (futuranext.can_manage_flow(tenant_id, tool_slug, false));
CREATE POLICY tool_flows_create ON futuranext.tool_flows FOR INSERT TO fn_app
    WITH CHECK (futuranext.can_manage_flow(tenant_id, tool_slug, true) AND NOT is_template);
CREATE POLICY tool_flows_update ON futuranext.tool_flows FOR UPDATE TO fn_app
    USING (futuranext.can_manage_flow(tenant_id, tool_slug, true))
    WITH CHECK (futuranext.can_manage_flow(tenant_id, tool_slug, true));

CREATE TRIGGER audit_change AFTER INSERT OR UPDATE ON futuranext.tool_flows
    FOR EACH ROW EXECUTE FUNCTION futuranext.audit_change();

REVOKE ALL ON FUNCTION futuranext.can_manage_flow(uuid, text, boolean),
    futuranext.ensure_tool_flow(uuid, text), futuranext.reset_tool_flow(uuid, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION futuranext.can_manage_flow(uuid, text, boolean),
    futuranext.ensure_tool_flow(uuid, text), futuranext.reset_tool_flow(uuid, text) TO fn_app;
