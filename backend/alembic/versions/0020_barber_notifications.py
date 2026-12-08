"""Barber Manager: lembrete antes do horário e resgate de agendamento não confirmado."""

from pathlib import Path

from alembic import op

revision = "0020_barber_notifications"
down_revision = "0019_barber_bot"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    op.execute("""
        DROP FUNCTION futuranext.bot_tenants();
        DROP TABLE futuranext.bot_notifications;
    """)
