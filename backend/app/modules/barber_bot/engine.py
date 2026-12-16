"""Processa as mensagens pendentes de um cliente: fila → contexto → IA com ferramentas → WhatsApp."""

import json
import logging
import re
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import httpx

from ...database import Database
from ..agenda_models import AGENDA_TZ
from ..barber_queue import local_moment
from ..bot_channel import unseal
from ..tool_flow import DEFAULT_REMINDER, DEFAULT_RESCUE, DEFAULT_RESUME
from .availability import Busy, Window, free_starts
from .llm import LLMProvider, LLMUnavailable, Transcriber, TranscriptionUnavailable
from .prompt import fixed_values, only_salutation, starts_conversation, system_prompt, with_greeting
from .sender import MediaUnavailable, SendFailed, fetch_audio, send_text
from .store import TOOL, BotStore
from .tools import Toolbox, Turn, local_day, local_time, minutes, money, render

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
MEDIA_TEXT = "(o cliente enviou uma imagem ou arquivo, que não pode ser visto)"
AUDIO_PREFIX = "[Áudio recebido"
# Transcrito com sucesso vira "[Áudio] texto"; falhas usam outro marcador, para a IA não confundir.
AUDIO_FAILED = "[Áudio não ouvido] (falha técnica ao baixar ou transcrever; peça para o cliente escrever)"
AUDIO_TOO_LONG = "[Áudio não ouvido] (áudio longo demais; peça para o cliente resumir por escrito)"
AUDIO_EMPTY = "[Áudio não ouvido] (áudio sem fala reconhecível; peça para o cliente escrever)"
MAX_AUDIO_SECONDS = 300
# Marca do áudio transcrito: fica gravada para a equipe, mas sai do texto enviado à IA. Com a marca, a IA
# tende a responder "não consegui ouvir o áudio" mesmo com a transcrição na mensagem.
HEARD_MARK = re.compile(r"^\[Áudio\] ", re.MULTILINE)
BLOCKED_REASON = "Cliente bloqueado"
BLOCKED_TEXT = "Olá! Uma pessoa da nossa equipe vai continuar seu atendimento por aqui."
AI_DOWN_TEXT = "Estamos com instabilidade no atendimento automático. Uma pessoa da equipe vai responder em breve."
# Lista de espera: prazo para o cliente aceitar o horário que vagou antes de ele ir para o próximo.
OFFER_MINUTES = 15
OFFER_NAMESPACE = uuid.UUID("9a3f1c52-7e0b-4d8e-b6a1-2c5f8e9d0a47")
DEFAULT_OFFER = ("Olá, {{cliente.nome}}! Vagou um horário para {{atendimento.servicos}} com {{atendimento.profissional}} "
                 "{{atendimento.data}} às {{atendimento.horario}} ({{atendimento.valor}}). Quer reservar? Responda sim "
                 "em até {{oferta.minutos}} minutos. Se não puder, responda não e eu te aviso do próximo.")


@dataclass
class Settings:
    channel_key: bytes
    whatsapp_url: str
    daily_limit: int


