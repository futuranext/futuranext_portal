"""Emissor Nacional: lotes de planilha, notas emitidas, numeração da DPS e titular do certificado."""

from pathlib import Path

from alembic import op

revision = "0029_fiscal_emission"
down_revision = "0028_clinic_ai_email"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    op.execute("""
        DROP TABLE futuranext.fiscal_emissions, futuranext.fiscal_batches, futuranext.fiscal_dps_counters;
        DROP FUNCTION futuranext.fiscal_certificate_for_emission(uuid), futuranext.fiscal_emission_tenant();
        ALTER TABLE futuranext.fiscal_certificates DROP COLUMN holder, DROP COLUMN holder_cnpj;
    """)
