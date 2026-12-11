"""Fluxo de conversação do bot por empresa (Barber Manager).

O fluxo é configuração: etapas, textos com variáveis e as ferramentas do backend que cada etapa
pode usar. Dados operacionais (preços, barbeiros, serviços, horários) ficam fora dele e são
consultados nos cadastros a cada atendimento, por isso o fluxo recusa ferramentas e variáveis
que não estejam nas listas abaixo.
"""

import re
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, StringConstraints, ValidationError, model_validator

from ..dependencies import CurrentUser, Data, require_permission, tenant_repository
from ..repository import Record, Repository
from ..schemas import Input
from .access import require_tool

FlowSlug = Literal["barbearia"]

# Ferramentas que a IA pode pedir ao backend. Ela nunca executa SQL nem inventa dados.
BOT_TOOLS = frozenset({
    "identificar_cliente", "consultar_historico_cliente", "consultar_servicos_ativos",
    "consultar_produtos_ativos", "consultar_precos", "consultar_barbeiros_ativos",
    "consultar_barbeiros_habilitados", "consultar_disponibilidade", "calcular_duracao_atendimento",
    "calcular_valor_atendimento", "consultar_estoque", "recomendar_servicos_adicionais",
    "recomendar_produtos", "reservar_horario_temporariamente", "confirmar_agendamento",
    "consultar_agendamentos", "reagendar_atendimento", "cancelar_agendamento", "liberar_reserva",
    "adicionar_lista_espera", "transferir_atendimento_humano",
})
# Variáveis que o bot preenche com dados do backend no momento do envio.
PLACEHOLDERS = frozenset({
    "empresa.nome", "cliente.nome", "assistente.nome", "assistente.boas_vindas",
    "atendimento.servicos", "atendimento.duracao", "atendimento.data", "atendimento.horario",
    "atendimento.termino", "atendimento.profissional", "atendimento.valor", "atendimento.resumo",
    "horarios.opcoes", "reserva.minutos", "oferta.descricao", "oferta.valor", "oferta.duracao",
    "mensagens.transferencia",
})
# Operações que mudam a agenda e por isso exigem "sim" explícito do cliente na mesma etapa.
CONFIRMED_TOOLS = frozenset({
    "confirmar_agendamento", "reagendar_atendimento", "cancelar_agendamento",
    "adicionar_lista_espera",
})
# Textos padrão das mensagens automáticas (fluxos salvos antes da 0020 não têm esses campos).
DEFAULT_REMINDER = (
    "Olá, {{cliente.nome}}! Passando para lembrar do seu horário hoje às {{atendimento.horario}} "
    "com {{atendimento.profissional}} ({{atendimento.servicos}}). Chegue com alguns minutinhos de "
    "antecedência. Se não puder vir, é só responder aqui."
)
DEFAULT_RESCUE = (
    "Olá, {{cliente.nome}}! Você estava agendando {{atendimento.servicos}} com "
    "{{atendimento.profissional}} em {{atendimento.data}} às {{atendimento.horario}} e não chegamos "
    "a confirmar. Quer que eu confirme? É só responder sim. Se preferir outro horário, me diga."
)
DEFAULT_RESUME = (
    "Olá, {{cliente.nome}}! Ainda está por aí? Podemos continuar o seu atendimento de onde paramos: "
    "é só responder aqui."
)
PLACEHOLDER = re.compile(r"\{\{\s*([^{}]*?)\s*\}\}")

StepId = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{1,39}$")]
Short = Annotated[str, StringConstraints(strip_whitespace=True, max_length=120)]
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=80)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)]
LongText = Annotated[str, StringConstraints(strip_whitespace=True, max_length=8000)]


def check_placeholders(text: str, where: str) -> None:
    unknown = sorted({name for name in PLACEHOLDER.findall(text) if name not in PLACEHOLDERS})
    if unknown:
        raise ValueError(f"Variável desconhecida em {where}: {', '.join(unknown)}.")


class Assistant(Input):
    nome: Short
    tom: Text = ""
    personalidade: Text = ""
    emojis: Literal["nenhum", "moderado", "frequente"] = "moderado"
    boas_vindas: Text


class Rules(Input):
    reserva_temporaria_minutos: int = Field(5, ge=1, le=30)
    opcoes_de_horario_por_resposta: int = Field(3, ge=1, le=6)
    max_ofertas_por_atendimento: int = Field(1, ge=0, le=3)
    dias_entre_ofertas_repetidas: int = Field(30, ge=0, le=365)
    oferecer_produtos: bool = True
    oferecer_servicos_adicionais: bool = True
    aceitar_audio: bool = True
    falhas_antes_de_transferir: int = Field(2, ge=1, le=5)
    # Mensagens automáticas: lembrete antes do horário e resgate de agendamento não confirmado.
    lembrete_ativo: bool = True
    lembrete_minutos_antes: int = Field(60, ge=15, le=1440)
    resgate_ativo: bool = True
    resgate_apos_minutos: int = Field(10, ge=10, le=720)
    # Retomada: o cliente parou de responder a uma pergunta do assistente antes de confirmar.
    retomada_ativa: bool = True
    retomada_apos_minutos: int = Field(10, ge=5, le=720)
    # Regra de segurança: não pode ser desligada pela configuração comercial.
    confirmacao_explicita: Literal[True] = True
    horario_atendimento_humano: Text = ""
    politica_cancelamento: Text = ""
    observacoes: Text = ""