def clean(text: str) -> str:
    """Texto simples para o WhatsApp: sem asteriscos de negrito/markdown nem espaços sobrando."""
    text = re.sub(r"\*+", "", str(text or ""))
    text = re.sub(r"[ \t]+\n", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def asks(text: str) -> bool:
    """A mensagem termina numa pergunta (emojis e espaços no fim não contam)."""
    return re.sub(r"[^\w?.!,;:)]+$", "", text or "").endswith("?")


def personal(text: str, name: str | None) -> str:
    """Sem nome do cliente, "Olá, !" vira "Olá!"."""
    return text if name else re.sub(r"\s*,\s*([!?.])", lambda match: match.group(1), text)


def log(event: str, **fields: Any) -> None:
    logger.info(json.dumps({"event": f"barber_bot_{event}", **fields}, default=str))


class Engine:
    def __init__(self, database: Database, llm: LLMProvider, http: httpx.Client, settings: Settings,
                 clock: Callable[[], datetime] = lambda: datetime.now(UTC), *,
                 transcriber: Transcriber | None = None):
        self.database, self.llm, self.http, self.settings, self.clock = database, llm, http, settings, clock
        self.transcriber = transcriber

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
            if not isinstance(data, dict):
                continue
            text = str(data.get("message") or "").strip()
            if not data.get("phone") or not text:
                continue
            phone = str(data["phone"])
            item: dict[str, Any] = {"event_id": row["event_id"], "text": text[:4096],
                                    "received_at": row["received_at"]}
            media = data.get("media") if isinstance(data.get("media"), dict) else {}
            if media.get("type") == "audio" and data.get("message_id"):
                try:
                    seconds = max(0, int(media.get("seconds") or 0))
                except (TypeError, ValueError):
                    seconds = 0
                item["audio"] = {"message_id": str(data["message_id"])[:200], "seconds": seconds}
            elif text.startswith(AUDIO_PREFIX):
                item["text"] = AUDIO_FAILED
            elif text.startswith(MEDIA_PREFIX):
                item["text"] = MEDIA_TEXT
            items.append(item)
        return phone, items

    def _hear(self, tenant_id: UUID, items: list[dict[str, Any]], attempts: int) -> bool:
        """Transcreve os áudios recebidos. False: falha temporária, tentar de novo mais tarde."""
        with self.store(tenant_id) as store:
            channel = store.channel()
        for item in items:
            audio = item.pop("audio", None)
            if audio is None:
                continue
            if audio["seconds"] > MAX_AUDIO_SECONDS:
                item["text"] = AUDIO_TOO_LONG
                continue
            try:
                if self.transcriber is None or channel is None:
                    raise MediaUnavailable("NOT_CONFIGURED", False)
                api_key = unseal(self.settings.channel_key, bytes(channel["api_key"]), tenant_id, TOOL, "api_key")
                if api_key is None:
                    raise MediaUnavailable("CHANNEL_KEY", False)
                content, mimetype = fetch_audio(self.http, self.settings.whatsapp_url, api_key.decode(),
                                                str(channel["instance_id"]), audio["message_id"])
                heard = self.transcriber.transcribe(content, mimetype)
            except (MediaUnavailable, TranscriptionUnavailable) as error:
                retry = isinstance(error, TranscriptionUnavailable) or error.retry
                if retry and attempts < LLM_ATTEMPTS:
                    log("audio_retry", tenant=tenant_id, attempt=attempts, error=str(error))
                    return False
                log("audio_failed", tenant=tenant_id, error=str(error))
                item["text"] = AUDIO_FAILED
                continue
            item["text"] = f"[Áudio] {heard}"[:4096] if heard else AUDIO_EMPTY
            log("audio_heard", tenant=tenant_id, seconds=audio["seconds"])
        return True

    def _process(self, tenant_id: UUID, events: list[dict[str, Any]]) -> str:
        ids = [row["id"] for row in events]
        phone, items = self._messages(tenant_id, events)
        if not phone or not items:
            with self.store(tenant_id) as store:
                store.finish(ids)
            return "ignored"
        attempts = max(row["attempts"] for row in events)
        if any("audio" in item for item in items) and not self._hear(tenant_id, items, attempts):
            with self.store(tenant_id) as store:
                store.retry_later(ids, "AUDIO", 20 * attempts)
            return "audio_retry"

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
            blocked = store.agenda.client_block(phone) is not None
            profile = store.profile()
            channel = store.channel()
            catalog = store.catalog()
            history = store.history(phone, HISTORY)
        if not profile or not profile.get("flow") or not channel:
            with self.store(tenant_id) as store:
                store.finish(ids, "NOT_CONFIGURED")
            return "not_configured"
        if blocked:
            return self._hand_over_blocked(tenant_id, channel, phone, profile["flow"], catalog, ids, items, attempts)

        flow = profile["flow"]
        turn = Turn(tenant_id=tenant_id, phone=phone, number=int(contact["turns"]) + 1, now=now, flow=flow,
                    catalog=catalog, contact=dict(contact), open_store=lambda: self.store(tenant_id),
                    first_event=min(ids), last_event=max(ids),
                    salutation=only_salutation([item["text"] for item in items]))
        try:
            reply = self._converse(turn, profile.get("empresa") or "barbearia", history)
        except LLMUnavailable as error:
            if attempts < LLM_ATTEMPTS:
                with self.store(tenant_id) as store:
                    store.retry_later(ids, f"LLM_{error}", 20 * attempts)
                log("llm_retry", tenant=tenant_id, attempt=attempts, error=str(error))
                return "llm_retry"
            # A IA não respondeu: avisa o cliente uma vez e passa a conversa para a equipe.
            reply = (flow.get("mensagens") or {}).get("ia_indisponivel") or AI_DOWN_TEXT
            turn.transferred = "IA indisponível"
            with self.store(tenant_id) as store:
                store.update_contact(phone, mode="human", mode_reason="IA indisponível", mode_changed_at=now)

        reply = clean(reply)
        if starts_conversation(turn) and turn.transferred != "IA indisponível":
            # Toda conversa nova (primeiro contato, só "Oi" ou volta depois de 1 h) começa; o aviso de instabilidade vai sozinho: com a saudação da barbearia.
            reply = clean(with_greeting(fixed_values(turn, profile.get("empresa") or "barbearia")["assistente.boas_vindas"],
                                        reply))
        try:
            self._send(tenant_id, channel, phone, reply, f"bot:{items[-1]['event_id']}")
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

    def _hand_over_blocked(self, tenant_id: UUID, channel: dict[str, Any], phone: str, flow: dict[str, Any],
                           catalog: dict[str, Any], ids: list[int], items: list[dict[str, Any]],
                           attempts: int) -> str:
        """Cliente bloqueado pela barbearia: sem atendente automático, a conversa vai para a equipe."""
        rules = catalog.get("rules")
        reply = clean(str(getattr(rules, "handoff", "") or "").strip()
                      or (flow.get("mensagens") or {}).get("transferencia") or BLOCKED_TEXT)
        key = f"bot:{items[-1]['event_id']}"
        try:
            self._send(tenant_id, channel, phone, reply, key)
        except SendFailed as error:
            if error.retry and attempts < MAX_ATTEMPTS:
                with self.store(tenant_id) as store:
                    store.retry_later(ids, f"SEND_{error.code}", 30 * attempts)
                return "send_failed"
            reply = ""
        with self.store(tenant_id) as store:
            if reply:
                store.add_message(phone, "bot", reply, key)
            store.update_contact(phone, mode="human", mode_reason=BLOCKED_REASON, mode_changed_at=self.clock(),
                                 last_outbound_at=self.clock())
            store.finish(ids)
        log("blocked_handoff", tenant=tenant_id)
        return "blocked"

    def _send(self, tenant_id: UUID, channel: dict[str, Any], phone: str, message: str, key: str) -> None:
        api_key = unseal(self.settings.channel_key, bytes(channel["api_key"]), tenant_id, TOOL, "api_key")
        if api_key is None:
            raise SendFailed("CHANNEL_KEY", False)
        send_text(self.http, self.settings.whatsapp_url, api_key.decode(), str(channel["instance_id"]), phone,
                  message, key)

    # --- Mensagens automáticas: lembrete, resgate e lista de espera ------------------------------

    def routine(self, tenant_id: UUID) -> None:
        """Rotina periódica de uma empresa (worker): mensagens automáticas e ofertas da lista de espera."""
        self.notify(tenant_id)
        self.waitlist(tenant_id)

    def waitlist(self, tenant_id: UUID) -> dict[str, int]:
        """Oferece horários vagos a quem está na lista de espera do WhatsApp, por ordem de inscrição.

        Uma oferta por cliente e por horário: enquanto a oferta vale (OFFER_MINUTES), o horário não vai
        para mais ninguém. Sem resposta no prazo, o cliente sai da lista e o horário vai para o próximo;
        um "não" o mantém na lista sem repetir aquele horário. O "sim" agenda pelo fluxo normal
        (confirmar_acao), que revalida o horário.
        """
        counts = {"ofertas": 0, "encerradas": 0}
        now = self.clock()
        with self.store(tenant_id) as store:
            if not store.enabled():
                return counts
            profile, channel = store.profile(), store.channel()
            if not profile or not profile.get("flow") or not channel:
                return counts
            entries = store.queue.open_whatsapp()
            if not entries:
                return counts
            catalog = store.catalog()
        today = now.astimezone(AGENDA_TZ).date()
        local_now = now.astimezone(AGENDA_TZ).time()
        held: list[tuple[str, datetime, datetime]] = []
        waiting = []
        for entry in entries:
            offer = entry["offer"] or {}
            if entry["status"] == "oferecido":
                if offer.get("expires_at") and datetime.fromisoformat(offer["expires_at"]) > now:
                    held.append((str(offer["professional_id"]), datetime.fromisoformat(offer["starts_at"]),
                                 datetime.fromisoformat(offer["ends_at"])))
                    continue
                with self.store(tenant_id) as store:
                    store.queue.update(entry["id"], status="sem_resposta")
                    if offer.get("ref"):
                        self._drop_pending(store, entry["phone"], offer["ref"])
                counts["encerradas"] += 1
                continue
            if entry["day"] < today or (entry["day"] == today and entry["before_time"]
                                        and entry["before_time"] < local_now):
                with self.store(tenant_id) as store:
                    store.queue.update(entry["id"], status="expirado")
                counts["encerradas"] += 1
                continue
            waiting.append(entry)
        if not waiting:
            return counts

        company = profile.get("empresa") or ""
        texts = profile["flow"].get("mensagens") or {}
        rules = catalog["rules"]
        services = {item["id"]: item for item in catalog["services"]}
        professionals = {item["id"]: item for item in catalog["professionals"]}
        earliest = now + timedelta(minutes=max(rules.minimum_notice_minutes, OFFER_MINUTES))
        latest = now + timedelta(days=rules.booking_horizon_days)
        for entry in waiting:
            chosen = [services.get(item) for item in entry["service_ids"]]
            if any(item is None for item in chosen):
                continue  # serviço desativado depois da inscrição: fica para a equipe
            candidates = [entry["professional_id"]] if entry["professional_id"] else list(professionals)
            candidates = [item for item in candidates if item in professionals]
            duration = timedelta(minutes=sum(item["duration_minutes"] for item in chosen))
            begin = local_moment(entry["day"], datetime.min.time())
            if begin is None or not candidates:
                continue
            with self.store(tenant_id) as store:
                busy = [Busy(str(row["professional_id"]), row["starts_at"], row["ends_at"])
                        for row in store.busy(begin, begin + timedelta(days=1, hours=2))]
            busy += [Busy(key, start, end) for key, start, end in held]
            declined = {(str(item.get("barbeiro")), str(item.get("inicio"))) for item in entry["declined"] or []}
            windows = [Window(str(row["professional_id"]), row["weekday"], row["opens_at"], row["closes_at"])
                       for row in catalog["hours"] if row["professional_id"] in candidates]
            found = free_starts(entry["day"], duration, windows, busy, earliest=earliest, latest=latest,
                                after=entry["after_time"], before=entry["before_time"])
            options = sorted((start, professionals[UUID(key)]["name"], key) for key, starts in found.items()
                             for start in starts if (key, start.isoformat()) not in declined)
            if not options:
                continue
            start, name, key = options[0]
            ref = str(uuid.uuid5(OFFER_NAMESPACE, f"{entry['id']}:{key}:{start.isoformat()}"))
            with self.store(tenant_id) as store:
                contact = store.contact(entry["phone"])
            if contact["mode"] != "bot" or (contact["state"] or {}).get("pendente"):
                continue  # conversa com a equipe ou outra ação em andamento: tenta na próxima rodada
            finish = start + duration
            day_text = "hoje" if entry["day"] == today else f"em {local_day(start)}"
            summary = {
                "servicos": ", ".join(item["name"] for item in chosen), "barbeiro": name,
                "data": local_day(start), "horario": local_time(start), "termino": local_time(finish),
                "duracao": minutes(duration.total_seconds() // 60),
                "valor": money(sum(item["price_cents"] for item in chosen)),
            }
            expires = now + timedelta(minutes=OFFER_MINUTES)
            pending = {"tipo": "agendar", "id": ref, "evento": 0, "expira": expires.isoformat(),
                       "servicos": [str(item["id"]) for item in chosen], "barbeiro": key,
                       "inicio": start.isoformat(), "resumo": summary, "lista_espera": str(entry["id"])}
            values = {
                "empresa.nome": company, "cliente.nome": contact["name"] or entry["name"] or "",
                "atendimento.servicos": summary["servicos"], "atendimento.profissional": name,
                "atendimento.data": day_text, "atendimento.horario": summary["horario"],
                "atendimento.valor": summary["valor"], "oferta.minutos": str(OFFER_MINUTES),
            }
            text = personal(render(texts.get("lista_espera") or DEFAULT_OFFER, values), values["cliente.nome"])
            if not self._notify_one(tenant_id, channel, entry["phone"], "lista_espera", ref, text, pending=pending):
                continue
            offer = {"ref": ref, "professional_id": key, "starts_at": start.isoformat(),
                     "ends_at": finish.isoformat(), "expires_at": expires.isoformat()}
            with self.store(tenant_id) as store:
                store.queue.update(entry["id"], status="oferecido", offer=offer)
            held.append((key, start, finish))
            counts["ofertas"] += 1
        if any(counts.values()):
            log("waitlist", tenant=tenant_id, **counts)
        return counts

    def notify(self, tenant_id: UUID) -> dict[str, int]:
        """Envia lembretes e resgates devidos de uma empresa. Cada um no máximo uma vez."""
        counts = {"lembrete": 0, "resgate": 0, "retomada": 0}
        now = self.clock()
        with self.store(tenant_id) as store:
            if not store.enabled():
                return counts
            profile, channel = store.profile(), store.channel()
            if not profile or not profile.get("flow") or not channel:
                return counts
            flow = profile["flow"]
            rules, texts = flow.get("regras") or {}, flow.get("mensagens") or {}
            reminders = (store.due_reminders(int(rules.get("lembrete_minutos_antes") or 60))
                         if rules.get("lembrete_ativo", True) else [])
            rescues = (store.abandoned(int(rules.get("resgate_apos_minutos") or 10))
                       if rules.get("resgate_ativo", True) else [])
            stalled = (store.stalled(int(rules.get("retomada_apos_minutos") or 10))
                       if rules.get("retomada_ativa", True) else [])
            notice = store.rules().minimum_notice_minutes
        company = profile.get("empresa") or ""

        for item in reminders:
            values = {
                "empresa.nome": company, "cliente.nome": item["customer"] or "",
                "atendimento.data": local_day(item["starts_at"]), "atendimento.horario": local_time(item["starts_at"]),
                "atendimento.termino": local_time(item["ends_at"]), "atendimento.profissional": item["professional"],
                "atendimento.servicos": item["services"], "atendimento.valor": money(item["amount_cents"] or 0),
            }
            text = personal(render(texts.get("lembrete") or DEFAULT_REMINDER, values), item["customer"])
            if self._notify_one(tenant_id, channel, item["phone"], "lembrete", str(item["booking_id"]), text):
                counts["lembrete"] += 1

        for item in rescues:
            pending = dict((item["state"] or {}).get("pendente") or {})
            summary = pending.get("resumo") or {}
            start = datetime.fromisoformat(pending["inicio"]) if pending.get("inicio") else None
            ref = str(pending.get("id"))
            if start is None or start < now + timedelta(minutes=max(notice, 30)):
                # O horário escolhido já passou (ou está em cima): não insiste, só esquece o pedido.
                with self.store(tenant_id) as store:
                    if store.claim_notification(item["phone"], "resgate", ref):
                        store.finish_notification("resgate", ref, "skipped", "HORARIO_PASSOU")
                    self._drop_pending(store, item["phone"], ref)
                continue
            values = {
                "empresa.nome": company, "cliente.nome": item["name"] or "",
                "atendimento.servicos": summary.get("servicos", ""), "atendimento.data": summary.get("data", ""),
                "atendimento.horario": summary.get("horario", ""), "atendimento.termino": summary.get("termino", ""),
                "atendimento.profissional": summary.get("barbeiro", ""), "atendimento.valor": summary.get("valor", ""),
                "atendimento.duracao": summary.get("duracao", ""),
            }
            text = personal(render(texts.get("resgate") or DEFAULT_RESCUE, values), item["name"])
            # A ação continua pendente por mais 1 hora: um "sim" do cliente confirma direto
            # (a confirmação revalida o horário e avisa se ele foi ocupado nesse meio-tempo).
            pending["expira"] = (now + timedelta(hours=1)).isoformat()
            if self._notify_one(tenant_id, channel, item["phone"], "resgate", ref, text, pending=pending):
                counts["resgate"] += 1

        for item in stalled:
            if not asks(item["body"]):
                continue  # o assistente não fez pergunta (despedida, agradecimento): nada a retomar
            values = {"empresa.nome": company, "cliente.nome": item["name"] or ""}
            text = personal(render(texts.get("retomada") or DEFAULT_RESUME, values), item["name"])
            if self._notify_one(tenant_id, channel, item["phone"], "resgate", f"conversa:{item['message_id']}", text):
                counts["retomada"] += 1
        if any(counts.values()):
            log("notified", tenant=tenant_id, **counts)
        return counts

    @staticmethod
    def _drop_pending(store: BotStore, phone: str, ref: str) -> None:
        contact = store.contact(phone)
        state = dict(contact["state"] or {})
        if str((state.get("pendente") or {}).get("id")) == ref:
            state.pop("pendente", None)
            store.update_contact(phone, state=state)

    def _notify_one(self, tenant_id: UUID, channel: dict[str, Any], phone: str, kind: str, ref: str, text: str,
                    *, pending: dict[str, Any] | None = None) -> bool:
        with self.store(tenant_id) as store:
            if not store.claim_notification(phone, kind, ref):
                return False
        try:
            self._send(tenant_id, channel, phone, clean(text), f"{kind}:{ref}")
        except SendFailed as error:
            with self.store(tenant_id) as store:
                store.finish_notification(kind, ref, "failed", error.code)
                if kind == "resgate":
                    self._drop_pending(store, phone, ref)
            log("notify_failed", tenant=tenant_id, kind=kind, code=error.code)
            return False
        with self.store(tenant_id) as store:
            store.finish_notification(kind, ref, "sent")
            store.add_message(phone, "bot", clean(text), f"{kind}:{ref}")
            contact = store.contact(phone)
            if pending is not None:
                # Resgate: mantém a ação já pendente; lista de espera: cria a ação (sem outra em andamento).
                state = dict(contact["state"] or {})
                current = state.get("pendente")
                if current is None or str(current.get("id")) == ref:
                    store.update_contact(phone, state={**state, "pendente": pending})
            store.update_contact(phone, last_outbound_at=self.clock())
        return True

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
    def _history(history: list[dict[str, Any]], notices: frozenset[str] = frozenset()) -> list[dict[str, str]]:
        """Histórico no formato de chat; mensagens seguidas do mesmo lado viram uma só.

        Avisos automáticos de falha (`notices`) não foram escritos pela IA: se ficassem no histórico,
        ela passaria a repeti-los como resposta.
        """
        result: list[dict[str, str]] = []
        for item in history:
            if item["author"] == "bot" and clean(item["body"]) in notices:
                continue
            role = "user" if item["author"] == "cliente" else "assistant"
            text = item["body"] if item["author"] != "equipe" else f"[Equipe da barbearia] {item['body']}"
            if role == "user":
                text = HEARD_MARK.sub("", text)
            if result and result[-1]["role"] == role:
                result[-1]["content"] += "\n" + text
            else:
                result.append({"role": role, "content": text})
        while result and result[0]["role"] != "user":
            result.pop(0)
        return result

    @staticmethod
    def _notices(flow: dict[str, Any]) -> frozenset[str]:
        """Textos que o sistema envia sozinho quando a IA falha."""
        configured = (flow.get("mensagens") or {}).get("ia_indisponivel")
        return frozenset(clean(text) for text in (AI_DOWN_TEXT, configured) if text)

    def _converse(self, turn: Turn, company: str, history: list[dict[str, Any]]) -> str:
        toolbox = Toolbox(turn)
        messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt(turn, company)},
                                          *self._history(history, self._notices(turn.flow))]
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
