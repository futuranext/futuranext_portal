"""Pool PostgreSQL (papel cotacao_app). Toda transação fixa a empresa em `cotacao.tenant_id` (RLS)."""
from contextlib import contextmanager
from uuid import UUID

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from .settings import postgres_dsn


class Database:
    def __init__(self, url: str, tenant_id: UUID, max_size: int = 4):
        self.tenant_id = tenant_id
        self.pool = ConnectionPool(
            postgres_dsn(url), min_size=1, max_size=max_size, open=False, timeout=10,
            kwargs={'autocommit': True, 'row_factory': dict_row, 'prepare_threshold': None,
                    'connect_timeout': 5, 'application_name': 'futuranext-cotacao'},
            check=ConnectionPool.check_connection)

    def open(self) -> None:
        self.pool.open(wait=False)

    def close(self) -> None:
        self.pool.close()

    @contextmanager
    def tx(self, *, timeout_ms: int = 5000):
        with self.pool.connection() as conn:
            with conn.transaction():
                conn.execute(
                    "SELECT set_config('cotacao.tenant_id', %s, true), "
                    "set_config('statement_timeout', %s, true)", (str(self.tenant_id), str(timeout_ms)))
                yield conn

    def ready(self) -> bool:
        try:
            with self.tx(timeout_ms=1500) as conn:
                row = conn.execute("SELECT current_user = 'cotacao_app' AND to_regclass('cotacao.messages') "
                                   "IS NOT NULL AND row_security_active('cotacao.messages') AS ok").fetchone()
                return bool(row and row['ok'])
        except Exception:
            return False
