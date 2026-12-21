"""Clinic Manager: a equipe pode criar o contato do WhatsApp ao enviar a confirmação do atendimento."""

from pathlib import Path

from alembic import op

revision = "0038_clinic_confirmation"
down_revision = "0037_mfa_opt_in"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS clinic_insert ON clinic_manager.wa_contacts")
