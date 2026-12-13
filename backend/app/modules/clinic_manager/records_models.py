"""Contratos da fase 2: anamnese, prontuário, arquivos, pacotes e orçamentos."""

import re
from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StringConstraints, field_validator, model_validator

from .models import Strict

QuestionType = Literal["yes_no", "text", "choice"]
FileKind = Literal["before", "after", "photo", "consent", "document"]
FILE_TYPES = {"image/jpeg", "image/png", "image/webp", "application/pdf"}
MAX_FILE_BYTES = 5 * 1024 * 1024
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class Question(Strict):
    id: Annotated[str, StringConstraints(pattern=r"^[a-z0-9_]{1,40}$")]
    label: Label
    type: QuestionType = "yes_no"
    options: list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]] = Field(
        default_factory=list, max_length=20)
    required: bool = False
    # Para sim/não: "sim" gera alerta na ficha (ex.: gestante, alergia, marcapasso).
    alert: bool = False

    @model_validator(mode="after")
    def coherent(self):
        if self.type == "choice" and len(self.options) < 2:
            raise ValueError("Pergunta de escolha precisa de pelo menos duas opções.")
        if self.type != "choice":
            self.options = []
        return self


class TemplateInput(Strict):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=120)]
    questions: list[Question] = Field(min_length=1, max_length=80)
    valid_days: int = Field(365, ge=1, le=3650)
    active: bool = True

    @field_validator("questions")
    @classmethod
    def unique_ids(cls, value: list[Question]) -> list[Question]:
        if len({item.id for item in value}) != len(value):
            raise ValueError("Cada pergunta precisa de um identificador único.")
        return value


class FormInput(Strict):
    template_id: UUID
    answers: dict[Annotated[str, StringConstraints(pattern=r"^[a-z0-9_]{1,40}$")],
                  Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)]] = Field(max_length=80)
    client_acknowledged: bool = False


class NoteInput(Strict):
    body: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=10000)]
    appointment_id: UUID | None = None


class FileInput(Strict):
    kind: FileKind
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    content_type: str
    content_base64: Annotated[str, StringConstraints(max_length=((MAX_FILE_BYTES + 2) // 3) * 4 + 4)]
    appointment_id: UUID | None = None

    @field_validator("content_type")
    @classmethod
    def allowed(cls, value: str) -> str:
        if value not in FILE_TYPES:
            raise ValueError("Envie JPG, PNG, WEBP ou PDF.")
        return value

    @field_validator("content_base64")
    @classmethod
    def clean(cls, value: str) -> str:
        return re.sub(r"^data:[^,]*,", "", value.strip())


class PackageInput(Strict):
    client_id: UUID
    procedure_id: UUID
    sessions_total: int = Field(ge=1, le=60)
    price_cents: int = Field(ge=0, le=999_999_999)
    expires_on: date | None = None
    notes: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] = ""


class PackageUpdate(Strict):
    status: Literal["active", "cancelled"] | None = None
    expires_on: date | None = None
    notes: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None = None


class BudgetItem(Strict):
    procedure_id: UUID
    sessions: int = Field(1, ge=1, le=60)
    unit_price_cents: int = Field(ge=0, le=99_999_999)


class BudgetInput(Strict):
    client_id: UUID
    valid_until: date
    discount_cents: int = Field(0, ge=0, le=99_999_999)
    notes: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)] = ""
    items: list[BudgetItem] = Field(min_length=1, max_length=30)

    @model_validator(mode="after")
    def discount(self):
        if self.discount_cents > sum(item.sessions * item.unit_price_cents for item in self.items):
            raise ValueError("O desconto é maior que o total do orçamento.")
        return self


def form_alerts(questions: list[dict], answers: dict[str, str]) -> tuple[list[str], list[str]]:
    """Devolve (pendências obrigatórias, alertas) da ficha."""
    missing, alerts = [], []
    for question in questions:
        answer = (answers.get(question["id"]) or "").strip()
        if question.get("required") and not answer:
            missing.append(question["label"])
        if question["type"] == "yes_no" and answer and answer not in ("sim", "nao"):
            raise ValueError(f"Responda sim ou não: {question['label']}")
        if question["type"] == "choice" and answer and answer not in question.get("options", []):
            raise ValueError(f"Opção inválida: {question['label']}")
        if question.get("alert") and answer == "sim":
            alerts.append(question["label"][:200])
    return missing, alerts


def split_discount(totals: list[int], discount: int) -> list[int]:
    """Reparte o desconto entre os itens, proporcional ao valor, sem perder centavos."""
    total = sum(totals)
    if not total or not discount:
        return [0] * len(totals)
    shares = [discount * value // total for value in totals]
    for index in sorted(range(len(totals)), key=lambda i: -totals[i])[: discount - sum(shares)]:
        shares[index] += 1
    return shares