class Step(Input):
    id: StepId
    titulo: Title
    objetivo: Text = ""
    mensagem: Text = ""
    ferramentas: list[StepId] = Field(default_factory=list, max_length=12)
    proximas: list[StepId] = Field(default_factory=list, max_length=12)
    exige_confirmacao: bool = False


class Intent(Input):
    id: StepId
    descricao: Short
    exemplos: list[Short] = Field(default_factory=list, max_length=20)
    etapa: StepId


class Handoff(Input):
    gatilhos: list[Text] = Field(default_factory=list, max_length=20)


class FaqItem(Input):
    pergunta: Short
    resposta: Text


class Messages(Input):
    transferencia: Text
    fora_do_horario: Text = ""
    sem_horario: Text = ""
    reserva_expirada: Text = ""
    recusa_oferta: Text = ""
    nao_entendi: Text = ""
    ia_indisponivel: Text
    lembrete: Text = DEFAULT_REMINDER
    resgate: Text = DEFAULT_RESCUE
    retomada: Text = DEFAULT_RESUME


class Flow(Input):
    versao_esquema: Literal[1] = 1
    assistente: Assistant
    regras: Rules = Field(default_factory=Rules)
    etapa_inicial: StepId
    etapas: list[Step] = Field(min_length=1, max_length=40)
    intencoes: list[Intent] = Field(default_factory=list, max_length=40)
    transferencia_humana: Handoff = Field(default_factory=Handoff)
    mensagens: Messages
    faq: list[FaqItem] = Field(default_factory=list, max_length=60)
    base_conhecimento: LongText = ""

    @model_validator(mode="after")
    def consistent(self) -> "Flow":
        ids = [step.id for step in self.etapas]
        if len(ids) != len(set(ids)):
            raise ValueError("Cada etapa precisa de um identificador único.")
        known = set(ids)
        if self.etapa_inicial not in known:
            raise ValueError("A etapa inicial não existe.")
        if "atendimento_humano" not in known:
            raise ValueError("Mantenha a etapa atendimento_humano para transferir à equipe.")
        for step in self.etapas:
            if missing := sorted(set(step.proximas) - known):
                raise ValueError(f"A etapa {step.id} aponta para etapas inexistentes: {', '.join(missing)}.")
            if unknown := sorted(set(step.ferramentas) - BOT_TOOLS):
                raise ValueError(f"Ferramenta não permitida na etapa {step.id}: {', '.join(unknown)}.")
            if CONFIRMED_TOOLS & set(step.ferramentas) and not step.exige_confirmacao:
                raise ValueError(f"A etapa {step.id} altera a agenda e precisa exigir confirmação.")
            check_placeholders(step.mensagem, f"etapa {step.id}")
        for intent in self.intencoes:
            if intent.etapa not in known:
                raise ValueError(f"A intenção {intent.id} aponta para uma etapa inexistente.")
        check_placeholders(self.assistente.nome, "nome do assistente")
        check_placeholders(self.assistente.boas_vindas, "boas-vindas")
        for key, value in self.mensagens.model_dump().items():
            check_placeholders(value, f"mensagem {key}")
        return self


class FlowUpdate(Input):
    # Validado na rota para devolver a mensagem do problema (o 422 padrão omite detalhes).
    flow: dict
    version: int = Field(ge=1, description="Versão lida; impede sobrescrever edição concorrente.")


class FlowState(BaseModel):
    tool_slug: FlowSlug
    flow: Flow | None
    version: int | None
    is_template: bool
    from_template: bool
    template_available: bool
    updated_at: datetime | None


FIELDS = "flow, version, is_template, copied_from, updated_at"


class FlowRepository(Repository):
    def __init__(self, connection, tenant_id: UUID, slug: FlowSlug):
        super().__init__(connection)
        self.scope = {"tenant": tenant_id, "slug": slug}

    def current(self) -> Record | None:
        self._scalar("SELECT futuranext.ensure_tool_flow(:tenant, :slug)", **self.scope)
        return self._one(
            f"SELECT {FIELDS} FROM futuranext.tool_flows "
            "WHERE tenant_id = :tenant AND tool_slug = :slug",
            **self.scope,
        )

    def save(self, flow: Flow, version: int) -> Record | None:
        return self._one(
            f"""UPDATE futuranext.tool_flows
            SET flow = CAST(:flow AS jsonb), version = version + 1, updated_at = now(),
                updated_by = (SELECT user_id FROM futuranext.profiles
                              WHERE user_id = futuranext.actor())
            WHERE tenant_id = :tenant AND tool_slug = :slug AND version = :version
            RETURNING {FIELDS}""",
            **self.scope,
            flow=flow.model_dump_json(),
            version=version,
        )

    def create(self, flow: Flow) -> Record | None:
        return self._one(
            f"""INSERT INTO futuranext.tool_flows (tenant_id, tool_slug, flow, updated_by)
            VALUES (:tenant, :slug, CAST(:flow AS jsonb),
                    (SELECT user_id FROM futuranext.profiles WHERE user_id = futuranext.actor()))
            ON CONFLICT (tenant_id, tool_slug) DO NOTHING
            RETURNING {FIELDS}""",
            **self.scope,
            flow=flow.model_dump_json(),
        )

    def reset(self) -> bool:
        return bool(self._scalar("SELECT futuranext.reset_tool_flow(:tenant, :slug)", **self.scope))


