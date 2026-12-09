"""Worker do bot: processa a caixa de entrada (cotacao.inbound_events) com a lógica de main.py.

O webhook só grava a mensagem e responde na hora; a cotação na SwissRe pode levar minutos. Como no
servidor Flask original, mensagens são processadas em paralelo (threads) e o estado da conversa
fica em `conversation_flow.conversations`, agora também salvo em cotacao.bot_sessions para
sobreviver a reinícios e refletir as ações do portal (assumir atendimento ou devolver ao bot).
"""
import json
import logging
import signal
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from . import store as store_module
from .database import Database
from .settings import Settings
from .store import MEDIA_PLACEHOLDER, Store
from .whatsapp import GuardedSender, WhatsAppClient

logger = logging.getLogger('cotacao.worker')
DEFAULT_INACTIVE = 'No momento, seu atendimento será realizado por um analista humano.'


class BotStorage:
    """Substitui o DatabaseAdapter do projeto original para o BotHandler.

    O histórico de mensagens é gravado na entrada (worker) e no envio (GuardedSender), então
    save_message aqui não grava de novo. O PDF já foi salvo por pdf_storage.salvar_pdf.
    """

    def __init__(self, store: Store):
        self.store = store

    def save_message(self, *args, **kwargs):
        return None

    def save_quotation(self, phone, client_data, pdf_path, status='completed', completed_by='bot', cotacao_id=None):
        self.store.add_quotation(phone, client_data, pdf_path=pdf_path, status=status, completed_by=completed_by,
                                 cotacao_id=cotacao_id)
        return True

    def save_quotation_pdf(self, *args, **kwargs):
        return None

    def quotation_delivery(self) -> dict:
        """Opções de "Envio da cotação" no portal (PDF da SwissRe, modelo da corretora, IOF, parcelas)."""
        return self.store.setting('quotation_delivery')

    def quotation_template(self) -> bytes | None:
        template = self.store.template()
        return bytes(template['content']) if template else None

    def save_document(self, cotacao_id: str, filename: str, content: bytes) -> None:
        self.store.save_pdf(cotacao_id, filename, content)

    def notify_agent_needed(self, *args, **kwargs):
        return None

    def assign_agent(self, *args, **kwargs):
        return None

    def release_agent(self, *args, **kwargs):
        return None


class Bot:
    def __init__(self, store: Store, client: WhatsAppClient):
        from .bot.bot_handler import BotHandler
        from .bot.conversation_flow import conversation_flow
        from .bot.swissre_automation import SwissReAutomation
        self.store, self.flow = store, conversation_flow
        self.sender = GuardedSender(store, client)
        self.handler = BotHandler(db_manager=BotStorage(store), ultramsg_api=self.sender,
                                  swissre_automation=SwissReAutomation())
        self.versions: dict[str, datetime | None] = {}
        self.lock = threading.Lock()

    def load_session(self, phone: str) -> None:
        """Recarrega o estado salvo quando o portal (outro processo) alterou a conversa."""
        version = self.store.session_version(phone)
        with self.lock:
            if phone in self.flow.conversations and self.versions.get(phone) == version:
                return
        state, version = self.store.load_session(phone)
        with self.lock:
            if state:
                self.flow.conversations[phone] = state
            else:
                self.flow.conversations.pop(phone, None)
            self.versions[phone] = version

    def save_session(self, phone: str) -> None:
        state = self.flow.conversations.get(phone)
        if state is not None:
            version = self.store.save_session(phone, state)
            with self.lock:
                self.versions[phone] = version

    def process(self, phone: str, message: str) -> str:
        from .bot.bot_schedule_repository import is_bot_active_now
        from .bot.conversation_flow import ConversationState

        media = message.strip() == MEDIA_PLACEHOLDER
        # Mensagem do cliente sempre entra no histórico, inclusive em atendimento humano.
        self.store.add_message(phone, 'user', '[Mídia recebida]' if media else message,
                               message_type='media' if media else 'text')
        if media:
            return 'media_ignored'
        if not self.store.licensed():
            return 'license_inactive'
        if self.store.get_mode(phone) == 'human':
            return 'human_mode'

        self.load_session(phone)
        try:
            if self.flow.get_conversation_state(phone) == ConversationState.ATENDENTE_ATIVO:
                self.flow.reset_conversation(phone)

            active, info = is_bot_active_now()
            if not active:
                self.store.add_handoff(phone, message=message, response='Mensagem aguardando atendimento humano',
                                       message_type='user', needs_human=True)
                schedule = info.get('schedule', {})
                if schedule.get('sendAutoMessageWhenInactive', False):
                    self.sender.send_message(phone, schedule.get('inactiveMessage') or DEFAULT_INACTIVE)
                return 'human_attendance_period'

            result = self.handler.process_message(phone, message)
            if isinstance(result, dict) and result.get('state') == 'aguardando_atendente':
                self.store.add_handoff(phone, message=message, response=result.get('response', ''),
                                       message_type='bot', needs_human=True)
                reason = ('cotacao_requer_analise' if result.get('status') == 'quotation_requires_agent'
                          else 'cliente_solicitou')
                # O cliente pediu atendente (ou a cotação exige análise): pausa o bot até um agente devolver.
                self.store.set_mode(phone, 'human', updated_by='whatsapp_cliente', source='whatsapp', reason=reason)
            return str((result or {}).get('status') or 'processed')
        finally:
            self.save_session(phone)


def run_one(bot: Bot, event: dict) -> None:
    store = bot.store
    try:
        outcome = bot.process(event['phone'], event['message'] or '')
        store.finish_inbound(event['event_id'], 'failed' if outcome == 'license_inactive' else 'done',
                             'LICENSE_INACTIVE' if outcome == 'license_inactive' else None)
    except Exception as error:
        logger.exception('Falha ao processar mensagem recebida')
        store.finish_inbound(event['event_id'], 'failed', type(error).__name__[:80])


def main() -> None:
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s %(message)s')
    logging.getLogger('httpx').setLevel(logging.WARNING)
    settings = Settings()
    database = Database(settings.database_url.get_secret_value(), settings.tenant_id, settings.database_pool_size)
    database.open()
    store = store_module.configure(database)
    client = WhatsAppClient(settings.whatsapp_api_url, settings.whatsapp_api_key.get_secret_value())
    bot = Bot(store, client)
    stopping = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stopping.set())
    slots = threading.Semaphore(settings.worker_threads)
    last_maintenance = 0.0

    def release(_future):
        slots.release()

    with ThreadPoolExecutor(max_workers=settings.worker_threads, thread_name_prefix='bot') as pool:
        while not stopping.is_set():
            try:
                if time.monotonic() - last_maintenance > 60:
                    store.recover_inbound()
                    last_maintenance = time.monotonic()
                with open('/tmp/cotacao-worker.heartbeat', 'w', encoding='utf-8') as handle:
                    handle.write(str(time.time()))
                if not slots.acquire(timeout=1):
                    continue
                event = store.claim_inbound()
                if not event:
                    slots.release()
                    stopping.wait(1)
                    continue
                pool.submit(run_one, bot, event).add_done_callback(release)
            except Exception as error:
                print(json.dumps({'level': 'error', 'event': 'worker_iteration_failed',
                                  'error_type': type(error).__name__}), flush=True)
                stopping.wait(3)
    client.close()
    database.close()


if __name__ == '__main__':
    main()
