"""Rotas da fase 2 do Clinic Manager: prontuário, anamnese, arquivos, pacotes e orçamentos.

Dados de saúde só para administrador e profissionais ligados ao usuário (RLS can_clinical).
Arquivos são cifrados com AES-GCM (chave mestra da plataforma, associada à empresa e ao arquivo).
"""

import base64
import binascii
import json
import secrets
from datetime import date, datetime, timedelta
from typing import Annotated, Any
from uuid import UUID, uuid4

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import APIRouter, HTTPException, Query, Request, Response
from sqlalchemy import text

from ...dependencies import CurrentUser, Data
from ..fiscal_crypto import master_key
from .models import CLINIC_TZ
from .records_models import (
    MAX_FILE_BYTES,
    BudgetInput,
    FileInput,
    FormInput,
    NoteInput,
    PackageInput,
    PackageUpdate,
    TemplateInput,
    form_alerts,
    split_discount,
)
from .repository import ClinicRepository, Record
from .routes import clinic, require

router = APIRouter(prefix="/api/v1/tenants/{tenant_id}/clinic", tags=["Clinic Manager"])
ENVELOPE = b"\x01"


def _rows(repo: ClinicRepository, query: str, **params: Any) -> list[Record]:
    return repo._all(query, **params)


def _row(repo: ClinicRepository, query: str, **params: Any) -> Record | None:
    return repo._one(query, **params)


def clinical_access(repo: ClinicRepository) -> bool:
    return bool(repo.connection.execute(text("SELECT clinic_manager.can_clinical(:tenant)"),
                                        {"tenant": repo.tenant}).scalar())


def require_clinical(repo: ClinicRepository) -> None:
    if not clinical_access(repo):
        raise HTTPException(403, "Somente profissionais e o administrador da clínica acessam o prontuário.")


def my_professional(repo: ClinicRepository) -> UUID | None:
    row = _row(repo, "SELECT id FROM clinic_manager.professionals WHERE tenant_id = :tenant AND user_id = :actor "
                     "AND active", actor=repo.actor)
    return row["id"] if row else None


# --- Usuários da empresa (para ligar profissionais) ----------------------------------------------

@router.get("/members")
def members(tenant_id: UUID, database: Data, identity: CurrentUser) -> list[dict]:
    with clinic(database, identity, tenant_id, admin=True) as repo:
        return [dict(row) for row in repo.connection.execute(text("""
            SELECT member.user_id, profile.email, member.role
            FROM futuranext.organization_memberships member
            JOIN futuranext.profiles profile USING (user_id)
            WHERE member.tenant_id = :tenant AND member.active ORDER BY profile.email
        """), {"tenant": tenant_id}).mappings()]


# --- Anamnese ------------------------------------------------------------------------------------

@router.get("/anamnesis-templates")
def templates(tenant_id: UUID, database: Data, identity: CurrentUser) -> list[dict]:
    with clinic(database, identity, tenant_id) as repo:
        return _rows(repo, """SELECT id, name, questions, version, valid_days, active FROM clinic_manager.anamnesis_templates
                              WHERE tenant_id = :tenant ORDER BY active DESC, lower(name)""")


@router.post("/anamnesis-templates", status_code=201)
def create_template(tenant_id: UUID, body: TemplateInput, database: Data, identity: CurrentUser) -> dict:
    with clinic(database, identity, tenant_id, admin=True) as repo:
        return _row(repo, """
            INSERT INTO clinic_manager.anamnesis_templates (tenant_id, name, questions, valid_days, active)
            VALUES (:tenant, :name, CAST(:questions AS jsonb), :valid_days, :active)
            RETURNING id, name, questions, version, valid_days, active
        """, name=body.name, questions=json.dumps([item.model_dump() for item in body.questions]),
            valid_days=body.valid_days, active=body.active)


