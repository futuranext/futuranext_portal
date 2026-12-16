"""Barber Manager: fila de espera presencial, lista de espera pelo WhatsApp e encaixe na hora."""

from pathlib import Path

from alembic import op

revision = "0034_barber_queue"
down_revision = "0033_clinic_invoices"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    op.execute("""
        DELETE FROM futuranext.bot_notifications WHERE kind = 'lista_espera';
        ALTER TABLE futuranext.bot_notifications DROP CONSTRAINT bot_notifications_kind_check;
        ALTER TABLE futuranext.bot_notifications ADD CONSTRAINT bot_notifications_kind_check
            CHECK (kind IN ('lembrete', 'resgate'));
        DROP POLICY agenda_walk_in ON futuranext.agenda_slots;
        DROP TABLE futuranext.agenda_queue;
    """)
