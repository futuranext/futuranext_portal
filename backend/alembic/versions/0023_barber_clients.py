"""Barber Manager: telefone do cliente no atendimento, limite de faltas e bloqueio de clientes."""

from pathlib import Path

from alembic import op

revision = "0023_barber_clients"
down_revision = "0022_barber_comanda"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    op.execute("""
        DROP TABLE futuranext.agenda_client_blocks;
        DROP TABLE futuranext.agenda_client_policy;
        CREATE OR REPLACE FUNCTION futuranext.agenda_slot_operator_guard() RETURNS trigger
        LANGUAGE plpgsql SET search_path = '' AS $$
        BEGIN
            IF current_user = 'fn_app'
                AND (NEW.starts_at, NEW.ends_at) IS DISTINCT FROM (OLD.starts_at, OLD.ends_at)
                AND NOT futuranext.can_use_tool(NEW.tenant_id, NEW.tool_slug, true)
                AND NOT futuranext.bot_scope(NEW.tenant_id, NEW.tool_slug) THEN
                RAISE EXCEPTION 'Somente o administrador remarca atendimentos.' USING ERRCODE = '42501';
            END IF;
            RETURN NEW;
        END
        $$;
        REVOKE UPDATE (client_phone) ON futuranext.agenda_slots FROM fn_app;
        DROP INDEX futuranext.agenda_slots_client;
        ALTER TABLE futuranext.agenda_slots DROP COLUMN client_phone;
    """)
