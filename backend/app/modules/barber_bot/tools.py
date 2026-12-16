"""Ações que a IA pode pedir ao backend. Ela nunca executa SQL nem inventa dados.

Toda mudança na agenda é feita em duas etapas: `preparar_*` valida e guarda a ação pendente no
contato e devolve o texto de confirmação; `confirmar_acao` só executa numa mensagem posterior do
cliente (turno seguinte), dentro do prazo de reserva. Assim um "sim" do cliente é obrigatório.
"""

import hashlib
import re
import uuid
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy.exc import IntegrityError

from ..agenda_models import AGENDA_TZ
from ..barber_queue import MAX_OPEN_PER_PHONE
from .availability import Busy, Window, free_starts, spread
from .store import BotStore

BOOKING_NAMESPACE = uuid.UUID("0b4d6c1e-58a5-4c55-9a43-3f0f3c3a1019")
WEEKDAYS = ("segunda-feira", "terça-feira", "quarta-feira", "quinta-feira", "sexta-feira", "sábado",
            "domingo")
SEARCH_DAYS = 14
MAX_SERVICES = 5
PLACEHOLDER = re.compile(r"\{\{\s*([^{}]*?)\s*\}\}")


class ToolError(Exception):
    """Erro de negócio devolvido à IA como resultado da ferramenta (não interrompe a conversa)."""


def money(cents: int) -> str:
    value = f"{cents / 100:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"R$ {value}"


def minutes(total: int) -> str:
    hours, rest = divmod(int(total), 60)
    if not hours:
        return f"{rest} min"
    return f"{hours}h{rest:02d}" if rest else f"{hours}h"


def local_day(moment: datetime) -> str:
    value = moment.astimezone(AGENDA_TZ)
    return f"{WEEKDAYS[value.weekday()]}, {value:%d/%m/%Y}"


def local_time(moment: datetime) -> str:
    return f"{moment.astimezone(AGENDA_TZ):%H:%M}"


def parse_day(value: Any) -> date:
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        raise ToolError("Data inválida. Use o formato AAAA-MM-DD.") from None


def parse_time(value: Any) -> time | None:
    if value in (None, ""):
        return None
    try:
        parsed = time.fromisoformat(str(value))
    except ValueError:
        raise ToolError("Horário inválido. Use o formato HH:MM.") from None
    return parsed.replace(second=0, microsecond=0, tzinfo=None)


def local_start(day: date, moment: time) -> datetime:
    value = datetime.combine(day, moment).replace(tzinfo=AGENDA_TZ)
    converted = value.astimezone(UTC)
    if converted.astimezone(AGENDA_TZ).replace(tzinfo=None) != value.replace(tzinfo=None):
        raise ToolError("Esse horário não existe nesse dia.")
    return converted


@dataclass
class Turn:
    """Estado de um turno de conversa (uma ou mais mensagens seguidas do mesmo cliente)."""

    tenant_id: UUID
    phone: str
    number: int
    now: datetime
    flow: dict[str, Any]
    catalog: dict[str, Any]
    contact: dict[str, Any]
    open_store: Callable[[], AbstractContextManager[BotStore]]
    # Primeiro e último evento da fila neste turno (identidade crescente). A ação pendente guarda o
    # último; só uma mensagem com evento posterior pode confirmá-la, inclusive em novas tentativas.
    first_event: int = 0
    last_event: int = 0
    transferred: str | None = None
    booked: list[str] = field(default_factory=list)
    # O cliente só cumprimentou ("Oi"): começa conversa nova e recebe a saudação, mesmo pouco depois da última.
    salutation: bool = False

    # --- Códigos curtos para a IA (S1, B1, P1); o backend guarda os UUIDs. -----------------------

    @property
    def services(self) -> dict[str, dict[str, Any]]:
        return {f"S{index}": item for index, item in enumerate(self.catalog["services"], 1)}

    @property
    def professionals(self) -> dict[str, dict[str, Any]]:
        return {f"B{index}": item for index, item in enumerate(self.catalog["professionals"], 1)}

    @property
    def offerings(self) -> dict[str, dict[str, Any]]:
        return {f"P{index}": item for index, item in enumerate(self.catalog["offerings"], 1)}

    @property
    def state(self) -> dict[str, Any]:
        if not isinstance(self.contact.get("state"), dict):
            self.contact["state"] = {}
        return self.contact["state"]

    @property
    def rules(self) -> dict[str, Any]:
        return self.flow.get("regras") or {}

    def code_of(self, kind: str, item_id: Any) -> str | None:
        source = {"S": self.services, "B": self.professionals}[kind]
        return next((code for code, item in source.items() if str(item["id"]) == str(item_id)), None)


