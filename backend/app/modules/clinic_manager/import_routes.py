"""Importação de dados do Avec para o Clinic Manager (só administrador).

Fluxo: o portal envia os arquivos (base64) para /import/preview, que lê, confere com os cadastros e
devolve contagens, avisos e os serviços e profissionais que precisam ser ligados a cadastros daqui.
Depois envia os mesmos arquivos com as escolhas para /import/apply, que grava tudo numa transação.
Cada registro importado fica em import_links: importar o mesmo arquivo de novo não duplica nada.
"""

from __future__ import annotations

import base64
import binascii
import json
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from hashlib import sha256
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from ...dependencies import CurrentUser, Data
from .importer import KINDS, LABELS, ImportFileError, ParsedFile, key, read_file
from .models import CLINIC_TZ
from .repository import ClinicRepository, Record
from .routes import clinic

router = APIRouter(prefix="/api/v1/tenants/{tenant_id}/clinic/import", tags=["Clinic Manager"])

SOURCE = "avec"
MAX_PROBLEMS = 300
NEW = "novo"


class ImportFile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    content_base64: str = Field(min_length=4, max_length=4_200_000)


class ImportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    files: list[ImportFile] = Field(min_length=1, max_length=6)
    # Nome do serviço ou do profissional no Avec → id de um cadastro daqui ou "novo".
    services: dict[str, str] = Field(default_factory=dict, max_length=500)
    professionals: dict[str, str] = Field(default_factory=dict, max_length=100)
    past_appointments: Literal["skip", "completed"] = "skip"


def _files(body: ImportRequest) -> dict[str, ParsedFile]:
    parsed: dict[str, ParsedFile] = {}
    total = 0
    for item in body.files:
        try:
            content = base64.b64decode(item.content_base64, validate=True)
        except (binascii.Error, ValueError) as error:
            raise HTTPException(422, f"{item.name}: arquivo corrompido no envio.") from error
        total += len(content)
        if total > 6 * 1024 * 1024:
            raise HTTPException(413, "Os arquivos somam mais de 6 MB.")
        try:
            result = read_file(content, item.name)
        except ImportFileError as error:
            raise HTTPException(422, str(error)) from error
        if result.kind in parsed:
            raise HTTPException(422, f"Envie só um arquivo de {LABELS[result.kind].lower()} "
                                     f"({parsed[result.kind].name} e {item.name}).")
        parsed[result.kind] = result
    return parsed


@dataclass
class Person:
    id: UUID | None
    name: str
    phone: str | None
    cpf: str | None = None


@dataclass
class People:
    """Clientes já cadastrados e os do arquivo, para achar o cliente de um agendamento, pacote ou saldo."""

    items: list[Person] = field(default_factory=list)

    def add(self, person: Person) -> Person:
        self.items.append(person)
        return person

    def find(self, name: str, phone: str | None = None, cpf: str | None = None) -> Person | None:
        if cpf:
            for person in self.items:
                if person.cpf == cpf:
                    return person
        wanted = key(name)
        same_name = [person for person in self.items if key(person.name) == wanted]
        if phone:
            for person in same_name:
                if person.phone == phone:
                    return person
            with_phone = [person for person in self.items if person.phone == phone]
            if len(with_phone) == 1 and _close(with_phone[0].name, name):
                return with_phone[0]
        if len(same_name) == 1 and (not phone or not same_name[0].phone):
            return same_name[0]
        return None


def _close(first: str, second: str) -> bool:
    """Mesmo primeiro nome (o Avec às vezes guarda só o primeiro nome ou abrevia o sobrenome)."""
    one, two = key(first).split(), key(second).split()
    return bool(one and two and one[0] == two[0])


