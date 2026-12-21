"""Clinic Manager: vários procedimentos (horários ligados) no mesmo atendimento, com uma comanda."""

from pathlib import Path

from alembic import op

revision = "0039_clinic_appointment_groups"
down_revision = "0038_clinic_confirmation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    # Os horários continuam na agenda, cada um como atendimento separado.
    op.execute("ALTER TABLE clinic_manager.appointments DROP COLUMN group_id")
