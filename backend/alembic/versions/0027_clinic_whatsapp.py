"""Clinic Manager (fase 4): atendente pelo WhatsApp com canal, fila e conversas próprios."""

from pathlib import Path

from alembic import op

revision = "0027_clinic_whatsapp"
down_revision = "0026_clinic_finance"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    op.execute("""
        DO $$
        DECLARE relation text;
        BEGIN
            FOREACH relation IN ARRAY ARRAY['settings', 'units', 'rooms', 'equipment', 'professionals', 'procedures',
                                            'procedure_professionals', 'hours', 'clients', 'appointments', 'packages'] LOOP
                EXECUTE format('DROP POLICY IF EXISTS bot_read ON clinic_manager.%I', relation);
            END LOOP;
        END
        $$;
        DROP POLICY bot_insert ON clinic_manager.clients;
        DROP POLICY bot_insert ON clinic_manager.appointments;
        DROP POLICY bot_update ON clinic_manager.appointments;
        ALTER TABLE clinic_manager.appointments DROP COLUMN reminded_at;
        DROP FUNCTION clinic_manager.record_ai_usage(uuid, text, text, integer, integer, integer, integer, text),
            clinic_manager.ai_calls_today(uuid, text);
        DROP TABLE clinic_manager.ai_usage;
        DROP FUNCTION clinic_manager.wa_company(uuid), clinic_manager.wa_prune(), clinic_manager.wa_tenants(),
            clinic_manager.wa_pending(integer), clinic_manager.wa_record(uuid, text, text, bytea, text),
            clinic_manager.wa_secret(uuid), clinic_manager.barber_bot_in_use(uuid);
        DROP TABLE clinic_manager.wa_messages, clinic_manager.wa_contacts, clinic_manager.wa_events,
            clinic_manager.wa_settings, clinic_manager.wa_channel;
        DROP FUNCTION clinic_manager.bot_scope(uuid);
    """)
