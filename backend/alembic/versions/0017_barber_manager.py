"""Barber Manager: novo nome da ferramenta e fluxo de conversação por empresa (modelo: Stylus)."""

from pathlib import Path

import sqlalchemy as sa

from alembic import op

revision = "0017_barber_manager"
down_revision = "0016_cotacao_seguros"
branch_labels = None
depends_on = None

HERE = Path(__file__)


def upgrade() -> None:
    op.execute(HERE.with_suffix(".sql").read_text(encoding="utf-8"))
    # O fluxo inicial fica no perfil da Barbearia Stylus e serve de modelo para as demais.
    op.get_bind().execute(
        sa.text("""
            INSERT INTO futuranext.tool_flows (tenant_id, tool_slug, flow, is_template)
            SELECT id, 'barbearia', CAST(:flow AS jsonb), true
            FROM futuranext.organizations WHERE slug = 'barbearia-stylus'
            ON CONFLICT (tenant_id, tool_slug) DO NOTHING
        """),
        {"flow": HERE.with_suffix(".json").read_text(encoding="utf-8")},
    )


def downgrade() -> None:
    op.execute("""
        DROP FUNCTION futuranext.reset_tool_flow(uuid, text);
        DROP FUNCTION futuranext.ensure_tool_flow(uuid, text);
        DROP TABLE futuranext.tool_flows;
        DROP FUNCTION futuranext.can_manage_flow(uuid, text, boolean);
        UPDATE futuranext.products
        SET name = 'Chatbot para Barbearias',
            description = 'Configuração de atendimento e agendamento para barbearias.'
        WHERE slug = 'barbearia';
    """)