def state(slug: FlowSlug, row: Record | None) -> FlowState:
    if row is None:
        return FlowState(
            tool_slug=slug, flow=None, version=None, is_template=False, from_template=False,
            template_available=False, updated_at=None,
        )
    return FlowState(
        tool_slug=slug,
        flow=Flow.model_validate(row["flow"]),
        version=row["version"],
        is_template=row["is_template"],
        from_template=row["copied_from"] is not None,
        template_available=not row["is_template"],
        updated_at=row["updated_at"],
    )


def parse(raw: dict) -> Flow:
    try:
        return Flow.model_validate(raw)
    except ValidationError as error:
        first = error.errors(include_url=False, include_input=False)[0]
        where = ".".join(str(part) for part in first["loc"])
        message = first["msg"].removeprefix("Value error, ")
        raise HTTPException(400, f"Fluxo inválido{f' em {where}' if where else ''}: {message}") from error


def write(repo: FlowRepository, slug: FlowSlug, payload: FlowUpdate) -> FlowState:
    flow = parse(payload.flow)
    if repo.current() is None:
        created = repo.create(flow)
        if created is not None:
            return state(slug, created)
    saved = repo.save(flow, payload.version)
    if saved is None:
        raise HTTPException(409, "O fluxo foi alterado por outra pessoa. Recarregue e tente novamente.")
    return state(slug, saved)


def reset(repo: FlowRepository, slug: FlowSlug) -> FlowState:
    repo.current()
    if not repo.reset():
        raise HTTPException(409, "Esta empresa já é o modelo ou não há modelo cadastrado.")
    return state(slug, repo.current())


router = APIRouter(prefix="/api/v1", tags=["Fluxo de conversação"])
TOOL = "/tenants/{tenant_id}/tools/{tool_slug}/flow"
ADMIN = "/admin/clients/{tenant_id}/flows/{tool_slug}"


@router.get(TOOL, response_model=FlowState)
def tool_flow(tenant_id: UUID, tool_slug: FlowSlug, identity: CurrentUser, database: Data):
    with tenant_repository(database, identity, tenant_id) as repository:
        require_tool(repository, tenant_id, tool_slug)
        return state(tool_slug, FlowRepository(repository.connection, tenant_id, tool_slug).current())


@router.put(TOOL, response_model=FlowState)
def save_tool_flow(
    tenant_id: UUID, tool_slug: FlowSlug, payload: FlowUpdate, identity: CurrentUser, database: Data,
):
    with tenant_repository(database, identity, tenant_id) as repository:
        require_tool(repository, tenant_id, tool_slug, write=True)
        return write(FlowRepository(repository.connection, tenant_id, tool_slug), tool_slug, payload)


@router.post(TOOL + "/reset", response_model=FlowState)
def reset_tool_flow(tenant_id: UUID, tool_slug: FlowSlug, identity: CurrentUser, database: Data):
    with tenant_repository(database, identity, tenant_id) as repository:
        require_tool(repository, tenant_id, tool_slug, write=True)
        return reset(FlowRepository(repository.connection, tenant_id, tool_slug), tool_slug)


def admin_scope(repository: Repository, tenant_id: UUID) -> None:
    require_permission(repository, "admin.tenant.manage")
    if repository.get_organization(tenant_id) is None:
        raise HTTPException(404, "Recurso indisponível.")


@router.get(ADMIN, response_model=FlowState, tags=["Administração"])
def admin_flow(tenant_id: UUID, tool_slug: FlowSlug, identity: CurrentUser, database: Data):
    with tenant_repository(database, identity, tenant_id) as repository:
        admin_scope(repository, tenant_id)
        return state(tool_slug, FlowRepository(repository.connection, tenant_id, tool_slug).current())


@router.put(ADMIN, response_model=FlowState, tags=["Administração"])
def save_admin_flow(
    tenant_id: UUID, tool_slug: FlowSlug, payload: FlowUpdate, identity: CurrentUser, database: Data,
):
    with tenant_repository(database, identity, tenant_id) as repository:
        admin_scope(repository, tenant_id)
        return write(FlowRepository(repository.connection, tenant_id, tool_slug), tool_slug, payload)


@router.post(ADMIN + "/reset", response_model=FlowState, tags=["Administração"])
def reset_admin_flow(tenant_id: UUID, tool_slug: FlowSlug, identity: CurrentUser, database: Data):
    with tenant_repository(database, identity, tenant_id) as repository:
        admin_scope(repository, tenant_id)
        return reset(FlowRepository(repository.connection, tenant_id, tool_slug), tool_slug)
