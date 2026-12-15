"""Clinic Manager: pré-venda de sessões avulsas e baixa de sessão já paga na comanda."""

from pathlib import Path

from alembic import op

revision = "0031_clinic_prepaid"
down_revision = "0030_clinic_import_credit"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    # Créditos de sessão vindos de pré-venda continuam como pacotes comuns (só perdem o vínculo com a comanda).
    op.execute("""
        ALTER TABLE clinic_manager.sale_items DROP CONSTRAINT sale_items_prepaid_check;
        ALTER TABLE clinic_manager.sale_items DROP COLUMN session_package_id, DROP COLUMN prepaid_sessions;
        ALTER TABLE clinic_manager.packages DROP COLUMN sale_id;
    """)
