"""Clinic Manager (fase 1): produto `clinica` renomeado e schema próprio `clinic_manager`."""

from pathlib import Path

from alembic import op

revision = "0024_clinic_manager"
down_revision = "0023_barber_clients"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    # A fase 1 não move dados de outras tabelas: remover o schema devolve o banco ao estado anterior.
    op.execute("""
        DROP SCHEMA clinic_manager CASCADE;
        UPDATE futuranext.products
        SET name = 'Chatbot para Clínicas de Estética',
            description = 'Configuração de atendimento e agenda de clínicas.'
        WHERE slug = 'clinica';
    """)
