"""Cotação de Seguros (Equinos): schema privado cotacao, antes no MongoDB."""

from pathlib import Path

from alembic import op

revision = "0016_cotacao_seguros"
down_revision = "0015_whatsapp_labels"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    # Remove somente os objetos desta revisão, um a um (sem CASCADE). O papel cotacao_app é
    # preservado: desative-o com ALTER ROLE cotacao_app NOLOGIN.
    op.execute("""
        DROP FUNCTION cotacao.tenant_licensed(uuid);
        DROP TABLE cotacao.inbound_events;
        DROP TABLE cotacao.bot_sessions;
        DROP TABLE cotacao.settings;
        DROP TABLE cotacao.faq_topics;
        DROP TABLE cotacao.attendance_modes;
        DROP TABLE cotacao.quotation_pdfs;
        DROP TABLE cotacao.quotations;
        DROP TABLE cotacao.handoff_events;
        DROP TABLE cotacao.messages;
        DROP FUNCTION cotacao.tenant();
        REVOKE ALL ON SCHEMA cotacao FROM cotacao_app;
        DROP SCHEMA cotacao;
    """)
