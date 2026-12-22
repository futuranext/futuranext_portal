"""Clinic Manager: dados de contato da clínica (endereço, Google Maps, telefone, Instagram…)."""

from pathlib import Path

from alembic import op

revision = "0040_clinic_contact"
down_revision = "0039_clinic_appointment_groups"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    op.execute("""ALTER TABLE clinic_manager.settings DROP COLUMN address, DROP COLUMN maps_url, DROP COLUMN phone,
        DROP COLUMN instagram, DROP COLUMN website, DROP COLUMN email, DROP COLUMN directions""")