@router.put("/anamnesis-templates/{template_id}")
def update_template(tenant_id: UUID, template_id: UUID, body: TemplateInput, database: Data,
                    identity: CurrentUser) -> dict:
    with clinic(database, identity, tenant_id, admin=True) as repo:
        return require(_row(repo, """
            UPDATE clinic_manager.anamnesis_templates
            SET name = :name, valid_days = :valid_days, active = :active, updated_at = now(),
                version = version + CASE WHEN questions = CAST(:questions AS jsonb) THEN 0 ELSE 1 END,
                questions = CAST(:questions AS jsonb)
            WHERE tenant_id = :tenant AND id = :id
            RETURNING id, name, questions, version, valid_days, active
        """, id=template_id, name=body.name, questions=json.dumps([item.model_dump() for item in body.questions]),
            valid_days=body.valid_days, active=body.active), "Modelo de anamnese")


@router.post("/clients/{client_id}/anamnesis", status_code=201)
def fill_form(tenant_id: UUID, client_id: UUID, body: FormInput, database: Data, identity: CurrentUser) -> dict:
    with clinic(database, identity, tenant_id) as repo:
        require_clinical(repo)
        require(repo.client(client_id), "Cliente")
        template = require(_row(repo, """SELECT id, questions, version, valid_days, active
            FROM clinic_manager.anamnesis_templates WHERE tenant_id = :tenant AND id = :id""", id=body.template_id),
            "Modelo de anamnese")
        if not template["active"]:
            raise HTTPException(409, "Este modelo de anamnese está inativo.")
        known = {question["id"] for question in template["questions"]}
        answers = {key: value for key, value in body.answers.items() if key in known}
        try:
            missing, alerts = form_alerts(template["questions"], answers)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        if missing:
            raise HTTPException(422, "Responda as perguntas obrigatórias: " + "; ".join(missing[:5]))
        valid_until = datetime.now(CLINIC_TZ).date() + timedelta(days=template["valid_days"])
        return _row(repo, """
            INSERT INTO clinic_manager.anamnesis_forms (tenant_id, client_id, template_id, template_version, questions,
                answers, alerts, client_acknowledged, valid_until, filled_by)
            VALUES (:tenant, :client, :template, :version, CAST(:questions AS jsonb), CAST(:answers AS jsonb),
                CAST(:alerts AS text[]), :ack, :valid_until, :actor)
            RETURNING id, template_id, template_version, questions, answers, alerts, client_acknowledged, valid_until,
                created_at
        """, client=client_id, template=template["id"], version=template["version"],
            questions=json.dumps(template["questions"]), answers=json.dumps(answers), alerts=alerts,
            ack=body.client_acknowledged, valid_until=valid_until, actor=repo.actor)


# --- Prontuário ----------------------------------------------------------------------------------

@router.get("/clients/{client_id}/clinical")
def clinical_record(tenant_id: UUID, client_id: UUID, database: Data, identity: CurrentUser) -> dict:
    with clinic(database, identity, tenant_id) as repo:
        require_clinical(repo)
        require(repo.client(client_id), "Cliente")
        return {
            "forms": _rows(repo, """SELECT form.id, form.template_id, template.name AS template_name, form.template_version,
                    form.questions, form.answers, form.alerts, form.client_acknowledged, form.valid_until, form.created_at
                FROM clinic_manager.anamnesis_forms form
                JOIN clinic_manager.anamnesis_templates template
                  ON template.tenant_id = form.tenant_id AND template.id = form.template_id
                WHERE form.tenant_id = :tenant AND form.client_id = :client ORDER BY form.created_at DESC LIMIT 50""",
                client=client_id),
            "notes": _rows(repo, """SELECT note.id, note.appointment_id, note.professional_id, person.name AS professional,
                    note.body, note.created_at
                FROM clinic_manager.clinical_notes note
                LEFT JOIN clinic_manager.professionals person
                  ON person.tenant_id = note.tenant_id AND person.id = note.professional_id
                WHERE note.tenant_id = :tenant AND note.client_id = :client ORDER BY note.created_at DESC LIMIT 300""",
                client=client_id),
            "files": _rows(repo, """SELECT id, appointment_id, kind, title, content_type, size_bytes, created_at
                FROM clinic_manager.client_files
                WHERE tenant_id = :tenant AND client_id = :client AND removed_at IS NULL
                ORDER BY created_at DESC LIMIT 300""", client=client_id),
        }


