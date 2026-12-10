"""Barber Manager: comanda do atendimento (pagamento, comissão, produtos e estoque)."""

from pathlib import Path

from alembic import op

revision = "0022_barber_comanda"
down_revision = "0021_cotacao_template"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    op.execute("""
        DROP TABLE futuranext.agenda_slot_items;
        DROP FUNCTION futuranext.agenda_item_stock();
        DROP TRIGGER agenda_slot_operator_guard ON futuranext.agenda_slots;
        DROP FUNCTION futuranext.agenda_slot_operator_guard();
        DROP POLICY agenda_operate ON futuranext.agenda_slots;
        ALTER TABLE futuranext.agenda_slots
            DROP CONSTRAINT agenda_slots_scope_key, DROP CONSTRAINT agenda_slots_payment_check,
            DROP COLUMN payment_method, DROP COLUMN payment_fee_bp, DROP COLUMN commission_bp,
            DROP COLUMN product_commission_bp, DROP COLUMN paid_at;
        DROP TABLE futuranext.agenda_payment_fees;
        ALTER TABLE futuranext.agenda_offerings
            DROP CONSTRAINT agenda_offerings_scope_key, DROP COLUMN track_stock,
            DROP COLUMN stock_quantity, DROP COLUMN min_stock;
        ALTER TABLE futuranext.agenda_professionals
            DROP COLUMN commission_bp, DROP COLUMN product_commission_bp;
    """)
