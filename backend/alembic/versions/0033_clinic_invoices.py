"""Clinic Manager: certificado digital próprio e NFS-e por comanda."""

from pathlib import Path

from alembic import op

revision = "0033_clinic_invoices"
down_revision = "0032_clinic_growth"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    op.execute("""
        DROP FUNCTION clinic_manager.fiscal_certificate(uuid), clinic_manager.fiscal_settings(uuid);
        DROP TABLE clinic_manager.invoices, clinic_manager.invoice_counters;
        DELETE FROM futuranext.fiscal_certificates WHERE tool_slug = 'clinica';
        DELETE FROM futuranext.fiscal_tool_settings WHERE tool_slug = 'clinica';
        ALTER TABLE futuranext.fiscal_tool_settings DROP CONSTRAINT fiscal_tool_settings_tool_slug_check,
            ADD CONSTRAINT fiscal_tool_settings_tool_slug_check CHECK (tool_slug IN ('nfse', 'nfse-consulta'));
        ALTER TABLE futuranext.fiscal_certificates DROP CONSTRAINT fiscal_certificates_tool_slug_check,
            ADD CONSTRAINT fiscal_certificates_tool_slug_check CHECK (tool_slug IN ('nfse', 'nfse-consulta'));
    """)