# --- Definições (formato de function calling) ------------------------------------------------------

def _function(name: str, description: str, properties: dict[str, Any] | None = None,
              required: list[str] | None = None) -> dict[str, Any]:
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": properties or {}, "required": required or [],
                       "additionalProperties": False},
    }}


SERVICE_LIST = {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": MAX_SERVICES,
                "description": "Códigos dos serviços na ordem do atendimento, ex.: [\"S1\", \"S3\"]."}
DAY = {"type": "string", "description": "Data no formato AAAA-MM-DD."}
HOUR = {"type": "string", "description": "Horário local HH:MM."}
PROFESSIONAL = {"type": "string", "description": "Código do barbeiro (ex.: B2). Omita se tanto faz."}
BOOKING = {"type": "string", "description": "Código do agendamento devolvido por consultar_agendamentos (ex.: A1)."}


def definitions(capabilities: set[str]) -> list[dict[str, Any]]:
    tools = [
        _function("salvar_nome_cliente", "Guarda o nome com que o cliente quer ser chamado.",
                  {"nome": {"type": "string", "maxLength": 80}}, ["nome"]),
        _function("consultar_servicos", "Serviços ativos com duração e preço atualizados."),
        _function("consultar_barbeiros", "Barbeiros ativos e os dias e horários de trabalho."),
        _function("transferir_atendimento_humano",
                  "Passa a conversa para a equipe da barbearia. Depois disso o assistente para de responder.",
                  {"motivo": {"type": "string", "maxLength": 160}}, ["motivo"]),
    ]
    if "produtos" in capabilities:
        tools.append(_function("consultar_produtos", "Produtos à venda na barbearia, com preço."))
    if {"agendar", "remarcar"} & capabilities:
        tools.append(_function(
            "consultar_disponibilidade",
            "Horários livres para os serviços numa data (e opcionalmente com um barbeiro e faixa de "
            "horário). Se não houver vaga na data, devolve as próximas datas com vaga.",
            {"servicos": SERVICE_LIST, "data": DAY, "barbeiro": PROFESSIONAL,
             "a_partir_de": HOUR, "ate": HOUR},
            ["servicos", "data"],
        ))
    if "agendar" in capabilities:
        tools.append(_function(
            "preparar_agendamento",
            "Valida o horário escolhido e separa o agendamento aguardando o 'sim' do cliente. "
            "Devolve o resumo que deve ser enviado pedindo confirmação.",
            {"servicos": SERVICE_LIST, "barbeiro": {**PROFESSIONAL, "description": "Código do barbeiro."},
             "data": DAY, "horario": HOUR},
            ["servicos", "barbeiro", "data", "horario"],
        ))
    if "agendar" in capabilities:
        tools += [
            _function(
                "entrar_lista_espera",
                "Coloca o cliente na lista de espera de uma data quando não há horário que sirva. Se vagar "
                "um horário compatível, ele recebe uma oferta por aqui e confirma respondendo sim.",
                {"servicos": SERVICE_LIST, "data": DAY, "barbeiro": PROFESSIONAL,
                 "a_partir_de": HOUR, "ate": HOUR},
                ["servicos", "data"],
            ),
            _function("sair_lista_espera", "Tira o cliente da lista de espera (todas as datas)."),
        ]
    if {"cancelar", "remarcar"} & capabilities:
        tools.append(_function("consultar_agendamentos",
                               "Agendamentos futuros deste cliente feitos por este WhatsApp."))
    if "cancelar" in capabilities:
        tools.append(_function(
            "preparar_cancelamento",
            "Prepara o cancelamento de um agendamento e devolve a pergunta de confirmação que deve ser "
            "enviada exatamente como está.",
            {"agendamento": BOOKING}, ["agendamento"],
        ))
    if "remarcar" in capabilities:
        tools.append(_function(
            "preparar_remarcacao",
            "Prepara a troca de horário de um agendamento e devolve o resumo para confirmação.",
            {"agendamento": BOOKING, "data": DAY, "horario": HOUR,
             "barbeiro": {**PROFESSIONAL, "description": "Código do novo barbeiro; omita para manter."}},
            ["agendamento", "data", "horario"],
        ))
    if {"agendar", "cancelar", "remarcar"} & capabilities:
        tools += [
            _function("confirmar_acao",
                      "Executa a ação pendente (agendamento, cancelamento ou remarcação). Use somente "
                      "quando a última mensagem do cliente confirmar claramente (sim, pode, confirmo)."),
            _function("descartar_acao",
                      "Desiste da ação pendente quando o cliente não confirma ou quer mudar algo."),
        ]
    return tools


