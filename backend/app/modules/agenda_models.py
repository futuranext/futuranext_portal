from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from ..schemas import Input

AGENDA_TZ = ZoneInfo("America/Sao_Paulo")
AgendaSlug = Literal["clinica", "barbearia"]
AppointmentStatus = Literal["scheduled", "confirmed", "cancelled", "completed", "no_show"]
SlotStatus = Literal["scheduled", "confirmed", "cancelled", "completed", "no_show", "blocked"]
SlotKind = Literal["appointment", "block"]
PaymentMethod = Literal["dinheiro", "pix", "debito", "credito"]
PAYMENT_METHODS: tuple[str, ...] = ("dinheiro", "pix", "debito", "credito")
BasisPoints = Annotated[int, Field(ge=0, le=10000, description="Percentual em pontos-base (4000 = 40%).")]
StaffName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=100)]
ServiceName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=120)]
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
Message = Annotated[str, StringConstraints(strip_whitespace=True, max_length=600)]
FAQ = Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)]
ACTIVE_APPOINTMENT_STATES = frozenset({"scheduled", "confirmed"})
NEXT_APPOINTMENT_STATES = {
    "scheduled": frozenset({"confirmed", "cancelled", "completed", "no_show"}),
    "confirmed": frozenset({"cancelled", "completed", "no_show"}),
    # Correções de quem atende: o cliente veio afinal, faltou ou o registro foi por engano.
    # Ao sair de "concluído", o pagamento é desfeito e os produtos voltam ao estoque.
    "completed": frozenset({"cancelled", "no_show"}),
    "no_show": frozenset({"completed", "cancelled"}),
    "cancelled": frozenset({"completed", "no_show"}),
}


def to_utc(value: datetime) -> datetime:
    try:
        if value.tzinfo is not None and value.utcoffset() is not None:
            return value.astimezone(UTC)
        earlier = value.replace(tzinfo=AGENDA_TZ, fold=0).astimezone(UTC)
        later = value.replace(tzinfo=AGENDA_TZ, fold=1).astimezone(UTC)
        if earlier != later or earlier.astimezone(AGENDA_TZ).replace(tzinfo=None) != value:
            raise ValueError("Horário local ambíguo ou inexistente; informe o deslocamento UTC.")
        return earlier
    except OverflowError as error:
        raise ValueError("Data fora do intervalo suportado.") from error


def day_boundary(day: date) -> datetime:
    """Primeiro instante do dia civil, inclusive em transições de horário de verão antigas."""
    midnight = datetime.combine(day, time.min)
    candidates = (midnight.replace(tzinfo=AGENDA_TZ, fold=fold).astimezone(UTC) for fold in (0, 1))
    return min(
        candidate for candidate in candidates if candidate.astimezone(AGENDA_TZ).date() >= day
    )


def same_day_interval(start: datetime, end: datetime) -> tuple[int, time, time] | None:
    local_start, local_end = start.astimezone(AGENDA_TZ), end.astimezone(AGENDA_TZ)
    if local_start.date() != local_end.date() or local_end.time() <= local_start.time():
        return None
    return local_start.weekday(), local_start.time(), local_end.time()


def report_range(begin: date | None, finish: date | None) -> tuple[date, date]:
    """Período do relatório de ocupação: padrão é o mês atual; até 366 dias (fim exclusivo)."""
    today = datetime.now(AGENDA_TZ).date()
    first = begin or today.replace(day=1)
    if finish is None:
        following = (first.replace(day=28) + timedelta(days=4)).replace(day=1)
        finish = following if begin is None else first + timedelta(days=31)
    if not timedelta(days=1) <= finish - first <= timedelta(days=366):
        raise ValueError("Escolha um período de 1 a 366 dias.")
    return first, finish


def week_range(begin: date | None, finish: date | None) -> tuple[date, date]:
    today = datetime.now(AGENDA_TZ).date()
    first = begin or today - timedelta(days=today.weekday())
    last = finish or first + timedelta(days=7)
    if not timedelta(days=1) <= last - first <= timedelta(days=31):
        raise ValueError("Escolha um período de 1 a 31 dias.")
    return first, last


def iso_timestamp(value: object) -> object:
    if isinstance(value, datetime):
        return value
    if not isinstance(value, str) or not 16 <= len(value) <= 40 or "T" not in value:
        raise ValueError("Informe uma data e hora no formato ISO 8601.")
    return value


LocalOrAwareDatetime = Annotated[
    datetime,
    Field(description="ISO 8601 com deslocamento ou horário local de São Paulo sem deslocamento."),
    BeforeValidator(iso_timestamp),
    AfterValidator(to_utc),
]
UtcDatetime = Annotated[AwareDatetime, AfterValidator(to_utc)]


def phone_number(value: object) -> str:
    """Telefone do cliente só com dígitos, com DDI: (11) 98888-7777 vira 5511988887777."""
    digits = "".join(char for char in str(value or "") if char.isdigit())
    if len(digits) in (10, 11) and not digits.startswith("55"):
        digits = "55" + digits
    if not 10 <= len(digits) <= 15 or digits.startswith("0"):
        raise ValueError("Informe o telefone com DDD, por exemplo (11) 98888-7777.")
    return digits


