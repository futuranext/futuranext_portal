"""Verificação em duas etapas opcional para todos (inclusive equipe) e autenticadores atuais removidos."""

from pathlib import Path

from alembic import op

revision = "0037_mfa_opt_in"
down_revision = "0036_optional_mfa"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    # Os autenticadores removidos não voltam; só as regras.
    op.execute("""
        CREATE OR REPLACE FUNCTION futuranext.has_mfa() RETURNS boolean LANGUAGE sql STABLE SET search_path = ''
        AS $$ SELECT COALESCE(current_setting('fn.aal', true) = 'aal2', false) $$;
        CREATE OR REPLACE FUNCTION futuranext.mfa_required() RETURNS boolean
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = ''
        AS $$
            SELECT futuranext.actor() IS NULL
                OR EXISTS (SELECT FROM futuranext.platform_roles WHERE user_id = futuranext.actor())
                OR EXISTS (SELECT FROM auth.mfa_factors
                           WHERE user_id = futuranext.actor() AND status::text = 'verified')
        $$;
    """)