def capabilities_of(flow: dict[str, Any]) -> set[str]:
    """O que o fluxo da empresa liberou: uma etapa sem a ferramenta desliga a capacidade."""
    used = {tool for step in flow.get("etapas") or [] for tool in step.get("ferramentas") or []}
    result = set()
    if "confirmar_agendamento" in used:
        result.add("agendar")
    if "cancelar_agendamento" in used:
        result.add("cancelar")
    if "reagendar_atendimento" in used:
        result.add("remarcar")
    if {"consultar_produtos_ativos", "recomendar_produtos"} & used:
        result.add("produtos")
    return result


# --- Execução ------------------------------------------------------------------------------------

class Toolbox:
    def __init__(self, turn: Turn):
        self.turn = turn
        self.capabilities = capabilities_of(turn.flow)

    def definitions(self) -> list[dict[str, Any]]:
        return definitions(self.capabilities)

    def run(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        allowed = {item["function"]["name"] for item in self.definitions()}
        if name not in allowed:
            return {"erro": "Ferramenta indisponível."}
        if arguments.get("_invalido"):
            return {"erro": "Argumentos inválidos."}
        try:
            return getattr(self, name)(**arguments)
        except ToolError as error:
            return {"erro": str(error)}
        except TypeError:
            return {"erro": "Argumentos inválidos para esta ferramenta."}

    # --- Consultas ---------------------------------------------------------------------------------

    def salvar_nome_cliente(self, nome: str) -> dict[str, Any]:
        name = " ".join(str(nome).split())[:80]
        if len(name) < 2:
            raise ToolError("Nome muito curto.")
        with self.turn.open_store() as store:
            store.update_contact(self.turn.phone, name=name)
        self.turn.contact["name"] = name
        return {"ok": True, "nome": name}

    def consultar_servicos(self) -> dict[str, Any]:
        return {"servicos": [
            {"codigo": code, "nome": item["name"], "duracao": minutes(item["duration_minutes"]),
             "preco": money(item["price_cents"])}
            for code, item in self.turn.services.items()
        ]}

    def consultar_produtos(self) -> dict[str, Any]:
        return {"produtos": [
            {"codigo": code, "nome": item["name"], "descricao": item.get("description") or "",
             "preco": money(item["price_cents"])}
            for code, item in self.turn.offerings.items()
        ]}

    def consultar_barbeiros(self) -> dict[str, Any]:
        hours = self.turn.catalog["hours"]
        result = []
        for code, item in self.turn.professionals.items():
            days = [f"{WEEKDAYS[row['weekday']]} {row['opens_at']:%H:%M}-{row['closes_at']:%H:%M}"
                    for row in hours if str(row["professional_id"]) == str(item["id"])]
            result.append({"codigo": code, "nome": item["name"], "expediente": days or ["sem expediente cadastrado"]})
        return {"barbeiros": result}

    def _services(self, codes: Any) -> list[dict[str, Any]]:
        if not isinstance(codes, list) or not 1 <= len(codes) <= MAX_SERVICES:
            raise ToolError(f"Informe de 1 a {MAX_SERVICES} serviços.")
        known = self.turn.services
        missing = [str(code) for code in codes if str(code).upper() not in known]
        if missing:
            raise ToolError(f"Serviço desconhecido: {', '.join(missing)}. Use consultar_servicos.")
        return [known[str(code).upper()] for code in codes]

    def _professional(self, code: Any) -> dict[str, Any] | None:
        if code in (None, ""):
            return None
        item = self.turn.professionals.get(str(code).upper())
        if item is None:
            raise ToolError("Barbeiro desconhecido. Use consultar_barbeiros.")
        return item

    def _limits(self, rules) -> tuple[datetime, datetime]:
        now = self.turn.now
        return (now + timedelta(minutes=rules.minimum_notice_minutes),
                now + timedelta(days=rules.booking_horizon_days))

    def consultar_disponibilidade(self, servicos: Any, data: Any, barbeiro: Any = None,
                                  a_partir_de: Any = None, ate: Any = None) -> dict[str, Any]:
        services = self._services(servicos)
        chosen = self._professional(barbeiro)
        day, after, before = parse_day(data), parse_time(a_partir_de), parse_time(ate)
        duration = timedelta(minutes=sum(item["duration_minutes"] for item in services))
        rules = self.turn.catalog["rules"]
        earliest, latest = self._limits(rules)
        if day < self.turn.now.astimezone(AGENDA_TZ).date():
            raise ToolError("Essa data já passou.")
        professionals = [chosen] if chosen else list(self.turn.professionals.values())
        ids = {str(item["id"]) for item in professionals}
        windows = [Window(str(row["professional_id"]), row["weekday"], row["opens_at"], row["closes_at"])
                   for row in self.turn.catalog["hours"] if str(row["professional_id"]) in ids]
        begin = local_start(day, time(0, 0))
        with self.turn.open_store() as store:
            busy = [Busy(str(row["professional_id"]), row["starts_at"], row["ends_at"])
                    for row in store.busy(begin, begin + timedelta(days=SEARCH_DAYS + 1))]
        names = {str(item["id"]): (self.turn.code_of("B", item["id"]), item["name"]) for item in professionals}
        per_answer = int(self.turn.rules.get("opcoes_de_horario_por_resposta") or 3)

        def options(target: date) -> list[dict[str, Any]]:
            found = free_starts(target, duration, windows, busy, earliest=earliest, latest=latest,
                                after=after, before=before)
            return [
                {"barbeiro": names[key][0], "nome": names[key][1],
                 "horarios": [local_time(moment) for moment in spread(starts, max(per_answer * 2, 6))]}
                for key, starts in sorted(found.items(), key=lambda pair: names[pair[0]][1]) if starts
            ]

        summary = {
            "data": day.isoformat(), "dia": local_day(local_start(day, time(12, 0))),
            "servicos": [item["name"] for item in services],
            "duracao_total": minutes(duration.total_seconds() // 60),
            "valor_total": money(sum(item["price_cents"] for item in services)),
            "mostrar_ate": per_answer,
        }
        found = options(day)
        if found:
            return summary | {"opcoes": found}
        upcoming = []
        for offset in range(1, SEARCH_DAYS + 1):
            target = day + timedelta(days=offset)
            if local_start(target, time(0, 0)) > latest:
                break
            if extra := options(target):
                upcoming.append({"data": target.isoformat(),
                                 "dia": local_day(local_start(target, time(12, 0))), "opcoes": extra})
            if len(upcoming) == 3:
                break
        return summary | {"opcoes": [], "sem_vaga_na_data": True, "proximas_datas_com_vaga": upcoming}

    def consultar_agendamentos(self) -> dict[str, Any]:
        with self.turn.open_store() as store:
            groups = store.bookings(self.turn.phone)
        self.turn.state["agendamentos"] = {f"A{index}": str(group["booking_id"])
                                           for index, group in enumerate(groups, 1)}
        return {"agendamentos": [
            {"codigo": f"A{index}", **self._describe(group["slots"])} for index, group in enumerate(groups, 1)
        ] or [], "observacao": "Só aparecem agendamentos feitos por este WhatsApp."}

    # --- Ações com confirmação ---------------------------------------------------------------------

    @staticmethod
    def _describe(slots: list[dict[str, Any]]) -> dict[str, Any]:
        first, last = slots[0], slots[-1]
        return {
            "data": local_day(first["starts_at"]), "horario": local_time(first["starts_at"]),
            "termino": local_time(last["ends_at"]), "barbeiro": first["professional"],
            "servicos": [slot["service"] for slot in slots],
            "valor": money(sum(slot["service_price_cents"] or 0 for slot in slots)),
        }

    def _summary(self, services, professional, start) -> dict[str, Any]:
        total = sum(item["duration_minutes"] for item in services)
        return {
            "servicos": ", ".join(item["name"] for item in services), "barbeiro": professional["name"],
            "data": local_day(start), "horario": local_time(start),
            "termino": local_time(start + timedelta(minutes=total)), "duracao": minutes(total),
            "valor": money(sum(item["price_cents"] for item in services)),
        }

    def _validate_slot(self, services, professional, start: datetime, ignore: set[str] | None = None) -> None:
        """Mesmas regras da agenda: antecedência, horizonte, expediente e conflito."""
        rules = self.turn.catalog["rules"]
        earliest, latest = self._limits(rules)
        if start < earliest:
            raise ToolError("Esse horário não respeita a antecedência mínima da barbearia.")
        if start > latest:
            raise ToolError("Essa data passa do período em que a agenda aceita reservas.")
        duration = timedelta(minutes=sum(item["duration_minutes"] for item in services))
        windows = [Window(str(row["professional_id"]), row["weekday"], row["opens_at"], row["closes_at"])
                   for row in self.turn.catalog["hours"] if str(row["professional_id"]) == str(professional["id"])]
        with self.turn.open_store() as store:
            # Na remarcação, os horários atuais do próprio agendamento não contam como ocupados.
            skip = {str(slot["slot_id"]) for group in store.bookings(self.turn.phone)
                    if str(group["booking_id"]) in (ignore or set()) for slot in group["slots"]}
            busy = [Busy(str(row["professional_id"]), row["starts_at"], row["ends_at"])
                    for row in store.busy(start, start + duration)
                    if str(row["professional_id"]) == str(professional["id"]) and str(row["id"]) not in skip]
        day = start.astimezone(AGENDA_TZ).date()
        free = free_starts(day, duration, windows, busy, earliest=earliest, latest=latest)
        if start not in free.get(str(professional["id"]), []):
            raise ToolError("Esse horário não está livre (fora do expediente ou já ocupado). "
                            "Consulte a disponibilidade de novo.")

    def _pending(self, kind: str, **data: Any) -> dict[str, Any]:
        minutes_hold = int(self.turn.rules.get("reserva_temporaria_minutos") or 5)
        pending = {"tipo": kind, "id": str(uuid.uuid4()), "evento": self.turn.last_event,
                   "expira": (self.turn.now + timedelta(minutes=max(minutes_hold, 5))).isoformat(), **data}
        self.turn.state["pendente"] = pending
        self._save_state()
        return pending

    def _save_state(self) -> None:
        with self.turn.open_store() as store:
            store.update_contact(self.turn.phone, state=self.turn.state)

    def _step_message(self, step_id: str) -> str:
        return next((step.get("mensagem") or "" for step in self.turn.flow.get("etapas") or []
                     if step.get("id") == step_id), "")

    def preparar_agendamento(self, servicos: Any, barbeiro: Any, data: Any, horario: Any) -> dict[str, Any]:
        if not self.turn.contact.get("name"):
            raise ToolError("Antes de agendar, pergunte o nome do cliente e use salvar_nome_cliente.")
        services = self._services(servicos)
        professional = self._professional(barbeiro)
        if professional is None:
            raise ToolError("Escolha um barbeiro (consulte a disponibilidade para ver quem tem vaga).")
        moment = parse_time(horario)
        if moment is None:
            raise ToolError("Informe o horário.")
        start = local_start(parse_day(data), moment)
        self._validate_slot(services, professional, start)
        summary = self._summary(services, professional, start)
        self._pending("agendar", servicos=[str(item["id"]) for item in services],
                      barbeiro=str(professional["id"]), inicio=start.isoformat(), resumo=summary)
        return {"pendente": True, "resumo": summary,
                "modelo_mensagem": self._step_message("confirmar"),
                "instrucao": "Envie o resumo e pergunte se pode confirmar. Só chame confirmar_acao "
                             "depois que o cliente responder que sim."}

    def _booking(self, code: Any) -> dict[str, Any]:
        mapping = self.turn.state.get("agendamentos") or {}
        booking_id = mapping.get(str(code).upper())
        if not booking_id:
            raise ToolError("Agendamento desconhecido. Use consultar_agendamentos primeiro.")
        with self.turn.open_store() as store:
            group = next((item for item in store.bookings(self.turn.phone)
                          if str(item["booking_id"]) == booking_id), None)
        if group is None:
            raise ToolError("Esse agendamento não está mais ativo.")
        return group

    def _check_notice(self, slots: list[dict[str, Any]]) -> None:
        notice = self.turn.catalog["rules"].cancellation_notice_minutes
        if slots[0]["starts_at"] - self.turn.now < timedelta(minutes=notice):
            policy = self.turn.rules.get("politica_cancelamento") or ""
            raise ToolError("Fora do prazo para cancelar ou remarcar por aqui "
                            f"(antecedência mínima de {minutes(notice)}). {policy} "
                            "Ofereça transferir para a equipe.".strip())

    def preparar_cancelamento(self, agendamento: Any) -> dict[str, Any]:
        group = self._booking(agendamento)
        self._check_notice(group["slots"])
        details = self._describe(group["slots"])
        self._pending("cancelar", agendamento=str(group["booking_id"]), resumo=details)
        question = (f"Deseja cancelar o atendimento com o barbeiro {details['barbeiro']} em "
                    f"{details['data']} às {details['horario']}? Responda sim para confirmar.")
        template = self._step_message("cancelar")
        if template:
            question = render(template, {"atendimento.profissional": details["barbeiro"],
                                         "atendimento.data": details["data"],
                                         "atendimento.horario": details["horario"],
                                         "atendimento.servicos": ", ".join(details["servicos"]),
                                         "atendimento.valor": details["valor"]})
        return {"pendente": True, "agendamento": details, "mensagem_confirmacao": question,
                "instrucao": "Envie mensagem_confirmacao exatamente como está e aguarde a resposta."}

    def preparar_remarcacao(self, agendamento: Any, data: Any, horario: Any, barbeiro: Any = None) -> dict[str, Any]:
        group = self._booking(agendamento)
        self._check_notice(group["slots"])
        services_by_id = {str(item["id"]): item for item in self.turn.catalog["services"]}
        services = [services_by_id.get(str(slot["service_id"])) for slot in group["slots"]]
        if any(item is None for item in services):
            raise ToolError("Um dos serviços desse agendamento não está mais disponível. Transfira para a equipe.")
        professional = self._professional(barbeiro) or next(
            (item for item in self.turn.catalog["professionals"]
             if str(item["id"]) == str(group["slots"][0]["professional_id"])), None)
        if professional is None:
            raise ToolError("O barbeiro desse agendamento não está mais ativo. Escolha outro.")
        moment = parse_time(horario)
        if moment is None:
            raise ToolError("Informe o novo horário.")
        start = local_start(parse_day(data), moment)
        self._validate_slot(services, professional, start, ignore={str(group["booking_id"])})
        summary = self._summary(services, professional, start)
        before = self._describe(group["slots"])
        self._pending("remarcar", agendamento=str(group["booking_id"]),
                      servicos=[str(item["id"]) for item in services], barbeiro=str(professional["id"]),
                      inicio=start.isoformat(), resumo=summary, anterior=before)
        return {"pendente": True, "de": before, "para": summary,
                "instrucao": "Mostre o horário atual e o novo e pergunte se pode confirmar a troca."}

    def descartar_acao(self) -> dict[str, Any]:
        pending = self.turn.state.pop("pendente", None)
        if pending is None:
            return {"ok": True, "observacao": "Não havia ação pendente."}
        self._save_state()
        if pending.get("lista_espera"):
            # Recusou o horário oferecido: continua na lista, sem receber o mesmo horário de novo.
            with self.turn.open_store() as store:
                store.queue_decline(UUID(pending["lista_espera"]), pending["barbeiro"], pending["inicio"])
            return {"ok": True, "observacao": "O cliente continua na lista de espera para outros horários."}
        return {"ok": True}

    # --- Lista de espera ---------------------------------------------------------------------------

    def entrar_lista_espera(self, servicos: Any, data: Any, barbeiro: Any = None, a_partir_de: Any = None,
                            ate: Any = None) -> dict[str, Any]:
        if not self.turn.contact.get("name"):
            raise ToolError("Antes, pergunte o nome do cliente e use salvar_nome_cliente.")
        services = self._services(servicos)
        professional = self._professional(barbeiro)
        day, after, before = parse_day(data), parse_time(a_partir_de), parse_time(ate)
        today = self.turn.now.astimezone(AGENDA_TZ).date()
        rules = self.turn.catalog["rules"]
        if day < today:
            raise ToolError("Essa data já passou.")
        if local_start(day, time(0, 0)) > self.turn.now + timedelta(days=rules.booking_horizon_days):
            raise ToolError("Essa data passa do período em que a agenda aceita reservas.")
        if after and before and after > before:
            raise ToolError("A faixa de horário está invertida.")
        with self.turn.open_store() as store:
            queue = store.queue
            current = queue.open_for_phone(self.turn.phone)
            same = next((item for item in current if item["day"] == day), None)
            if same is None and len(current) >= MAX_OPEN_PER_PHONE:
                raise ToolError("O cliente já está na lista de espera em 3 datas. Ofereça sair de uma delas.")
            if same is not None:
                queue.update(same["id"], status="desistiu")
            queue.add({
                "channel": "whatsapp", "name": self.turn.contact["name"][:80], "phone": self.turn.phone,
                "professional_id": professional["id"] if professional else None,
                "service_ids": [item["id"] for item in services], "day": day, "after_time": after,
                "before_time": before, "request_id": uuid.uuid4(),
            })
        window = ""
        if after or before:
            window = f" entre {after:%H:%M}" if after else " até"
            window += f" e {before:%H:%M}" if after and before else f" {before:%H:%M}" if before else ""
        return {"ok": True, "lista_espera": {
            "data": local_day(local_start(day, time(12, 0))), "servicos": [item["name"] for item in services],
            "barbeiro": professional["name"] if professional else "qualquer barbeiro", "faixa": window.strip() or "o dia todo"},
            "instrucao": "Avise que ele está na lista de espera e que, se vagar um horário que sirva, vai receber "
                         "uma mensagem por aqui para confirmar respondendo sim (a oferta vale por pouco tempo)."}

    def sair_lista_espera(self) -> dict[str, Any]:
        with self.turn.open_store() as store:
            removed = store.queue.close_for_phone(self.turn.phone, None, "desistiu")
        return {"ok": True, "removido": bool(removed)}

    def confirmar_acao(self) -> dict[str, Any]:
        pending = self.turn.state.get("pendente")
        if not pending:
            raise ToolError("Não há ação pendente para confirmar.")
        if self.turn.first_event <= int(pending.get("evento", self.turn.last_event)):
            raise ToolError("Envie o resumo e espere o cliente responder antes de confirmar.")
        if datetime.fromisoformat(pending["expira"]) < self.turn.now:
            self.turn.state.pop("pendente", None)
            self._save_state()
            raise ToolError("O tempo de reserva terminou. Use a mensagem de reserva expirada e consulte "
                            "a disponibilidade de novo.")
        kind = pending["tipo"]
        try:
            if kind == "cancelar":
                result = self._cancel(UUID(pending["agendamento"]))
            else:
                result = self._book(pending)
        except IntegrityError as error:
            if getattr(error.orig, "sqlstate", None) != "23P01":
                raise
            self.turn.state.pop("pendente", None)
            self._save_state()
            raise ToolError("Esse horário acabou de ser ocupado. Consulte a disponibilidade de novo.") from None
        self.turn.state.pop("pendente", None)
        self._save_state()
        return result

    def _cancel(self, booking_id: UUID) -> dict[str, Any]:
        with self.turn.open_store() as store:
            group = next((item for item in store.bookings(self.turn.phone) if item["booking_id"] == booking_id), None)
            if group is None:
                return {"ok": True, "observacao": "Esse agendamento já estava cancelado."}
            self._check_notice(group["slots"])
            agenda = store.agenda
            agenda.lock_professional(group["slots"][0]["professional_id"])
            for slot in group["slots"]:
                agenda.update_slot(slot["slot_id"], "cancelled", slot["starts_at"], slot["ends_at"])
        details = self._describe(group["slots"])
        result: dict[str, Any] = {"ok": True, "cancelado": details}
        if text := shop_text(self.turn, "cancellation"):
            result["mensagem_cancelamento"] = text
        return result

    def _book(self, pending: dict[str, Any]) -> dict[str, Any]:
        booking_id = UUID(pending["id"])
        start = datetime.fromisoformat(pending["inicio"])
        name = self.turn.contact.get("name") or "Cliente"
        label = f"{name} · WhatsApp"[:120]
        with self.turn.open_store() as store:
            agenda = store.agenda
            if pending["tipo"] == "remarcar":
                old = next((item for item in store.bookings(self.turn.phone)
                            if str(item["booking_id"]) == pending["agendamento"]), None)
                if old is not None:
                    self._check_notice(old["slots"])
                    agenda.lock_professional(old["slots"][0]["professional_id"])
                    for slot in old["slots"]:
                        agenda.update_slot(slot["slot_id"], "cancelled", slot["starts_at"], slot["ends_at"])
            professional = agenda.lock_professional(UUID(pending["barbeiro"]))
            if professional is None or not professional["active"]:
                raise ToolError("O barbeiro não está mais disponível. Consulte a disponibilidade de novo.")
            rules = agenda.conversation()
            earliest, latest = self._limits(rules)
            if not earliest <= start <= latest:
                raise ToolError("O horário saiu do período permitido. Consulte a disponibilidade de novo.")
            cursor = start
            first_slot = None
            for position, service_id in enumerate(pending["servicos"]):
                service = agenda.lock_service(UUID(service_id))
                if service is None or not service["active"]:
                    raise ToolError("Um dos serviços não está mais disponível.")
                finish = cursor + timedelta(minutes=service["duration_minutes"])
                if not agenda.inside_hours(UUID(pending["barbeiro"]), cursor, finish):
                    raise ToolError("O horário saiu do expediente do barbeiro. Consulte de novo.")
                request_id = uuid.uuid5(BOOKING_NAMESPACE, f"{booking_id}:{position}")
                digest = hashlib.sha256(
                    f"bot:{booking_id}:{position}:{pending['barbeiro']}:{service_id}:{cursor.isoformat()}".encode()
                ).hexdigest()
                saved = agenda.insert_slot({
                    "professional_id": UUID(pending["barbeiro"]), "service_id": UUID(service_id),
                    "service_price_cents": service["price_cents"], "kind": "appointment",
                    "status": "scheduled", "starts_at": cursor, "ends_at": finish, "label": label,
                    "client_phone": self.turn.phone, "request_id": request_id, "request_digest": digest,
                }) or agenda.request_result(request_id)
                if saved is None:
                    raise ToolError("Não foi possível registrar o horário. Consulte de novo.")
                store.link_booking(saved["id"], self.turn.phone, booking_id, position)
                first_slot = first_slot or saved["id"]
                cursor = finish
            # Quem estava na lista de espera desse dia sai dela (pela oferta ou agendando direto).
            store.queue.close_for_phone(self.turn.phone, start.astimezone(AGENDA_TZ).date(), "agendado",
                                        first_slot)
        self.turn.booked.append(str(booking_id))
        result = {"ok": True, "confirmado": pending.get("resumo"),
                  "modelo_mensagem": self._step_message("pos_confirmacao")}
        if text := shop_text(self.turn, "confirmation"):
            result["mensagem_confirmacao"] = text
        return result

    # --- Equipe --------------------------------------------------------------------------------------

    def transferir_atendimento_humano(self, motivo: str) -> dict[str, Any]:
        reason = " ".join(str(motivo).split())[:160] or "Pedido de atendimento humano"
        self.turn.transferred = reason
        self.turn.state.pop("pendente", None)
        with self.turn.open_store() as store:
            store.update_contact(self.turn.phone, mode="human", mode_reason=reason,
                                 mode_changed_at=self.turn.now, state=self.turn.state)
        message = shop_text(self.turn, "handoff") or (self.turn.flow.get("mensagens") or {}).get("transferencia") or ""
        return {"ok": True, "mensagem": message,
                "instrucao": "Envie a mensagem de transferência. A equipe continua a conversa."}


def shop_text(turn: Turn, key: str) -> str:
    """Texto da aba Configuração de conversa (saudação, confirmação, cancelamento, encaminhamento, FAQ).

    Preenchido, vale no lugar do texto equivalente do fluxo; vazio, o fluxo continua valendo.
    """
    rules = (turn.catalog or {}).get("rules")
    return str(getattr(rules, key, "") or "").strip()


def render(template: str, values: dict[str, str]) -> str:
    """Substitui {{variavel}} pelos valores conhecidos; as demais ficam como estão."""
    return PLACEHOLDER.sub(lambda match: values.get(match.group(1).strip(), match.group(0)), template or "")
