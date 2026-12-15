import re
from datetime import date, datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator

from .fiscal_crypto import MAX_CERTIFICATE_BASE64, MAX_PASSWORD_BYTES

# "clinica": certificado e parâmetros da NFS-e por comanda do Clinic Manager.
ToolSlug = Literal["nfse", "nfse-consulta", "clinica"]
FiscalEnvironment = Literal["restrita", "producao"]
CertificateStatus = Literal["ausente", "vigente", "a_vencer", "vencido", "a_vigorar"]


def normalize_cnpj(value: str) -> str:
    compact = re.sub(r"[./\s-]", "", value)
    if not re.fullmatch(r"[A-Za-z0-9]{12}[0-9]{2}", compact):
        raise ValueError("Informe um CNPJ válido.")
    number = compact.upper()
    if len(set(number)) == 1:
        raise ValueError("Informe um CNPJ válido.")
    body = number[:12]
    for weights in (
        (5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2),
        (6, 5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2),
    ):
        remainder = (
            sum((ord(char) - 48) * weight for char, weight in zip(body, weights, strict=True)) % 11
        )
        body += str(11 - remainder if remainder >= 2 else 0)
    if body != number:
        raise ValueError("Os dígitos verificadores do CNPJ não conferem.")
    return body


class FiscalModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class EmissionSettings(FiscalModel):
    """Parâmetros da DPS. Os campos novos têm padrão para manter as configurações já gravadas."""

    environment: FiscalEnvironment = "restrita"
    issuer_cnpj: str = Field(max_length=24)
    municipal_registration: str = Field(default="", max_length=30)
    municipality_ibge: str = Field(pattern=r"^[0-9]{7}$")
    national_tax_code: str = Field(pattern=r"^[0-9]{6}$")
    municipal_tax_code: str = Field(default="", pattern=r"^(?:[0-9]{3})?$")
    nbs_code: str = Field(default="", pattern=r"^(?:[0-9]{9})?$")
    dps_series: str = Field(default="1", pattern=r"^[0-9]{1,5}$")
    service_description: str = Field(default="", max_length=1000)
    # Regime do prestador
    simples_option: Literal[1, 2, 3] = 1
    simples_regime: Literal[1, 2, 3] = 1
    special_regime: Literal[0, 1, 2, 3, 4, 5, 6, 9] = 0
    # ISSQN
    iss_taxation: Literal[1, 2, 3, 4] = 1
    iss_retention: Literal[1, 2, 3] = 1
    iss_rate: Decimal | None = Field(default=None, ge=0, le=100, decimal_places=2)
    # PIS/COFINS (vazio = não informar o grupo)
    piscofins_cst: str = Field(default="", pattern=r"^(?:[0-9]{2})?$")
    # Tributos aproximados (Lei 12.741)
    approx_tax_mode: Literal["nao_informar", "simples"] = "nao_informar"
    approx_tax_percent: Decimal = Field(default=Decimal(0), ge=0, le=100, decimal_places=2)
    # Competência e endereço do tomador
    competence_rule: Literal["emissao", "vencimento"] = "emissao"
    lookup_address: bool = True
    # IBS/CBS (Reforma Tributária)
    ibscbs_enabled: bool = False
    ibscbs_final_consumer: Literal[0, 1] = 1
    ibscbs_operation: str = Field(default="", pattern=r"^(?:[0-9]{6})?$")
    ibscbs_destination: Literal[0, 1] = 0
    ibscbs_cst: str = Field(default="", pattern=r"^(?:[0-9]{3})?$")
    ibscbs_class: str = Field(default="", pattern=r"^(?:[0-9]{6})?$")

    @field_validator("issuer_cnpj")
    @classmethod
    def normalize_issuer(cls, value: str) -> str:
        return normalize_cnpj(value)

    @model_validator(mode="after")
    def complete_groups(self) -> "EmissionSettings":
        if self.ibscbs_enabled and not (self.ibscbs_operation and self.ibscbs_cst and self.ibscbs_class):
            raise ValueError("Para informar o IBS/CBS, preencha o indicador da operação, o CST e a classificação.")
        return self


class ConsultationCompany(FiscalModel):
    cnpj: str = Field(max_length=24)
    name: str = Field(default="", max_length=100)
    active: bool = True

    @field_validator("cnpj")
    @classmethod
    def normalize_company(cls, value: str) -> str:
        return normalize_cnpj(value)


class ConsultationSettings(FiscalModel):
    environment: FiscalEnvironment = "restrita"
    companies: list[ConsultationCompany] = Field(max_length=100)

    @model_validator(mode="after")
    def unique_companies(self) -> "ConsultationSettings":
        cnpjs = [company.cnpj for company in self.companies]
        if len(cnpjs) != len(set(cnpjs)):
            raise ValueError("Cada CNPJ só pode aparecer uma vez.")
        return self


class CertificateUpload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    content_base64: SecretStr = Field(min_length=1, max_length=MAX_CERTIFICATE_BASE64)
    password: SecretStr = Field(max_length=MAX_PASSWORD_BYTES)


class CertificateView(FiscalModel):
    status: CertificateStatus
    not_before: datetime | None = None
    not_after: datetime | None = None
    updated_at: datetime | None = None
    days_remaining: int | None = None
    holder: str | None = None
    holder_cnpj: str | None = None


class FiscalView(FiscalModel):
    tool_slug: ToolSlug
    settings: EmissionSettings | ConsultationSettings | None
    certificate: CertificateView
    encryption_configured: bool
    mfa_verified: bool
    can_edit: bool = False
    next_dps_number: int | None = None


BatchStatus = Literal["pronto", "emitindo", "interrompido", "concluido", "descartado"]
EmissionStatus = Literal[
    "pendente", "invalida", "duplicada", "enviando", "emitida", "rejeitada", "verificar", "pulada"
]


class BatchUpload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    file_name: str = Field(min_length=1, max_length=200)
    content_base64: str = Field(min_length=1, max_length=7 * 1024 * 1024)


class DpsCounter(FiscalModel):
    next_number: int = Field(ge=1, le=999_999_999_999_999)


class EmissionView(FiscalModel):
    id: UUID
    batch_id: UUID
    row_number: int
    reference: str
    taker_document: str
    taker_name: str
    student_name: str
    amount: Decimal | None
    due_date: date | None
    competence: date | None
    status: EmissionStatus
    message: str
    dps_number: int | None
    nfse_number: str | None
    access_key: str | None
    issued_at: datetime | None
    has_xml: bool = False


class BatchView(FiscalModel):
    id: UUID
    file_name: str
    layout: Literal["ccp", "generico"]
    environment: FiscalEnvironment
    status: BatchStatus
    message: str | None
    skipped_rows: int
    stop_requested: bool
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    created_by_email: str | None = None
    running: bool = False
    counts: dict[str, int] = Field(default_factory=dict)
    total_amount: Decimal = Decimal(0)
    issued_amount: Decimal = Decimal(0)


class BatchDetail(BatchView):
    rows: list[EmissionView]
