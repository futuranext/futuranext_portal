"""Barber Manager: atendente de IA pelo WhatsApp (contexto do bot, conversas e agendamentos)."""

from pathlib import Path

from alembic import op

revision = "0019_barber_bot"
down_revision = "0018_barber_whatsapp"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    op.execute("""
        DROP TABLE futuranext.bot_bookings;
        DROP TABLE futuranext.bot_messages;
        DROP TABLE futuranext.bot_contacts;
        DROP TABLE futuranext.bot_preferences;
        DROP FUNCTION futuranext.bot_profile(uuid, text);
        DROP FUNCTION futuranext.bot_prune();
        DROP FUNCTION futuranext.bot_pending_work(integer);

        DROP FUNCTION futuranext.record_bot_event(uuid, text, text, text, bytea, text);
        CREATE FUNCTION futuranext.record_bot_event(
            org uuid, slug text, event text, kind text, sealed bytea
        ) RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
        BEGIN
            IF NOT EXISTS (SELECT FROM futuranext.bot_channels WHERE tenant_id = org AND tool_slug = slug) THEN
                RETURN false;
            END IF;
            INSERT INTO futuranext.bot_inbound_events (tenant_id, tool_slug, event_id, event_type, payload)
            VALUES (org, slug, event, kind, sealed)
            ON CONFLICT (tenant_id, tool_slug, event_id) DO NOTHING;
            RETURN FOUND;
        END
        $$;
        REVOKE ALL ON FUNCTION futuranext.record_bot_event(uuid, text, text, text, bytea) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION futuranext.record_bot_event(uuid, text, text, text, bytea) TO fn_app;

        DROP POLICY bot_update ON futuranext.bot_inbound_events;
        DROP POLICY bot_read ON futuranext.bot_inbound_events;
        REVOKE UPDATE (processed_at, attempts, locked_until, last_error)
            ON futuranext.bot_inbound_events FROM fn_app;
        DROP INDEX futuranext.bot_inbound_contact;
        ALTER TABLE futuranext.bot_inbound_events
            DROP COLUMN contact, DROP COLUMN locked_until, DROP COLUMN last_error;
        DROP POLICY bot_read ON futuranext.bot_channels;

        DROP POLICY bot_update ON futuranext.agenda_slots;
        DROP POLICY bot_create ON futuranext.agenda_slots;
        DROP POLICY bot_lock ON futuranext.agenda_services;
        DROP POLICY bot_lock ON futuranext.agenda_professionals;
        DROP POLICY bot_read ON futuranext.agenda_professionals;
        DROP POLICY bot_read ON futuranext.agenda_services;
        DROP POLICY bot_read ON futuranext.agenda_offerings;
        DROP POLICY bot_read ON futuranext.agenda_hours;
        DROP POLICY bot_read ON futuranext.agenda_conversation;
        DROP POLICY bot_read ON futuranext.agenda_slots;
        DROP FUNCTION futuranext.bot_scope(uuid, text);
    """)