def _appointment_of(repo: ClinicRepository, client_id: UUID, appointment_id: UUID | None) -> None:
    if appointment_id is None:
        return
    item = repo.appointment(appointment_id)
    if item is None or item["client_id"] != client_id:
        raise HTTPException(422, "O atendimento não é deste cliente.")


@router.post("/clients/{client_id}/notes", status_code=201)
def add_note(tenant_id: UUID, client_id: UUID, body: NoteInput, database: Data, identity: CurrentUser) -> dict:
    with clinic(database, identity, tenant_id) as repo:
        require_clinical(repo)
        require(repo.client(client_id), "Cliente")
        _appointment_of(repo, client_id, body.appointment_id)
        return _row(repo, """
            INSERT INTO clinic_manager.clinical_notes (tenant_id, client_id, appointment_id, professional_id, body, author_id)
            VALUES (:tenant, :client, :appointment, :professional, :body, :actor)
            RETURNING id, appointment_id, professional_id, body, created_at
        """, client=client_id, appointment=body.appointment_id, professional=my_professional(repo), body=body.body,
            actor=repo.actor)


# --- Arquivos ------------------------------------------------------------------------------------

def _key(request: Request) -> bytes:
    secret = request.app.state.settings.fiscal_master_key
    key = master_key(secret.get_secret_value() if secret else None)
    if key is None:
        raise HTTPException(503, "O armazenamento protegido de arquivos não está configurado.")
    return key


def _aad(tenant_id: UUID, file_id: UUID) -> bytes:
    return b"futuranext:clinic:file:v1:" + tenant_id.bytes + b":" + file_id.bytes


MAGIC = {"image/jpeg": (b"\xff\xd8\xff",), "image/png": (b"\x89PNG\r\n\x1a\n",), "image/webp": (b"RIFF",),
         "application/pdf": (b"%PDF-",)}


@router.post("/clients/{client_id}/files", status_code=201)
def upload_file(tenant_id: UUID, client_id: UUID, body: FileInput, request: Request, database: Data,
                identity: CurrentUser) -> dict:
    key = _key(request)
    try:
        content = base64.b64decode(body.content_base64, validate=True)
    except (ValueError, binascii.Error) as error:
        raise HTTPException(422, "Arquivo inválido.") from error
    if not content or len(content) > MAX_FILE_BYTES:
        raise HTTPException(413, "O arquivo deve ter até 5 MB.")
    if not content.startswith(MAGIC[body.content_type]) or (body.content_type == "image/webp" and content[8:12] != b"WEBP"):
        raise HTTPException(422, "O conteúdo não corresponde ao tipo do arquivo.")
    file_id = uuid4()
    nonce = secrets.token_bytes(12)
    sealed = ENVELOPE + nonce + AESGCM(key).encrypt(nonce, content, _aad(tenant_id, file_id))
    with clinic(database, identity, tenant_id) as repo:
        require_clinical(repo)
        require(repo.client(client_id), "Cliente")
        _appointment_of(repo, client_id, body.appointment_id)
        return _row(repo, """
            INSERT INTO clinic_manager.client_files (id, tenant_id, client_id, appointment_id, kind, title, content_type,
                size_bytes, sealed, uploaded_by)
            VALUES (:id, :tenant, :client, :appointment, :kind, :title, :type, :size, :sealed, :actor)
            RETURNING id, appointment_id, kind, title, content_type, size_bytes, created_at
        """, id=file_id, client=client_id, appointment=body.appointment_id, kind=body.kind, title=body.title,
            type=body.content_type, size=len(content), sealed=sealed, actor=repo.actor)


@router.get("/files/{file_id}")
def download_file(tenant_id: UUID, file_id: UUID, request: Request, database: Data, identity: CurrentUser) -> Response:
    key = _key(request)
    with clinic(database, identity, tenant_id) as repo:
        require_clinical(repo)
        item = require(_row(repo, """SELECT id, title, content_type, sealed FROM clinic_manager.client_files
                                     WHERE tenant_id = :tenant AND id = :id AND removed_at IS NULL""", id=file_id),
                       "Arquivo")
    sealed = bytes(item["sealed"])
    try:
        if sealed[:1] != ENVELOPE:
            raise InvalidTag
        content = AESGCM(key).decrypt(sealed[1:13], sealed[13:], _aad(tenant_id, file_id))
    except InvalidTag as error:
        raise HTTPException(500, "Não foi possível abrir o arquivo.") from error
    return Response(content, media_type=item["content_type"], headers={
        "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
        "Content-Disposition": f"inline; filename=\"arquivo-{file_id}\"",
    })


