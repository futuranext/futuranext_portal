"""Clinic Manager (fase 5): preços da IA para o painel de consumo e fila de e-mails da clínica."""

from pathlib import Path

from alembic import op

revision = "0028_clinic_ai_email"
down_revision = "0027_clinic_whatsapp"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    op.execute("""
        DO $$
        DECLARE relation text;
        BEGIN
            FOREACH relation IN ARRAY ARRAY['clients', 'appointments', 'professionals', 'procedures', 'units',
                                            'packages', 'budgets', 'budget_items', 'sales', 'sale_items',
                                            'sale_payments'] LOOP
                EXECUTE format('DROP POLICY IF EXISTS mail_read ON clinic_manager.%I', relation);
            END LOOP;
        END
        $$;
        DROP TABLE clinic_manager.email_outbox, clinic_manager.ai_prices;
        DROP FUNCTION clinic_manager.mail_company(uuid), clinic_manager.mail_tenants(), clinic_manager.mail_scope(uuid);
    """)