Phone = Annotated[str, BeforeValidator(phone_number)]


class ProfessionalInput(Input):
    name: StaffName
    active: bool = True
    commission_bp: BasisPoints = 0
    product_commission_bp: BasisPoints = 0


class Professional(ProfessionalInput):
    id: UUID


class ServiceInput(Input):
    name: ServiceName
    duration_minutes: int = Field(ge=5, le=480)
    price_cents: int = Field(ge=0, le=99999999)
    active: bool = True


class Service(ServiceInput):
    id: UUID


class OfferingInput(Input):
    name: ServiceName
    description: Message = ""
    price_cents: int = Field(ge=0, le=99999999)
    active: bool = True
    track_stock: bool = True
    min_stock: int = Field(0, ge=0, le=1000000)


class OfferingCreate(OfferingInput):
    stock_quantity: int = Field(0, ge=0, le=1000000, description="Saldo inicial.")


class Offering(OfferingInput):
    id: UUID
    stock_quantity: int


class StockChange(Input):
    change: int = Field(ge=-1000000, le=1000000, description="Entrada (positivo) ou ajuste (negativo).")

    @model_validator(mode="after")
    def not_zero(self) -> "StockChange":
        if self.change == 0:
            raise ValueError("Informe uma quantidade diferente de zero.")
        return self


class PaymentFees(Input):
    dinheiro: BasisPoints = 0
    pix: BasisPoints = 0
    debito: BasisPoints = 0
    credito: BasisPoints = 0


class PaymentInput(Input):
    payment_method: PaymentMethod


class ItemCreate(Input):
    offering_id: UUID
    quantity: int = Field(1, ge=1, le=999)
    request_id: UUID


class SlotItem(BaseModel):
    id: UUID
    offering_id: UUID
    quantity: int
    unit_price_cents: int


class ExtraServiceCreate(Input):
    service_id: UUID
    request_id: UUID


class SlotExtraService(BaseModel):
    id: UUID
    service_id: UUID
    price_cents: int


class HoursInput(Input):
    weekday: int = Field(ge=0, le=6, description="Segunda-feira é 0, domingo é 6.")
    opens_at: time
    closes_at: time
    active: bool = True

    @model_validator(mode="after")
    def validate_interval(self) -> "HoursInput":
        times = self.opens_at, self.closes_at
        if any(value.tzinfo or value.microsecond or value.second for value in times):
            raise ValueError("Use horas locais no formato HH:MM.")
        if self.opens_at >= self.closes_at:
            raise ValueError("O fim do expediente deve ser posterior ao início no mesmo dia.")
        return self


class HoursCreate(HoursInput):
    professional_id: UUID


class Hours(HoursCreate):
    id: UUID


class AppointmentCreate(Input):
    professional_id: UUID
    service_id: UUID
    starts_at: LocalOrAwareDatetime
    client_name: Label
    client_phone: Phone | None = None
    request_id: UUID

    @field_validator("client_phone", mode="before")
    @classmethod
    def blank_phone(cls, value: object) -> object:
        return None if value is None or str(value).strip() == "" else value


class AppointmentUpdate(Input):
    status: AppointmentStatus | None = None
    starts_at: LocalOrAwareDatetime | None = None

    @model_validator(mode="after")
    def requires_change(self) -> "AppointmentUpdate":
        if (self.status is None) == (self.starts_at is None):
            raise ValueError("Informe um novo horário ou estado por operação.")
        return self


class BlockCreate(Input):
    professional_id: UUID
    starts_at: LocalOrAwareDatetime
    ends_at: LocalOrAwareDatetime
    label: Label
    request_id: UUID

    @model_validator(mode="after")
    def requires_range(self) -> "BlockCreate":
        if not timedelta(minutes=1) <= self.ends_at - self.starts_at <= timedelta(days=31):
            raise ValueError("O bloqueio deve durar entre um minuto e 31 dias.")
        return self


class Slot(BaseModel):
    id: UUID
    professional_id: UUID
    service_id: UUID | None
    service_price_cents: int | None
    kind: SlotKind
    status: SlotStatus
    starts_at: UtcDatetime
    ends_at: UtcDatetime
    label: Label
    client_phone: str | None = None
    payment_method: PaymentMethod | None = None
    payment_fee_bp: int | None = None
    commission_bp: int | None = None
    product_commission_bp: int | None = None
    paid_at: UtcDatetime | None = None
    started_at: UtcDatetime | None = None
    wait_until: UtcDatetime | None = None
    items: list[SlotItem] = Field(default_factory=list)
    # Barber Manager: serviços extras da comanda (já somados em service_price_cents).
    extra_services: list[SlotExtraService] = Field(default_factory=list)