@router.delete("/files/{file_id}", status_code=204)
def remove_file(tenant_id: UUID, file_id: UUID, database: Data, identity: CurrentUser) -> None:
    with clinic(database, identity, tenant_id, admin=True) as repo:
        require(_row(repo, """UPDATE clinic_manager.client_files SET removed_at = now(), sealed = '\\x'::bytea
                              WHERE tenant_id = :tenant AND id = :id AND removed_at IS NULL RETURNING id""", id=file_id),
                "Arquivo")


# --- Pacotes -------------------------------------------------------------------------------------

PACKAGE_SELECT = """
    SELECT package.id, package.client_id, package.procedure_id, procedure.name AS procedure, package.budget_id,
           package.sessions_total, package.price_cents, package.expires_on, package.status, package.notes,
           package.created_at, package.sale_id, package.subscription_id,
           count(item.id) FILTER (WHERE item.status IN ('completed', 'no_show')) + coalesce((
               SELECT sum(used.quantity) FROM clinic_manager.sale_items used
               JOIN clinic_manager.sales used_sale ON used_sale.tenant_id = used.tenant_id AND used_sale.id = used.sale_id
               WHERE used.tenant_id = package.tenant_id AND used.session_package_id = package.id
                 AND used_sale.status <> 'cancelled'), 0)::int AS sessions_used,
           count(item.id) FILTER (WHERE item.status IN ('scheduled', 'confirmed', 'checked_in')) AS sessions_booked
    FROM clinic_manager.packages package
    JOIN clinic_manager.procedures procedure ON procedure.tenant_id = package.tenant_id AND procedure.id = package.procedure_id
    LEFT JOIN clinic_manager.appointments item ON item.tenant_id = package.tenant_id AND item.package_id = package.id
    WHERE package.tenant_id = :tenant {where}
    GROUP BY package.id, procedure.name
    ORDER BY package.created_at DESC
"""


def packages_of(repo: ClinicRepository, client_id: UUID) -> list[Record]:
    rows = _rows(repo, PACKAGE_SELECT.format(where="AND package.client_id = :client"), client=client_id)
    for row in rows:
        row["sessions_left"] = row["sessions_total"] - row["sessions_used"] - row["sessions_booked"]
    return rows


def usable_package(repo: ClinicRepository, client_id: UUID, procedure_id: UUID, on_day: date,
                   quantity: int = 1) -> Record | None:
    """Pacote ou pré-venda do cliente com sessões livres para o procedimento (o que vence primeiro)."""
    options = [row for row in packages_of(repo, client_id)
               if row["procedure_id"] == procedure_id and row["status"] == "active" and row["sessions_left"] >= quantity
               and (row["expires_on"] is None or row["expires_on"] >= on_day)]
    options.sort(key=lambda row: (row["expires_on"] or date.max, row["created_at"]))
    return options[0] if options else None


def package_for_booking(repo: ClinicRepository, package_id: UUID, client_id: UUID, procedure_id: UUID,
                        starts_on: date) -> Record:
    """Confere o pacote antes de reservar uma sessão (com a trava da empresa já tomada)."""
    found = _rows(repo, PACKAGE_SELECT.format(where="AND package.id = :id"), id=package_id)
    if not found:
        raise HTTPException(404, "Pacote não encontrado.")
    package = found[0]
    if package["client_id"] != client_id or package["procedure_id"] != procedure_id:
        raise HTTPException(409, "O pacote é de outro cliente ou de outro procedimento.")
    if package["status"] != "active":
        raise HTTPException(409, "Este pacote foi cancelado.")
    if package["expires_on"] and starts_on > package["expires_on"]:
        raise HTTPException(409, "O pacote vence antes desta data.")
    if package["sessions_total"] - package["sessions_used"] - package["sessions_booked"] <= 0:
        raise HTTPException(409, "O pacote não tem sessões disponíveis.")
    return package


