"""Cotação de Seguros: template da corretora (Word) e opções de envio da cotação."""

from pathlib import Path

from alembic import op

revision = "0021_cotacao_template"
down_revision = "0020_barber_notifications"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    op.execute("""
        DROP TABLE cotacao.quotation_template;
        DELETE FROM cotacao.settings WHERE key = 'quotation_delivery';
        ALTER TABLE cotacao.settings DROP CONSTRAINT settings_key_check;
        ALTER TABLE cotacao.settings ADD CONSTRAINT settings_key_check
            CHECK (key IN ('bot_schedule', 'swissre_rules'));
    """)
