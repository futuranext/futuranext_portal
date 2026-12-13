"""Clinic Manager (fase 2): anamnese, prontuário, arquivos, pacotes e orçamentos."""

from pathlib import Path

from alembic import op

revision = "0025_clinic_records"
down_revision = "0024_clinic_manager"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    op.execute("""
        ALTER TABLE clinic_manager.appointments DROP CONSTRAINT appointments_package;
        ALTER TABLE clinic_manager.appointments DROP COLUMN package_id;
        DROP TABLE clinic_manager.packages, clinic_manager.budget_items, clinic_manager.budgets,
            clinic_manager.client_files, clinic_manager.clinical_notes, clinic_manager.anamnesis_forms,
            clinic_manager.anamnesis_templates;
        DROP FUNCTION clinic_manager.anamnesis_ok(uuid, uuid);
        DROP FUNCTION clinic_manager.can_clinical(uuid);
        DROP INDEX clinic_manager.professionals_user;
        ALTER TABLE clinic_manager.professionals DROP COLUMN user_id;
    """)