@router.get("/clients/{client_id}/packages")
def client_packages(tenant_id: UUID, client_id: UUID, database: Data, identity: CurrentUser) -> list[dict]:
    with clinic(database, identity, tenant_id) as repo:
        require(repo.client(client_id), "Cliente")
        return packages_of(repo, client_id)


def _insert_package(repo: ClinicRepository, values: Record) -> Record:
    return _row(repo, """
        INSERT INTO clinic_manager.packages (tenant_id, client_id, procedure_id, budget_id, sessions_total, price_cents,
            expires_on, notes, created_by)
        VALUES (:tenant, :client_id, :procedure_id, :budget_id, :sessions_total, :price_cents, :expires_on, :notes, :actor)
        RETURNING id
    """, actor=repo.actor, **values)


@router.post("/packages", status_code=201)
def sell_package(tenant_id: UUID, body: PackageInput, database: Data, identity: CurrentUser) -> dict:
    with clinic(database, identity, tenant_id) as repo:
        require(repo.client(body.client_id), "Cliente")
        require(repo.catalog_item("procedures", body.procedure_id), "Procedimento")
        created = _insert_package(repo, {**body.model_dump(), "budget_id": None})
        return next(item for item in packages_of(repo, body.client_id) if item["id"] == created["id"])


@router.patch("/packages/{package_id}")
def update_package(tenant_id: UUID, package_id: UUID, body: PackageUpdate, database: Data,
                   identity: CurrentUser) -> dict:
    values = body.model_dump(exclude_unset=True)
    if not values:
        raise HTTPException(422, "Nada para alterar.")
    with clinic(database, identity, tenant_id) as repo:
        if values.get("status") == "cancelled" and _row(repo, """SELECT 1 AS busy FROM clinic_manager.appointments
                WHERE tenant_id = :tenant AND package_id = :id AND status IN ('scheduled', 'confirmed', 'checked_in') LIMIT 1""",
                id=package_id):
            raise HTTPException(409, "Cancele ou desvincule as sessões agendadas antes de cancelar o pacote.")
        sets = ", ".join(f"{name} = :{name}" for name in values)
        row = require(_row(repo, f"UPDATE clinic_manager.packages SET {sets} WHERE tenant_id = :tenant AND id = :id "
                                 "RETURNING client_id", id=package_id, **values), "Pacote")
        return next(item for item in packages_of(repo, row["client_id"]) if item["id"] == package_id)


# --- Orçamentos ----------------------------------------------------------------------------------

def _budgets(repo: ClinicRepository, where: str = "", **params: Any) -> list[Record]:
    budgets = _rows(repo, f"""
        SELECT budget.id, budget.client_id, client.full_name AS client_name, budget.status, budget.valid_until,
               budget.discount_cents, budget.notes, budget.created_at, budget.decided_at
        FROM clinic_manager.budgets budget
        JOIN clinic_manager.clients client ON client.tenant_id = budget.tenant_id AND client.id = budget.client_id
        WHERE budget.tenant_id = :tenant {where} ORDER BY budget.created_at DESC LIMIT 200
    """, **params)
    if not budgets:
        return budgets
    items = _rows(repo, """
        SELECT item.id, item.budget_id, item.procedure_id, procedure.name AS procedure, item.sessions, item.unit_price_cents
        FROM clinic_manager.budget_items item
        JOIN clinic_manager.procedures procedure ON procedure.tenant_id = item.tenant_id AND procedure.id = item.procedure_id
        WHERE item.tenant_id = :tenant AND item.budget_id = ANY(CAST(:ids AS uuid[])) ORDER BY procedure.name
    """, ids=[str(budget["id"]) for budget in budgets])
    today = datetime.now(CLINIC_TZ).date()
    for budget in budgets:
        budget["items"] = [item for item in items if item["budget_id"] == budget["id"]]
        gross = sum(item["sessions"] * item["unit_price_cents"] for item in budget["items"])
        budget["total_cents"] = gross - budget["discount_cents"]
        budget["expired"] = budget["status"] == "open" and budget["valid_until"] < today
    return budgets


