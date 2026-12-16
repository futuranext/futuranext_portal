"""Barber Manager: início do atendimento, espera pelo cliente atrasado e serviços extras na comanda."""

from pathlib import Path

from alembic import op

revision = "0035_barber_attendance"
down_revision = "0034_barber_queue"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    # Apagar os extras dispara o gatilho, que devolve o valor dos serviços ao preço original.
    op.execute("""
        DELETE FROM futuranext.agenda_slot_services;
        DROP TABLE futuranext.agenda_slot_services;
        DROP FUNCTION futuranext.agenda_extra_service_price();
        ALTER TABLE futuranext.agenda_slots
            DROP CONSTRAINT agenda_slots_attendance_check,
            DROP COLUMN started_at, DROP COLUMN wait_until;
    """)
