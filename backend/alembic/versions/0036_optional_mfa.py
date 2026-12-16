"""Verificação em duas etapas opcional para quem ainda não cadastrou autenticador."""

from pathlib import Path

from alembic import op

revision = "0036_optional_mfa"
down_revision = "0035_barber_attendance"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    op.execute("DROP FUNCTION futuranext.mfa_required();")
