"""Processa as mensagens pendentes de um cliente: fila → contexto → IA com ferramentas → WhatsApp."""

import json
import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import httpx

from ...database import Database
from ..bot_channel import unseal
from .llm import LLMProvider, LLMUnavailable
from .prompt import system_prompt
from .sender import SendFailed, send_text
from .store import TOOL, BotStore
from .tools import Toolbox, Turn

logger = logging.getLogger("uvicorn.error")

MAX_TOOL_ROUNDS = 6
MAX_ATTEMPTS = 5
LLM_ATTEMPTS = 3
STALE_AFTER = timedelta(hours=2)
BURST_WINDOW = timedelta(minutes=10)
BURST_LIMIT = 15
HISTORY = 20
OPT_OUT = frozenset({"SAIR", "PARAR", "STOP"})
MEDIA_PREFIX = "[Mídia recebida"
MEDIA_TEXT = "(o cliente enviou um áudio, imagem ou arquivo, que não pode ser lido)"


@dataclass
class Settings:
    channel_key: bytes
    whatsapp_url: str
    daily_limit: int


def log(event: str, **fields: Any) -> None:
    logger.info(json.dumps({"event": f"barber_bot_{event}", **fields}, default=str))


class Engine:
    def __init__(self, database: Database, llm: LLMProvider, http: httpx.Client, settings: Settings,
                 clock: Callable[[], datetime] = lambda: datetime.now(UTC)):
        self.database, self.llm, self.http, self.settings, self.clock = database, llm, http, settings, clock

    @contextmanager
    def store(self, tenant_id: UUID) -> Iterator[BotStore]:
        with self.database.bot_session(tenant_id, TOOL) as connection:
            yield BotStore(connection, tenant_id)

    # --- Entrada ---------------------------------------------------------------------------------

    def process(self, tenant_id: UUID, contact: str | None) -> str:
        """Processa um grupo (empresa + cliente). Retorna um código curto para log e testes."""
        with self.store(tenant_id) as store:
            events = store.claim(contact)
        if not events:
            return "busy"
        ids = [row["id"] for row in events]
        if max(row["attempts"] for row in events) > MAX_ATTEMPTS:
            with self.store(tenant_id) as store:
                store.finish(ids, "GIVE_UP")
            log("give_up", tenant=tenant_id, events=len(ids))
            return "give_up"
        try:
            return self._process(tenant_id, events)
        except Exception:
            logger.exception("Falha no atendente do Barber Manager")
            with self.store(tenant_id) as store:
                store.retry_later(ids, "INTERNAL_ERROR", 60)
            return "error"

    def _messages(self, tenant_id: UUID, events: list[dict[str, Any]]) -> tuple[str | None, list[dict]]:
        phone, items = None, []
        for row in events:
            if row["event_type"] != "message.received":
                continue
            raw = unseal(self.settings.channel_key, bytes(row["payload"]), tenant_id, TOOL, "event")
            try:
                data = (json.loads(raw) if raw else {}).get("data") or {}
            except (ValueError, AttributeError):
                data = {}
            text = str(data.get("message") or "").strip()
            if not data.get("phone") or not text:
                continue
            phone = str(data["phone"])
            if text.startswith(MEDIA_PREFIX):
                text = MEDIA_TEXT
            items.append({"event_id": row["event_id"], "text": text[:4096], "received_at": row["received_at"]})
        return phone, items

    def _process(self, tenant_id: UUID, events: list[dict[str, Any]]) -> str:
        ids = [row["id"] for row in events]
        phone, items = self._messages(tenant_id, events)
        if not phone or not items:
            with self.store(tenant_id) as store:
                store.finish(ids)
            return "ignored"

        now = self.clock()
        with self.store(tenant_id) as store:
            contact = store.contact(phone)
            for item in items:
                store.add_message(phone, "cliente", item["text"], item["event_id"])
            store.update_contact(phone, last_inbound_at=now)
            reason = self._skip_reason(store, contact, phone, items, now)
            if reason:
                store.finish(ids, reason if reason not in {"HUMAN_MODE", "OPT_OUT"} else None)
                log("skipped", tenant=tenant_id, reason=reason)
                return reason.lower()
            profile = store.profile()
            channel = store.channel()
            catalog = store.catalog()
            history = store.history(phone, HISTORY)
        if not profile or not profile.get("flow") or not channel:
            with self.store(tenant_id) as store:
                store.finish(ids, "NOT_CONFIGURED")
            return "not_configured"

        flow = profile["flow"]
        turn = Turn(tenant_id=tenant_id, phone=phone, number=int(contact["turns"]) + 1, now=now, flow=flow,
                    catalog=catalog, contact=dict(contact), open_store=lambda: self.store(tenant_id),
                    first_event=min(ids), last_event=max(ids))
        attempts = max(row["attempts"] for row in events)
        try:
            reply = self._converse(turn, profile.get("empresa") or "barbearia", history)
        except LLMUnavailable as error:
            if attempts < LLM_ATTEMPTS:
                with self.store(tenant_id) as store:
                    store.retry_later(ids, f"LLM_{error}", 20 * attempts)
                log("llm_retry", tenant=tenant_id, attempt=attempts, error=str(error))
                return "llm_retry"
            # A IA não respondeu: avisa o cliente uma vez e passa a conversa para a equipe.
            reply = (flow.get("mensagens") or {}).get("ia_indisponivel") or \
                "Estamos com instabilidade no atendimento automático. Uma pessoa da equipe vai responder em breve."
            turn.transferred = "IA indisponível"
            with self.store(tenant_id) as store:
                store.update_contact(phone, mode="human", mode_reason="IA indisponível", mode_changed_at=now)

        try:
            key = unseal(self.settings.channel_key, bytes(channel["api_key"]), tenant_id, TOOL, "api_key")
            if key is None:
                raise SendFailed("CHANNEL_KEY", False)
            send_text(self.http, self.settings.whatsapp_url, key.decode(), str(channel["instance_id"]), phone,
                      reply, f"bot:{items[-1]['event_id']}")
        except SendFailed as error:
            with self.store(tenant_id) as store:
                if error.retry and attempts < MAX_ATTEMPTS:
                    store.retry_later(ids, f"SEND_{error.code}", 30 * attempts)
                else:
                    store.finish(ids, f"SEND_{error.code}")
            log("send_failed", tenant=tenant_id, code=error.code, retry=error.retry)
            return "send_failed"

        with self.store(tenant_id) as store:
            store.add_message(phone, "bot", reply, f"bot:{items[-1]['event_id']}")
            store.update_contact(phone, turns=turn.number, last_outbound_at=self.clock())
            store.finish(ids)
        log("replied", tenant=tenant_id, transferred=bool(turn.transferred), booked=len(turn.booked))
        return "transferred" if turn.transferred else "replied"

    def _skip_reason(self, store: BotStore, contact: dict, phone: str, items: list[dict], now: datetime) -> str | None:
        if contact["mode"] == "human":
            return "HUMAN_MODE"
        if not store.enabled():
            return "BOT_DISABLED"
        if all(item["text"].strip().upper() in OPT_OUT for item in items):
            return "OPT_OUT"
        if now - max(item["received_at"] for item in items) > STALE_AFTER:
            return "STALE"
        if store.inbound_since(phone, now - BURST_WINDOW) > BURST_LIMIT:
            return "RATE_LIMITED"
        if store.replies_today() >= self.settings.daily_limit:
            return "DAILY_LIMIT"
        return None

    # --- Conversa com a IA ------------------------------------------------------------------------

    @staticmethod
    def _history(history: list[dict[str, Any]]) -> list[dict[str, str]]:
        """Histórico no formato de chat; mensagens seguidas do mesmo lado viram uma só."""
        result: list[dict[str, str]] = []
        for item in history:
            role = "user" if item["author"] == "cliente" else "assistant"
            text = item["body"] if item["author"] != "equipe" else f"[Equipe da barbearia] {item['body']}"
            if result and result[-1]["role"] == role:
                result[-1]["content"] += "\n" + text
            else:
                result.append({"role": role, "content": text})
        while result and result[0]["role"] != "user":
            result.pop(0)
        return result

    def _converse(self, turn: Turn, company: str, history: list[dict[str, Any]]) -> str:
        toolbox = Toolbox(turn)
        messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt(turn, company)},
                                          *self._history(history)]
        tools = toolbox.definitions()
        for _ in range(MAX_TOOL_ROUNDS):
            completion = self.llm.complete(messages, tools)
            if not completion.tool_calls:
                if completion.text:
                    return completion.text
                break
            messages.append(completion.raw)
            for call in completion.tool_calls:
                result = toolbox.run(call.name, call.arguments)
                log("tool", tenant=turn.tenant_id, name=call.name, ok="erro" not in result)
                messages.append({"role": "tool", "tool_call_id": call.id,
                                 "content": json.dumps(result, ensure_ascii=False, default=str)})
            if turn.transferred:
                # Depois da transferência a IA só redige a mensagem final, sem novas ações.
                tools = []
        else:
            # Muitas rodadas de ferramentas: pede só o texto final.
            completion = self.llm.complete(messages, [])
            if completion.text:
                return completion.text
        messages_cfg = turn.flow.get("mensagens") or {}
        if turn.transferred:
            return messages_cfg.get("transferencia") or "Vou chamar alguém da equipe para continuar com você."
        return messages_cfg.get("nao_entendi") or "Não entendi bem. Pode me dizer de outro jeito?"