class Plan:
    def __init__(self, repo: ClinicRepository, files: dict[str, ParsedFile], body: ImportRequest, *, apply: bool):
        self.repo, self.files, self.body, self.apply = repo, files, body, apply
        self.counts: dict[str, Counter] = {kind: Counter() for kind in KINDS}
        self.problems: list[str] = [problem for item in files.values() for problem in item.problems]
        self.today = datetime.now(CLINIC_TZ).date()
        self.links = {(row["kind"], row["external_key"]): row["local_id"] for row in repo._all(
            "SELECT kind, external_key, local_id FROM clinic_manager.import_links "
            "WHERE tenant_id = :tenant AND source = :source", source=SOURCE)}
        self.procedures = repo._all("SELECT id, name, duration_minutes, price_cents, active FROM clinic_manager.procedures "
                                    "WHERE tenant_id = :tenant ORDER BY active DESC, name")
        self.professionals = repo._all("SELECT id, name, active FROM clinic_manager.professionals "
                                       "WHERE tenant_id = :tenant ORDER BY active DESC, name")
        self.people = People([Person(row["id"], row["full_name"], row["phone"], row["cpf"]) for row in repo._all(
            "SELECT id, full_name, phone, cpf FROM clinic_manager.clients WHERE tenant_id = :tenant")])
        self.procedure_by_name = {key(row["name"]): row for row in self.procedures}
        self.service_names: dict[str, int] = Counter()
        self.created: set[UUID] = set()
        self.professional_names: dict[str, int] = Counter()

    # --- utilidades ----------------------------------------------------------------------------

    def warn(self, message: str) -> None:
        self.problems.append(message)

    def link(self, kind: str, external: str, local_id: UUID) -> None:
        self.links[(kind, external)] = local_id
        if self.apply:
            self.repo.connection.execute(text("""
                INSERT INTO clinic_manager.import_links (tenant_id, source, kind, external_key, local_id)
                VALUES (:tenant, :source, :kind, :external, :local) ON CONFLICT DO NOTHING
            """), {"tenant": self.repo.tenant, "source": SOURCE, "kind": kind, "external": external[:300],
                   "local": local_id})

    def insert(self, query: str, **params: Any) -> UUID:
        return self.repo._one(query, **params)["id"]

    # --- serviços → procedimentos --------------------------------------------------------------

    def services(self) -> None:
        for record in self.files["services"].records if "services" in self.files else []:
            external = f"servico:{key(record['name'])}"
            existing = self.links.get(("procedure", external)) or (self.procedure_by_name.get(key(record["name"])) or {}).get("id")
            if existing:
                self.counts["services"]["existing"] += 1
                if ("procedure", external) not in self.links:
                    self.link("procedure", external, existing)
                continue
            self.counts["services"]["new"] += 1
            new_id = uuid4()
            if self.apply:
                new_id = self.insert("""
                    INSERT INTO clinic_manager.procedures (tenant_id, name, category, description, duration_minutes,
                        price_cents, online_booking)
                    VALUES (:tenant, :name, :category, :description, :duration, :price, :price > 0) RETURNING id
                """, name=record["name"], category=record["category"], description=record["description"],
                    duration=record["duration_minutes"], price=record["price_cents"])
                self._perform_all(new_id)
            row = {"id": new_id, "name": record["name"], "duration_minutes": record["duration_minutes"],
                   "price_cents": record["price_cents"], "active": True, "from_file": True}
            self.procedure_by_name[key(record["name"])] = row
            self.link("procedure", external, new_id)

    def _perform_all(self, procedure_id: UUID) -> None:
        for professional in self.professionals:
            if professional["active"]:
                self._perform(procedure_id, professional["id"])

    def _perform(self, procedure_id: UUID, professional_id: UUID) -> None:
        if self.apply and isinstance(procedure_id, UUID):
            self.repo.connection.execute(text("""
                INSERT INTO clinic_manager.procedure_professionals (tenant_id, procedure_id, professional_id)
                VALUES (:tenant, :procedure, :professional) ON CONFLICT DO NOTHING
            """), {"tenant": self.repo.tenant, "procedure": procedure_id, "professional": professional_id})

    def procedure_for(self, name: str) -> Record | None:
        found = self.procedure_by_name.get(key(name))
        if found:
            return found
        choice = self.body.services.get(name)
        if not choice:
            return None
        if choice.startswith("servico:"):
            row = self.procedure_by_name.get(key(choice.removeprefix("servico:")))
            if row is None:
                raise HTTPException(422, f"O serviço escolhido para \"{name}\" não está no arquivo de serviços.")
        elif choice == NEW:
            new_id = uuid4()
            if self.apply:
                new_id = self.insert("""
                    INSERT INTO clinic_manager.procedures (tenant_id, name, category, duration_minutes, price_cents,
                        online_booking)
                    VALUES (:tenant, :name, 'Importado do Avec', 60, 0, false) RETURNING id
                """, name=name[:120])
                self._perform_all(new_id)
            row = {"id": new_id, "name": name, "duration_minutes": 60, "price_cents": 0, "active": True}
        else:
            row = next((item for item in self.procedures if str(item["id"]) == choice), None)
            if row is None:
                raise HTTPException(422, f"O procedimento escolhido para \"{name}\" não existe nesta clínica.")
        self.procedure_by_name[key(name)] = row
        return row

    def professional_for(self, name: str) -> Record | None:
        wanted = key(name)
        found = next((row for row in self.professionals if key(row["name"]) == wanted), None)
        if found:
            return found
        choice = self.body.professionals.get(name)
        if not choice:
            actives = [row for row in self.professionals if row["active"]]
            return actives[0] if len(actives) == 1 and not name else None
        if choice == NEW:
            new_id = uuid4()
            if self.apply:
                new_id = self.insert("INSERT INTO clinic_manager.professionals (tenant_id, name) VALUES (:tenant, :name) "
                                     "RETURNING id", name=name[:100])
            row = {"id": new_id, "name": name, "active": True}
        else:
            row = next((item for item in self.professionals if str(item["id"]) == choice), None)
            if row is None:
                raise HTTPException(422, f"O profissional escolhido para \"{name}\" não existe nesta clínica.")
        self.professionals.append({**row, "name": name})
        return row

    # --- clientes ------------------------------------------------------------------------------

    def clients(self) -> None:
        seen_cpf: set[str] = set()
        for record in self.files["clients"].records if "clients" in self.files else []:
            external = f"codigo:{record['code']}" if record["code"] else f"cliente:{key(record['full_name'])}|{record['phone'] or ''}"
            if record["cpf"] and record["cpf"] in seen_cpf:
                self.warn(f"Linha {record['line']} ({record['full_name']}): CPF repetido no arquivo — importado sem CPF.")
                record["cpf"] = None
            if record["cpf"]:
                seen_cpf.add(record["cpf"])
            linked = self.links.get(("client", external))
            existing = None if linked else self.people.find(record["full_name"], record["phone"], record["cpf"])
            if (existing and existing.id in self.created) or linked in self.created:  # repetido no arquivo
                self.counts["clients"]["duplicated"] += 1
                self.warn(f"Linha {record['line']} ({record['full_name']}): repetido no arquivo — importado uma vez.")
                continue
            if linked or (existing and existing.id):
                self.counts["clients"]["existing"] += 1
                if not linked:
                    self.link("client", external, existing.id)
                continue
            self.counts["clients"]["new"] += 1
            self.people.add(Person(self._create_client(record), record["full_name"], record["phone"], record["cpf"]))
            self.link("client", external, self.people.items[-1].id)

    def _create_client(self, record: Record) -> UUID:
        if not self.apply:
            new_id = uuid4()
            self.created.add(new_id)
            return new_id
        new_id = self._insert_client(record)
        self.created.add(new_id)
        return new_id

    def _insert_client(self, record: Record) -> UUID:
        return self.insert("""
            INSERT INTO clinic_manager.clients (tenant_id, full_name, phone, email, birth_date, cpf, gender, address,
                referral_source, notes, created_at)
            VALUES (:tenant, :full_name, :phone, :email, :birth_date, :cpf, :gender, :address, :referral_source, :notes,
                    coalesce(CAST(:since AS date)::timestamptz, now()))
            RETURNING id
        """, full_name=record["full_name"], phone=record.get("phone"), email=record.get("email"),
            birth_date=record.get("birth_date"), cpf=record.get("cpf"), gender=record.get("gender", ""),
            address=record.get("address", ""), referral_source=record.get("referral_source", ""),
            notes=record.get("notes", "Importado do Avec."), since=record.get("since"))

    def client_for(self, record: Record, what: str) -> Person:
        person = self.people.find(record["client"], record.get("phone"))
        if person:
            return person
        self.counts["clients"]["from_" + what] += 1
        self.warn(f"{record['client']}: não está no arquivo de clientes — cadastro criado só com o nome"
                  f"{' e o celular' if record.get('phone') else ''} ({LABELS[what].lower()}).")
        new = {"full_name": record["client"], "phone": record.get("phone"), "email": record.get("email"),
               "notes": f"Cadastro criado pela importação ({LABELS[what].lower()} do Avec)."}
        person = self.people.add(Person(self._create_client(new), record["client"], record.get("phone")))
        self.link("client", f"cliente:{key(record['client'])}|{record.get('phone') or ''}", person.id)
        return person

    # --- agendamentos --------------------------------------------------------------------------

    def collect_names(self) -> None:
        for kind in ("appointments", "packages"):
            for record in self.files[kind].records if kind in self.files else []:
                if key(record["service"]) not in self.procedure_by_name:
                    self.service_names[record["service"]] += 1
                if kind == "appointments" and not any(key(row["name"]) == key(record["professional"]) for row in self.professionals):
                    self.professional_names[record["professional"]] += 1

    def appointments(self) -> None:
        now = datetime.now(CLINIC_TZ)
        for record in self.files["appointments"].records if "appointments" in self.files else []:
            label = f"{record['day']:%d/%m/%Y} {record['start']:%H:%M} — {record['client']}"
            if record["status"] == "cancelled":
                self.counts["appointments"]["cancelled"] += 1
                continue
            starts = datetime.combine(record["day"], record["start"], CLINIC_TZ)
            status = record["status"]
            if starts < now and status in ("scheduled", "confirmed", "checked_in"):
                if self.body.past_appointments == "skip":
                    self.counts["appointments"]["past_open"] += 1
                    continue
                status = "completed"
            if starts > now and status in ("completed", "no_show"):
                status = "scheduled"
            external = f"{record['day']}|{record['start']:%H:%M}|{key(record['client'])}|{key(record['service'])}|{key(record['professional'])}"
            if ("appointment", external) in self.links:
                self.counts["appointments"]["existing"] += 1
                continue
            procedure, professional = self.procedure_for(record["service"]), self.professional_for(record["professional"])
            if procedure is None or professional is None:
                self.counts["appointments"]["unmapped"] += 1
                continue
            person = self.client_for(record, "appointments")
            ends = starts + timedelta(minutes=procedure["duration_minutes"])
            if not self.apply:
                self.counts["appointments"]["new"] += 1
                continue
            self._perform(procedure["id"], professional["id"])
            new_id = self._book(record, external, status, procedure, professional, person, starts, ends)
            if new_id is None:
                self.counts["appointments"]["conflict"] += 1
                self.warn(f"Agendamento {label}: horário já ocupado na agenda — não importado.")
                continue
            self.counts["appointments"]["new"] += 1
            self.link("appointment", external, new_id)

    def _book(self, record: Record, external: str, status: str, procedure: Record, professional: Record,
              person: Person, starts: datetime, ends: datetime) -> UUID | None:
        """Grava como encaixe: no Avec há atendimentos simultâneos do mesmo profissional."""
        try:
            with self.repo.connection.begin_nested():
                return self.insert("""
                    INSERT INTO clinic_manager.appointments (tenant_id, kind, status, professional_id, procedure_id,
                        client_id, starts_at, ends_at, price_cents, label, notes, source, fit_in, request_id,
                        request_digest, created_by)
                    VALUES (:tenant, 'appointment', :status, :professional, :procedure, :client, :starts, :ends,
                        :price, :label, :notes, 'importacao', true, :request, :digest, :actor)
                    RETURNING id
                """, status=status, professional=professional["id"], procedure=procedure["id"], client=person.id,
                    starts=starts, ends=ends, price=procedure["price_cents"], label=procedure["name"][:120],
                    notes=record["notes"][:1000], request=uuid4(), digest=sha256(external.encode()).hexdigest(),
                    actor=self.repo.actor)
        except IntegrityError:  # sala ou equipamento ocupados
            return None

    # --- pacotes e saldos ----------------------------------------------------------------------

    def packages(self) -> None:
        seen: Counter = Counter()
        for record in self.files["packages"].records if "packages" in self.files else []:
            base = f"{key(record['client'])}|{key(record['package'])}|{key(record['service'])}|{record['bought_on'] or ''}"
            seen[base] += 1
            external = base if seen[base] == 1 else f"{base}#{seen[base]}"
            if ("package", external) in self.links:
                self.counts["packages"]["existing"] += 1
                continue
            left = record["total"] - record["used"]
            if left <= 0:
                self.counts["packages"]["used_up"] += 1
                continue
            if record["expires_on"] and record["expires_on"] < self.today:
                self.counts["packages"]["expired"] += 1
                continue
            procedure = self.procedure_for(record["service"])
            if procedure is None:
                self.counts["packages"]["unmapped"] += 1
                continue
            if left > 60:
                self.warn(f"Pacote {record['package']} de {record['client']}: {left} sessões restantes — importadas 60.")
            person = self.client_for(record, "packages")
            notes = (f"Importado do Avec: pacote {record['package']}"
                     + (f", comprado em {record['bought_on']:%d/%m/%Y}" if record["bought_on"] else "")
                     + f", {record['used']} de {record['total']} sessões já usadas"
                     + (f", valor de venda R$ {record['sale_cents'] / 100:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
                        if record["sale_cents"] else "") + ". Já pago no Avec.")
            self.counts["packages"]["new"] += 1
            if not self.apply:
                continue
            new_id = self.insert("""
                INSERT INTO clinic_manager.packages (tenant_id, client_id, procedure_id, sessions_total, price_cents,
                    expires_on, notes, created_by)
                VALUES (:tenant, :client, :procedure, :sessions, 0, :expires, :notes, :actor) RETURNING id
            """, client=person.id, procedure=procedure["id"], sessions=min(left, 60), expires=record["expires_on"],
                notes=notes[:500], actor=self.repo.actor)
            self.link("package", external, new_id)

    def credits(self) -> None:
        for record in self.files["credits"].records if "credits" in self.files else []:
            external = f"{key(record['client'])}|{record['phone'] or ''}"
            if ("credit", external) in self.links:
                self.counts["credits"]["existing"] += 1
                continue
            person = self.client_for(record, "credits")
            self.counts["credits"]["credit" if record["amount_cents"] > 0 else "debt"] += 1
            if not self.apply:
                continue
            reason = "Saldo importado do Avec" + (f" (última movimentação em {record['last_move']:%d/%m/%Y})"
                                                  if record["last_move"] else "")
            new_id = self.insert("""
                INSERT INTO clinic_manager.client_credits (tenant_id, client_id, amount_cents, kind, reason, created_by)
                VALUES (:tenant, :client, :amount, 'importacao', :reason, :actor) RETURNING id
            """, client=person.id, amount=record["amount_cents"], reason=reason, actor=self.repo.actor)
            self.link("credit", external, new_id)

    # --- execução ------------------------------------------------------------------------------

    def prepare_professionals(self) -> None:
        names = {record["professional"] for record in (self.files["appointments"].records
                                                       if "appointments" in self.files else [])}
        for name in sorted(names):
            if self.body.professionals.get(name) == NEW:
                self.professional_for(name)

    def run(self) -> dict:
        self.prepare_professionals()
        self.services()
        self.collect_names()
        missing_services = [name for name in self.service_names if name not in self.body.services]
        missing_professionals = [name for name in self.professional_names if name not in self.body.professionals]
        if self.apply and (missing_services or missing_professionals):
            raise HTTPException(409, "Escolha o procedimento ou o profissional correspondente a cada nome da lista.")
        self.clients()
        self.appointments()
        self.packages()
        self.credits()
        summary = {
            "files": {kind: {"name": item.name, "rows": len(item.records)} for kind, item in self.files.items()},
            "counts": {kind: dict(counter) for kind, counter in self.counts.items() if counter},
            "problems": self.problems[:MAX_PROBLEMS], "problems_total": len(self.problems),
        }
        if self.apply:
            self.repo.connection.execute(text("""
                INSERT INTO clinic_manager.import_runs (tenant_id, source, summary, created_by)
                VALUES (:tenant, :source, CAST(:summary AS jsonb), :actor)
            """), {"tenant": self.repo.tenant, "source": SOURCE, "actor": self.repo.actor,
                   "summary": _json({**summary, "problems": summary["problems"][:50]})})
            return summary
        return {**summary,
                "services_to_map": [{"name": name, "rows": self.service_names[name],
                                     "suggestion": _suggest(name, self.procedures + [{**row, "id": f"servico:{row['name']}"}
                                                                for row in self.procedure_by_name.values()
                                                                if row.get("from_file")])}
                                    for name in self.service_names],
                "professionals_to_map": [{"name": name, "rows": self.professional_names[name],
                                          "suggestion": _suggest(name, self.professionals)}
                                         for name in self.professional_names],
                "procedures": [{"id": str(row["id"]), "name": row["name"]} for row in self.procedures if row["active"]]
                + [{"id": f"servico:{row['name']}", "name": f"{row['name']} (do arquivo de serviços)"}
                   for row in self.procedure_by_name.values() if row.get("from_file")],
                "professionals": [{"id": str(row["id"]), "name": row["name"]} for row in self.professionals
                                  if row["active"]]}


