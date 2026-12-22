"""Contratos da API do Clinic Manager (fase 1: cadastros, clientes e agenda)."""

import re
from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

CLINIC_TZ = ZoneInfo("America/Sao_Paulo")
SLUG = "clinica"

AppointmentStatus = Literal["scheduled", "confirmed", "checked_in", "completed", "cancelled", "no_show"]
FINAL_STATES = frozenset({"completed", "cancelled", "no_show"})
NEXT_STATES: dict[str, frozenset[str]] = {
    "scheduled": frozenset({"confirmed", "checked_in", "cancelled", "no_show"}),
    "confirmed": frozenset({"checked_in", "cancelled", "no_show"}),
    "checked_in": frozenset({"completed", "cancelled"}),
}
# Estados que exigem o horário de início já alcançado.
NEEDS_START = frozenset({"completed", "no_show"})


def _digits(value: str | None) -> str | None:
    if value is None:
        return None
    digits = re.sub(r"\D", "", value)
    return digits or None


def phone_number(value: str | None) -> str | None:
    digits = _digits(value)
    if digits is None:
        return None
    if len(digits) in (10, 11):
        digits = "55" + digits
    if not 12 <= len(digits) <= 15:
        raise ValueError("Informe o telefone com DDD.")
    return digits


def cpf_number(value: str | None) -> str | None:
    digits = _digits(value)
    if digits is None:
        return None
    if len(digits) != 11 or len(set(digits)) == 1:
        raise ValueError("CPF inválido.")
    for size in (9, 10):
        total = sum(int(digit) * weight for digit, weight in zip(digits[:size], range(size + 1, 1, -1), strict=True))
        check = (total * 10) % 11 % 10
        if check != int(digits[size]):
            raise ValueError("CPF inválido.")
    return digits


def email_address(value: str | None) -> str | None:
    if value is None or not value.strip():
        return None
    value = value.strip().lower()
    if not re.fullmatch(r"[^@\s]{1,64}@[^@\s]{1,255}\.[^@\s]{2,}", value):
        raise ValueError("E-mail inválido.")
    return value


Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=120)]
ShortText = Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)]
LongText = Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)]
Phone = Annotated[str | None, AfterValidator(phone_number)]
Cpf = Annotated[str | None, AfterValidator(cpf_number)]
Email = Annotated[str | None, AfterValidator(email_address)]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --- Cadastros -------------------------------------------------------------------------------

class UnitInput(Strict):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=100)]
    address: Annotated[str, StringConstraints(strip_whitespace=True, max_length=300)] = ""
    phone: Phone = None
    active: bool = True


class RoomInput(Strict):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    unit_id: UUID | None = None
    active: bool = True


class EquipmentInput(RoomInput):
    next_maintenance: date | None = None


class ProfessionalInput(Strict):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=100)]
    specialty: ShortText = ""
    council_registration: Annotated[str, StringConstraints(strip_whitespace=True, max_length=40)] = ""
    phone: Phone = None
    email: Email = None
    commission_bp: int = Field(0, ge=0, le=10000)
    active: bool = True
    # Usuário do portal que é este profissional (acessa o prontuário).
    user_id: UUID | None = None
    procedure_ids: list[UUID] = Field(default_factory=list, max_length=300)


class ProcedureInput(Strict):
    name: Name
    category: Annotated[str, StringConstraints(strip_whitespace=True, max_length=60)] = ""
    description: LongText = ""
    duration_minutes: int = Field(ge=5, le=480)
    price_cents: int = Field(ge=0, le=99_999_999)
    needs_room: bool = False
    equipment_id: UUID | None = None
    recommended_sessions: int = Field(1, ge=1, le=60)
    session_interval_days: int = Field(0, ge=0, le=365)
    requires_anamnesis: bool = False
    preparation: LongText = ""
    aftercare: LongText = ""
    online_booking: bool = True
    active: bool = True
    professional_ids: list[UUID] = Field(default_factory=list, max_length=300)


class HoursInput(Strict):
    professional_id: UUID
    unit_id: UUID | None = None
    weekday: int = Field(ge=0, le=6)
    opens_at: time
    closes_at: time
    active: bool = True

    @model_validator(mode="after")
    def ordered(self):
        if self.opens_at >= self.closes_at:
            raise ValueError("O fim do expediente deve ser depois do início.")
        return self


class Settings(Strict):
    minimum_notice_minutes: int = Field(60, ge=0, le=10080)
    booking_horizon_days: int = Field(90, ge=1, le=365)
    cancellation_notice_minutes: int = Field(1440, ge=0, le=10080)
    slot_step_minutes: Literal[5, 10, 15, 20, 30, 60] = 15


MAPS_HOST = re.compile(r"(?:[a-z0-9-]+\.)*(?:google\.[a-z.]{2,10}|goo\.gl|g\.page|g\.co)")


def maps_link(value: str) -> str:
    value = value.strip()
    if not value:
        return ""
    match = re.fullmatch(r"https://([^/?#\s]+)[^\s]*", value)
    if not match or not MAPS_HOST.fullmatch(match.group(1).lower()):
        raise ValueError("Cole o link de compartilhamento do Google Maps (começa com https://maps.app.goo.gl/ ou https://www.google.com/maps/).")
    return value


