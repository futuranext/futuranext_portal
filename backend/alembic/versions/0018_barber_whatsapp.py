"""Barber Manager: WhatsApp incluso, canal automático do bot e exclusão de serviços/produtos."""

from pathlib import Path

from alembic import op

revision = "0018_barber_whatsapp"
down_revision = "0017_barber_manager"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    op.execute("""
        DROP TRIGGER audit_change ON futuranext.agenda_offerings;
        DROP TRIGGER audit_change ON futuranext.agenda_services;
        CREATE TRIGGER audit_change AFTER INSERT OR UPDATE ON futuranext.agenda_services
            FOR EACH ROW EXECUTE FUNCTION futuranext.audit_change();
        CREATE TRIGGER audit_change AFTER INSERT OR UPDATE ON futuranext.agenda_offerings
            FOR EACH ROW EXECUTE FUNCTION futuranext.audit_change();
        DROP POLICY agenda_delete ON futuranext.agenda_offerings;
        DROP POLICY agenda_delete ON futuranext.agenda_services;
        REVOKE DELETE ON futuranext.agenda_services, futuranext.agenda_offerings FROM fn_app;

        CREATE OR REPLACE FUNCTION futuranext.ensure_tool_flow(org uuid, slug text)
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
        CREATE OR REPLACE FUNCTION futuranext.reset_tool_flow(org uuid, slug text)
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
        DROP FUNCTION futuranext.template_flow(jsonb);

        DROP FUNCTION futuranext.record_bot_event(uuid, text, text, text, bytea);
        DROP FUNCTION futuranext.bot_channel_secret(uuid, text);
        DROP TABLE futuranext.bot_inbound_events;
        DROP TABLE futuranext.bot_channels;

        CREATE OR REPLACE FUNCTION whatsapp.tenant_licensed(org uuid) RETURNS boolean
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
            SELECT EXISTS (
                SELECT FROM futuranext.organizations organization
                JOIN futuranext.tenant_products license ON license.tenant_id = organization.id
                JOIN futuranext.products product ON product.id = license.product_id
                WHERE organization.id = org AND organization.active
                  AND product.slug = 'whatsapp' AND product.active
                  AND license.active AND license.starts_at <= now()
                  AND (license.ends_at IS NULL OR license.ends_at > now())
            )
        $$;
    """)