def _suggest(name: str, rows: list[Record]) -> str | None:
    """Cadastro mais parecido pelas palavras (ex.: "Limpeza de Pele - Promocional" → "Limpeza de Pele")."""
    stop = {"de", "da", "do", "e", "a", "o", "com", "em"}
    words = set(key(name).split()) - stop
    best, score = None, 0.0
    for row in rows:
        other = set(key(row["name"]).split()) - stop
        if not words or not other or not row.get("active", True):
            continue
        similarity = len(words & other) / len(words | other)
        if similarity > score:
            best, score = str(row["id"]), similarity
    return best if score >= 0.3 else None


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


@router.post("/preview")
def preview(tenant_id: UUID, body: ImportRequest, database: Data, identity: CurrentUser) -> dict:
    files = _files(body)
    with clinic(database, identity, tenant_id, admin=True) as repo:
        return Plan(repo, files, body, apply=False).run()


@router.post("/apply")
def apply(tenant_id: UUID, body: ImportRequest, database: Data, identity: CurrentUser) -> dict:
    files = _files(body)
    with clinic(database, identity, tenant_id, admin=True) as repo:
        repo.connection.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:name, 0))"),
                                {"name": f"clinic-import:{tenant_id}"})
        return Plan(repo, files, body, apply=True).run()


@router.get("/runs")
def runs(tenant_id: UUID, database: Data, identity: CurrentUser) -> list[dict]:
    with clinic(database, identity, tenant_id, admin=True) as repo:
        return repo._all("SELECT id, source, summary, created_at FROM clinic_manager.import_runs "
                         "WHERE tenant_id = :tenant ORDER BY created_at DESC LIMIT 20")