class Conversation(Input):
    greeting: Message = ""
    confirmation: Message = ""
    cancellation: Message = ""
    handoff: Message = ""
    faq: FAQ = ""
    minimum_notice_minutes: int = Field(0, ge=0, le=10080)
    booking_horizon_days: int = Field(90, ge=1, le=365)
    cancellation_notice_minutes: int = Field(0, ge=0, le=10080)


class Metrics(BaseModel):
    scheduled: int = 0
    confirmed: int = 0
    cancelled: int = 0
    completed: int = 0
    no_show: int = 0
    blocked: int = 0
    completed_amount_cents: int = 0


class Snapshot(BaseModel):
    timezone: Literal["America/Sao_Paulo"] = "America/Sao_Paulo"
    range_start: date
    range_end: date
    professionals: list[Professional]
    services: list[Service]
    offerings: list[Offering] = Field(default_factory=list)
    payment_fees: PaymentFees = Field(default_factory=PaymentFees)
    hours: list[Hours]
    slots: list[Slot]
    truncated: bool
    metrics: Metrics
    conversation: Conversation
    blocked_phones: list[str] = Field(default_factory=list)
    client_alerts: int = 0


class OccupancyRow(BaseModel):
    """Um barbeiro/profissional em um dia: tempo de expediente, reservado e bloqueado, em minutos."""

    day: date
    professional_id: UUID
    open_minutes: int = 0
    booked_minutes: int = 0
    blocked_minutes: int = 0
    appointments: int = 0
    completed: int = 0
    no_show: int = 0
    cancelled: int = 0
    completed_amount_cents: int = 0
    expected_amount_cents: int = 0


class ServiceUsage(BaseModel):
    """Atendimentos não cancelados de um serviço, por dia e profissional."""

    day: date
    professional_id: UUID
    service_id: UUID
    appointments: int = 0
    booked_minutes: int = 0
    completed_amount_cents: int = 0
    expected_amount_cents: int = 0


class NamedItem(BaseModel):
    id: UUID
    name: str
    active: bool


class Occupancy(BaseModel):
    timezone: Literal["America/Sao_Paulo"] = "America/Sao_Paulo"
    range_start: date
    range_end: date
    professionals: list[Professional]
    services: list[NamedItem] = Field(default_factory=list)
    rows: list[OccupancyRow]
    service_rows: list[ServiceUsage] = Field(default_factory=list)


def share(cents: int, basis_points: int) -> int:
    """Parte em centavos de um percentual em pontos-base, arredondada para o centavo mais próximo."""
    return (cents * basis_points + 5000) // 10000


def slot_amounts(service: int, products: int, fee_bp: int, commission_bp: int, product_commission_bp: int) -> dict:
    """Taxa da forma de pagamento e comissão do profissional sobre o valor já sem a taxa."""
    service_fee, product_fee = share(service, fee_bp), share(products, fee_bp)
    return {
        "fee_cents": service_fee + product_fee,
        "service_commission_cents": share(service - service_fee, commission_bp),
        "product_commission_cents": share(products - product_fee, product_commission_bp),
    }


class ClosingMethod(BaseModel):
    method: PaymentMethod
    appointments: int
    service_cents: int
    products_cents: int
    fee_cents: int
    net_cents: int


class ClosingProfessional(BaseModel):
    professional_id: UUID
    appointments: int
    service_cents: int
    products_cents: int
    fee_cents: int
    service_commission_cents: int
    product_commission_cents: int
    commission_cents: int


class ClosingPending(BaseModel):
    id: UUID
    professional_id: UUID
    status: AppointmentStatus
    starts_at: UtcDatetime
    label: Label
    service_cents: int
    products_cents: int


class Closing(BaseModel):
    """Fechamento do período: atendimentos concluídos e pagos, por forma de pagamento e por profissional."""

    timezone: Literal["America/Sao_Paulo"] = "America/Sao_Paulo"
    range_start: date
    range_end: date
    professionals: list[NamedItem]
    methods: list[ClosingMethod]
    by_professional: list[ClosingProfessional]
    pending: list[ClosingPending]


# --- Clientes: faltas e bloqueio ------------------------------------------------------------------

DEFAULT_NO_SHOW_LIMIT = 3


class ClientPhoneInput(Input):
    client_phone: Phone | None = None

    @field_validator("client_phone", mode="before")
    @classmethod
    def blank_phone(cls, value: object) -> object:
        return None if value is None or str(value).strip() == "" else value


class ClientBlockInput(Input):
    reason: Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)] = ""


class ClientPolicy(Input):
    no_show_limit: int = Field(DEFAULT_NO_SHOW_LIMIT, ge=1, le=20)


class ClientRow(BaseModel):
    phone: str
    name: str | None = None
    appointments: int = 0
    completed: int = 0
    no_show: int = 0
    cancelled: int = 0
    last_at: UtcDatetime | None = None
    blocked: bool = False
    reason: str = ""
    blocked_at: UtcDatetime | None = None
    over_limit: bool = False


class ClientsReport(BaseModel):
    no_show_limit: int
    alerts: int
    clients: list[ClientRow]
    truncated: bool = False
