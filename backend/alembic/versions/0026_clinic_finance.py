"""Clinic Manager (fase 3): comanda, pagamentos, despesas e estoque com lotes."""

from pathlib import Path

from alembic import op

revision = "0026_clinic_finance"
down_revision = "0025_clinic_records"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    op.execute("""
        DROP FUNCTION clinic_manager.take_from_lot(uuid, uuid, integer);
        DROP TABLE clinic_manager.stock_movements, clinic_manager.sale_payments, clinic_manager.sale_items,
            clinic_manager.sales, clinic_manager.stock_lots, clinic_manager.products, clinic_manager.payment_fees,
            clinic_manager.expenses;
    """)
