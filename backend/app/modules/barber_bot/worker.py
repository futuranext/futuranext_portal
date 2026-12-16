"""Laço em segundo plano dentro da API: busca trabalho na fila e processa cada cliente em paralelo.

Um cliente nunca é processado por duas threads ao mesmo tempo (lease no banco + conjunto em memória),
então as mensagens de uma mesma conversa são respondidas em ordem.
"""

import logging
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from uuid import UUID

from sqlalchemy import text

from .engine import Engine

logger = logging.getLogger("uvicorn.error")
POLL_SECONDS = 2.0
PRUNE_SECONDS = 3600
NOTIFY_SECONDS = 60
NOTIFY = "__notify__"
THREADS = 4


class BotWorker:
    def __init__(self, engine: Engine, *, threads: int = THREADS, poll: float = POLL_SECONDS):
        self.engine, self.poll = engine, poll
        self.pool = ThreadPoolExecutor(max_workers=threads, thread_name_prefix="barber-bot")
        self.stop_event = threading.Event()
        self.running: dict[tuple[UUID, str | None], Future] = {}
        self.lock = threading.Lock()
        self.thread = threading.Thread(target=self._loop, name="barber-bot-dispatch", daemon=True)
        self.last_prune = 0.0
        self.last_notify = 0.0

    def start(self) -> None:
        self.thread.start()
        logger.info('{"event": "barber_bot_worker_started"}')

    def stop(self, timeout: float = 10) -> None:
        self.stop_event.set()
        self.thread.join(timeout)
        self.pool.shutdown(wait=True, cancel_futures=True)
        self.engine.http.close()

    def pending(self) -> list[tuple[UUID, str | None]]:
        with self.engine.database.engine.begin() as connection:
            connection.execute(text("SET LOCAL statement_timeout = '5000ms'"))
            rows = connection.execute(
                text("SELECT tenant_id, contact FROM futuranext.bot_pending_work(:limit)"),
                {"limit": 40},
            ).all()
            if time.monotonic() - self.last_prune > PRUNE_SECONDS:
                connection.execute(text("SELECT futuranext.bot_prune()"))
                self.last_prune = time.monotonic()
        return [(row.tenant_id, row.contact) for row in rows]

    def tick(self) -> int:
        """Agenda o trabalho pendente que ainda não está em andamento. Retorna quantos grupos agendou."""
        submitted = 0
        for key in self.pending():
            with self.lock:
                if key in self.running:
                    continue
                future = self.pool.submit(self.engine.process, *key)
                self.running[key] = future
            future.add_done_callback(lambda _done, key=key: self._done(key))
            submitted += 1
        return submitted

    def tenants(self) -> list[UUID]:
        with self.engine.database.engine.begin() as connection:
            connection.execute(text("SET LOCAL statement_timeout = '5000ms'"))
            return [row.tenant_id for row in connection.execute(
                text("SELECT tenant_id FROM futuranext.bot_tenants()")).all()]

    def notify_tick(self) -> int:
        """Lembretes, resgates e lista de espera: uma tarefa por empresa, sem sobrepor a anterior da mesma empresa."""
        submitted = 0
        for tenant in self.tenants():
            key = (tenant, NOTIFY)
            with self.lock:
                if key in self.running:
                    continue
                future = self.pool.submit(self.engine.routine, tenant)
                self.running[key] = future
            future.add_done_callback(lambda _done, key=key: self._done(key))
            submitted += 1
        return submitted

    def _done(self, key: tuple[UUID, str | None]) -> None:
        with self.lock:
            self.running.pop(key, None)

    def _loop(self) -> None:
        while not self.stop_event.is_set():
            try:
                self.tick()
                if time.monotonic() - self.last_notify > NOTIFY_SECONDS:
                    self.last_notify = time.monotonic()
                    self.notify_tick()
            except Exception:
                logger.exception("Falha ao buscar mensagens do Barber Manager")
                self.stop_event.wait(10)
            self.stop_event.wait(self.poll)