@router.get("/budgets")
def list_budgets(tenant_id: UUID, database: Data, identity: CurrentUser,
                 client_id: Annotated[UUID | None, Query()] = None) -> list[dict]:
    with clinic(database, identity, tenant_id) as repo:
        if client_id:
            return _budgets(repo, "AND budget.client_id = :client", client=client_id)
        return _budgets(repo)


@router.post("/budgets", status_code=201)
def create_budget(tenant_id: UUID, body: BudgetInput, database: Data, identity: CurrentUser) -> dict:
    with clinic(database, identity, tenant_id) as repo:
        require(repo.client(body.client_id), "Cliente")
        for item in body.items:
            require(repo.catalog_item("procedures", item.procedure_id), "Procedimento")
        if body.valid_until < datetime.now(CLINIC_TZ).date():
            raise HTTPException(422, "A validade do orçamento deve ser hoje ou depois.")
        budget = _row(repo, """
            INSERT INTO clinic_manager.budgets (tenant_id, client_id, valid_until, discount_cents, notes, created_by)
            VALUES (:tenant, :client, :valid_until, :discount, :notes, :actor) RETURNING id
        """, client=body.client_id, valid_until=body.valid_until, discount=body.discount_cents, notes=body.notes,
            actor=repo.actor)
        for item in body.items:
            repo.connection.execute(text("""
                INSERT INTO clinic_manager.budget_items (tenant_id, budget_id, procedure_id, sessions, unit_price_cents)
                VALUES (:tenant, :budget, :procedure, :sessions, :price)
            """), {"tenant": tenant_id, "budget": budget["id"], "procedure": item.procedure_id,
                   "sessions": item.sessions, "price": item.unit_price_cents})
        return _budgets(repo, "AND budget.id = :id", id=budget["id"])[0]


@router.post("/budgets/{budget_id}/{decision}")
def decide_budget(tenant_id: UUID, budget_id: UUID, decision: str, database: Data, identity: CurrentUser) -> dict:
    if decision not in ("approve", "reject"):
        raise HTTPException(404, "Ação inválida.")
    with clinic(database, identity, tenant_id) as repo:
        locked = require(_row(repo, """SELECT id, status FROM clinic_manager.budgets
                                       WHERE tenant_id = :tenant AND id = :id FOR UPDATE""", id=budget_id), "Orçamento")
        budget = _budgets(repo, "AND budget.id = :id", id=budget_id)[0]
        if locked["status"] != "open":
            raise HTTPException(409, "Este orçamento já foi decidido.")
        if decision == "approve":
            if budget["expired"]:
                raise HTTPException(409, "O orçamento venceu. Crie um novo com os valores atualizados.")
            totals = [item["sessions"] * item["unit_price_cents"] for item in budget["items"]]
            for item, total, share in zip(budget["items"], totals, split_discount(totals, budget["discount_cents"]),
                                          strict=True):
                _insert_package(repo, {"client_id": budget["client_id"], "procedure_id": item["procedure_id"],
                                       "budget_id": budget_id, "sessions_total": item["sessions"],
                                       "price_cents": total - share, "expires_on": None,
                                       "notes": "Gerado pelo orçamento aprovado."})
        _row(repo, """UPDATE clinic_manager.budgets SET status = :status, decided_at = now()
                      WHERE tenant_id = :tenant AND id = :id RETURNING id""",
             id=budget_id, status="approved" if decision == "approve" else "rejected")
        return _budgets(repo, "AND budget.id = :id", id=budget_id)[0]


@router.post("/budgets/{budget_id}/email", status_code=202)
def email_budget(tenant_id: UUID, budget_id: UUID, database: Data, identity: CurrentUser) -> dict:
    from datetime import date as _date

    from .emails import enqueue

    with clinic(database, identity, tenant_id) as repo:
        require(repo._one("SELECT id FROM clinic_manager.budgets WHERE tenant_id = :tenant AND id = :id", id=budget_id),
                "Orçamento")
        queued = enqueue(repo.connection, tenant_id, "budget", f"{budget_id}:{_date.today():%Y%m%d}", identity.user_id)
        return {"queued": queued}