def instagram_handle(value: str) -> str:
    value = value.strip()
    if not value:
        return ""
    match = re.fullmatch(r"(?:https?://)?(?:www\.)?instagram\.com/([A-Za-z0-9._]{1,30})/?(?:\?\S*)?", value)
    handle = match.group(1) if match else value.removeprefix("@")
    if not re.fullmatch(r"[A-Za-z0-9._]{1,30}", handle):
        raise ValueError("Instagram: informe o @ da clínica (ex.: @minhaclinica) ou o link do perfil.")
    return f"@{handle}"


def site_link(value: str) -> str:
    value = value.strip()
    if not value:
        return ""
    if not re.match(r"https?://", value):
        value = f"https://{value}"
    if not re.fullmatch(r"https?://[^\s/?#]+\.[^\s/?#]{2,}[^\s]*", value):
        raise ValueError("Site inválido.")
    return value


class ClinicContact(Strict):
    """Dados da clínica para os clientes: vão nas mensagens do WhatsApp e no atendente virtual."""
    address: Annotated[str, StringConstraints(strip_whitespace=True, max_length=300)] = ""
    maps_url: Annotated[str, StringConstraints(max_length=500), AfterValidator(maps_link)] = ""
    phone: Annotated[str, StringConstraints(strip_whitespace=True, max_length=40)] = ""
    instagram: Annotated[str, StringConstraints(max_length=100), AfterValidator(instagram_handle)] = ""
    website: Annotated[str, StringConstraints(max_length=290), AfterValidator(site_link)] = ""
    email: Annotated[str, StringConstraints(max_length=320),
                     AfterValidator(lambda value: email_address(value) or "")] = ""
    directions: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] = ""


# --- Clientes --------------------------------------------------------------------------------

class ClientInput(Strict):
    full_name: Name
    social_name: Annotated[str, StringConstraints(strip_whitespace=True, max_length=120)] = ""
    phone: Phone = None
    email: Email = None
    birth_date: date | None = None
    cpf: Cpf = None
    gender: Literal["", "feminino", "masculino", "outro", "nao_informar"] = ""
    address: Annotated[str, StringConstraints(strip_whitespace=True, max_length=300)] = ""
    referral_source: Annotated[str, StringConstraints(strip_whitespace=True, max_length=80)] = ""
    notes: Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)] = ""
    whatsapp_opt_in: bool = False
    email_opt_in: bool = False
    active: bool = True

    @model_validator(mode="after")
    def reachable(self):
        if self.birth_date and not date(1900, 1, 2) <= self.birth_date <= datetime.now(CLINIC_TZ).date():
            raise ValueError("Data de nascimento inválida.")
        if self.whatsapp_opt_in and not self.phone:
            raise ValueError("Informe o telefone para autorizar mensagens pelo WhatsApp.")
        if self.email_opt_in and not self.email:
            raise ValueError("Informe o e-mail para autorizar mensagens por e-mail.")
        return self


# --- Agenda ----------------------------------------------------------------------------------

class AppointmentCreate(Strict):
    request_id: UUID
    client_id: UUID
    procedure_id: UUID
    professional_id: UUID
    starts_at: datetime
    room_id: UUID | None = None
    equipment_id: UUID | None = None
    unit_id: UUID | None = None
    fit_in: bool = False
    notes: LongText = ""
    # Sessão de um pacote já vendido: o atendimento sai com valor zero.
    package_id: UUID | None = None
    # Outro procedimento no mesmo atendimento: qualquer horário do grupo (mesmo cliente); uma comanda só.
    group_id: UUID | None = None


class AppointmentUpdate(Strict):
    status: AppointmentStatus | None = None
    starts_at: datetime | None = None
    professional_id: UUID | None = None
    room_id: UUID | None = None
    cancel_reason: Annotated[str, StringConstraints(strip_whitespace=True, max_length=300)] = ""
    notes: LongText | None = None
    fit_in: bool = False

    @model_validator(mode="after")
    def something(self):
        if self.status is None and self.starts_at is None and self.professional_id is None \
                and self.room_id is None and self.notes is None:
            raise ValueError("Nada para alterar.")
        return self


class BlockCreate(Strict):
    request_id: UUID
    label: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    starts_at: datetime
    ends_at: datetime
    professional_id: UUID | None = None
    room_id: UUID | None = None
    equipment_id: UUID | None = None

    @model_validator(mode="after")
    def target(self):
        if not (self.professional_id or self.room_id or self.equipment_id):
            raise ValueError("Escolha o profissional, a sala ou o equipamento bloqueado.")
        if self.ends_at <= self.starts_at:
            raise ValueError("O fim do bloqueio deve ser depois do início.")
        if aware(self.ends_at) - aware(self.starts_at) > timedelta(days=31):
            raise ValueError("Um bloqueio dura no máximo 31 dias.")
        return self


def aware(value: datetime) -> datetime:
    """Datas sem fuso são horário de Brasília; o banco guarda UTC."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=CLINIC_TZ)
    return value.astimezone(UTC).replace(second=0, microsecond=0)


def day_range(first: date | None, last: date | None) -> tuple[date, date]:
    today = datetime.now(CLINIC_TZ).date()
    first = first or today - timedelta(days=today.weekday())
    last = last or first + timedelta(days=7)
    if last <= first or (last - first).days > 31:
        raise ValueError("Escolha um período de 1 a 31 dias.")
    return first, last


def local_bounds(first: date, last: date) -> tuple[datetime, datetime]:
    start = datetime.combine(first, time(0), CLINIC_TZ).astimezone(UTC)
    end = datetime.combine(last, time(0), CLINIC_TZ).astimezone(UTC)
    return start, end
