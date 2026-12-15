"""Clinic Manager: importação de dados (Avec), saldo do cliente (crédito ou dívida) e encaixe simultâneo."""

from pathlib import Path

from alembic import op

revision = "0030_clinic_import_credit"
down_revision = "0029_fiscal_emission"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    # Encaixes simultâneos impedem a volta da regra antiga: cancelar ou remarcar antes de reverter.
    op.execute("""
        ALTER TABLE clinic_manager.appointments DROP CONSTRAINT appointments_professional_overlap;
        ALTER TABLE clinic_manager.appointments ADD CONSTRAINT appointments_professional_overlap EXCLUDE USING gist (
            tenant_id WITH =, professional_id WITH =, tstzrange(starts_at, ends_at, '[)') WITH &&
        ) WHERE (status <> 'cancelled' AND professional_id IS NOT NULL);
        DELETE FROM clinic_manager.sale_payments WHERE method = 'saldo_cliente';
        ALTER TABLE clinic_manager.sale_payments DROP CONSTRAINT sale_payments_method_check;
        ALTER TABLE clinic_manager.sale_payments ADD CONSTRAINT sale_payments_method_check
            CHECK (method IN ('dinheiro', 'pix', 'debito', 'credito', 'credito_parcelado', 'outro'));
        UPDATE clinic_manager.appointments SET source = 'manual' WHERE source = 'importacao';
        ALTER TABLE clinic_manager.appointments DROP CONSTRAINT appointments_source_check;
        ALTER TABLE clinic_manager.appointments ADD CONSTRAINT appointments_source_check
            CHECK (source IN ('manual', 'whatsapp'));
        DROP TABLE clinic_manager.import_runs, clinic_manager.import_links, clinic_manager.client_credits;
    """)
