"""Laço em segundo plano do atendente da clínica (independente do worker do Barber Manager).

Cada cliente é processado por uma thread de cada vez (lease no banco + conjunto em memória), para
responder as mensagens de uma conversa em ordem. Lembretes e retornos rodam uma vez por minuto.
"""

import logging
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from uuid import UUID

from sqlalchemy import text

from .bot import Engine

logger = logging.getLogger("uvicorn.error")
POLL_SECONDS = 2.0
PRUNE_SECONDS = 3600
NOTIFY_SECONDS = 60
NOTIFY = "__notify__"


class ClinicWorker:
    def __init__(self, engine: Engine, *, threads: int = 4, poll: float = POLL_SECONDS):
        self.engine, self.poll = engine, poll
        self.pool = ThreadPoolExecutor(max_workers=threads, thread_name_prefix="clinic-bot")
        self.stop_event = threading.Event()
        self.running: dict[tuple[UUID, str | None], Future] = {}
        self.lock = threading.Lock()
        self.thread = threading.Thread(target=self._loop, name="clinic-bot-dispatch", daemon=True)
        self.last_prune = self.last_notify = 0.0

    def start(self) -> None:
        self.thread.start()
        logger.info('{"event": "clinic_bot_worker_started"}')

    def stop(self, timeout: float = 10) -> None:
        self.stop_event.set()
        self.thread.join(timeout)
        self.pool.shutdown(wait=True, cancel_futures=True)
        self.engine.http.close()

    def _submit(self, key: tuple[UUID, str | None], function, *args) -> bool:
        with self.lock:
            if key in self.running:
                return False
            future = self.pool.submit(function, *args)
            self.running[key] = future
        future.add_done_callback(lambda _done, key=key: self._done(key))
        return True

    def _done(self, key: tuple[UUID, str | None]) -> None:
        with self.lock:
            self.running.pop(key, None)

    def tick(self) -> int:
        with self.engine.database.engine.begin() as connection:
            connection.execute(text("SET LOCAL statement_timeout = '5000ms'"))
            rows = connection.execute(text("SELECT tenant_id, contact FROM clinic_manager.wa_pending(40)")).all()
            if time.monotonic() - self.last_prune > PRUNE_SECONDS:
                connection.execute(text("SELECT clinic_manager.wa_prune()"))
                self.last_prune = time.monotonic()
        return sum(self._submit((row.tenant_id, row.contact), self.engine.process, row.tenant_id, row.contact)
                   for row in rows)

    def notify_tick(self) -> int:
        with self.engine.database.engine.begin() as connection:
            connection.execute(text("SET LOCAL statement_timeout = '5000ms'"))
            tenants = [row.tenant_id for row in connection.execute(text("SELECT tenant_id FROM clinic_manager.wa_tenants()"))]
        return sum(self._submit((tenant, NOTIFY), self.engine.notify, tenant) for tenant in tenants)

    def _loop(self) -> None:
        while not self.stop_event.is_set():
            try:
                self.tick()
                if time.monotonic() - self.last_notify > NOTIFY_SECONDS:
                    self.last_notify = time.monotonic()
                    self.notify_tick()
            except Exception:
                logger.exception("Falha ao buscar mensagens do Clinic Manager")
                self.stop_event.wait(10)
            self.stop_event.wait(self.poll)
