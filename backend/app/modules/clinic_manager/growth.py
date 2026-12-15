"""Clinic Manager: clube de assinatura, vale-presente, fidelidade (cashback), campanhas e cadastros duplicados.

A cobrança é sempre pela comanda: a mensalidade e o vale-presente entram como itens, e o vale é usado como
forma de pagamento. Ao fechar a comanda (finance.close_sale → on_close) a mensalidade vira as sessões do mês,
o vale é ativado e o cashback entra no saldo do cliente.
"""

import calendar
import secrets
from datetime import date, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import Field, StringConstraints, model_validator
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from ...dependencies import CurrentUser, Data
from .models import CLINIC_TZ, Strict
from .repository import ClinicRepository, Record
from .routes import clinic, require

router = APIRouter(prefix="/api/v1/tenants/{tenant_id}/clinic", tags=["Clinic Manager"])

Text = Annotated[str, StringConstraints(strip_whitespace=True)]
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # sem 0/O e 1/I, que se confundem
NO_CASHBACK = ("saldo_cliente", "vale_presente")


def today() -> date:
    return datetime.now(CLINIC_TZ).date()


def month_end(day: date) -> date:
    return day.replace(day=calendar.monthrange(day.year, day.month)[1])


def _rows(repo: ClinicRepository, query: str, **params: Any) -> list[Record]:
    return repo._all(query, **params)


def _row(repo: ClinicRepository, query: str, **params: Any) -> Record | None:
    return repo._one(query, **params)


# --- Fidelidade (cashback) -------------------------------------------------------------------------

class LoyaltyInput(Strict):
    cashback_bp: int = Field(ge=0, le=5000)
    cashback_min_cents: int = Field(0, ge=0, le=99_999_999)


def loyalty_of(repo: ClinicRepository) -> Record:
    row = _row(repo, "SELECT cashback_bp, cashback_min_cents FROM clinic_manager.settings WHERE tenant_id = :tenant")
    return row or {"cashback_bp": 0, "cashback_min_cents": 0}


@router.get("/loyalty")
def get_loyalty(tenant_id: UUID, database: Data, identity: CurrentUser) -> dict:
    with clinic(database, identity, tenant_id) as repo:
        return loyalty_of(repo)


@router.put("/loyalty")
def put_loyalty(tenant_id: UUID, body: LoyaltyInput, database: Data, identity: CurrentUser) -> dict:
    with clinic(database, identity, tenant_id, admin=True) as repo:
        return _row(repo, """
            INSERT INTO clinic_manager.settings (tenant_id, cashback_bp, cashback_min_cents)
            VALUES (:tenant, :bp, :minimum)
            ON CONFLICT (tenant_id) DO UPDATE SET cashback_bp = EXCLUDED.cashback_bp,
                cashback_min_cents = EXCLUDED.cashback_min_cents, updated_at = now()
            RETURNING cashback_bp, cashback_min_cents
        """, bp=body.cashback_bp, minimum=body.cashback_min_cents)


# --- Clube de assinatura ---------------------------------------------------------------------------

class PlanItem(Strict):
    procedure_id: UUID
    sessions: int = Field(ge=1, le=60)


class PlanInput(Strict):
    name: Annotated[Text, StringConstraints(min_length=2, max_length=100)]
    description: Annotated[Text, StringConstraints(max_length=500)] = ""
    price_cents: int = Field(ge=1, le=99_999_999)
    active: bool = True
    items: list[PlanItem] = Field(min_length=1, max_length=20)

    @model_validator(mode="after")
    def unique_items(self):
        if len({item.procedure_id for item in self.items}) != len(self.items):
            raise ValueError("Cada procedimento aparece uma vez no plano.")
        return self


class SubscriptionInput(Strict):
    client_id: UUID
    plan_id: UUID
    started_on: date | None = None
    notes: Annotated[Text, StringConstraints(max_length=300)] = ""


class SubscriptionUpdate(Strict):
    status: Literal["active", "paused", "cancelled"] | None = None
    notes: Annotated[Text, StringConstraints(max_length=300)] | None = None


def plans_of(repo: ClinicRepository, plan_id: UUID | None = None) -> list[Record]:
    plans = _rows(repo, """SELECT id, name, description, price_cents, active, created_at FROM clinic_manager.subscription_plans
        WHERE tenant_id = :tenant AND (CAST(:id AS uuid) IS NULL OR id = :id) ORDER BY active DESC, name""", id=plan_id)
    items = _rows(repo, """SELECT item.plan_id, item.procedure_id, procedure.name AS procedure, item.sessions
        FROM clinic_manager.subscription_plan_items item
        JOIN clinic_manager.procedures procedure ON procedure.tenant_id = item.tenant_id AND procedure.id = item.procedure_id
        WHERE item.tenant_id = :tenant ORDER BY procedure.name""")
    for plan in plans:
        plan["items"] = [item for item in items if item["plan_id"] == plan["id"]]
    return plans


def _save_items(repo: ClinicRepository, plan_id: UUID, items: list[PlanItem]) -> None:
    for item in items:
        require(repo.catalog_item("procedures", item.procedure_id), "Procedimento")
    repo.connection.execute(text("DELETE FROM clinic_manager.subscription_plan_items WHERE tenant_id = :tenant "
                                 "AND plan_id = :plan"), {"tenant": repo.tenant, "plan": plan_id})
    for item in items:
        repo.connection.execute(text("""INSERT INTO clinic_manager.subscription_plan_items
            (tenant_id, plan_id, procedure_id, sessions) VALUES (:tenant, :plan, :procedure, :sessions)"""),
            {"tenant": repo.tenant, "plan": plan_id, "procedure": item.procedure_id, "sessions": item.sessions})


@router.get("/plans")
def list_plans(tenant_id: UUID, database: Data, identity: CurrentUser) -> list[dict]:
    with clinic(database, identity, tenant_id) as repo:
        return plans_of(repo)


@router.post("/plans", status_code=201)
def create_plan(tenant_id: UUID, body: PlanInput, database: Data, identity: CurrentUser) -> dict:
    with clinic(database, identity, tenant_id, admin=True) as repo:
        plan = _row(repo, """INSERT INTO clinic_manager.subscription_plans (tenant_id, name, description, price_cents, active)
            VALUES (:tenant, :name, :description, :price, :active) RETURNING id""",
            name=body.name, description=body.description, price=body.price_cents, active=body.active)
        _save_items(repo, plan["id"], body.items)
        return plans_of(repo, plan["id"])[0]


@router.put("/plans/{plan_id}")
def update_plan(tenant_id: UUID, plan_id: UUID, body: PlanInput, database: Data, identity: CurrentUser) -> dict:
    with clinic(database, identity, tenant_id, admin=True) as repo:
        require(_row(repo, """UPDATE clinic_manager.subscription_plans SET name = :name, description = :description,
            price_cents = :price, active = :active WHERE tenant_id = :tenant AND id = :id RETURNING id""",
            id=plan_id, name=body.name, description=body.description, price=body.price_cents, active=body.active), "Plano")
        _save_items(repo, plan_id, body.items)
        return plans_of(repo, plan_id)[0]


def subscriptions_of(repo: ClinicRepository, *, client_id: UUID | None = None,
                     subscription_id: UUID | None = None) -> list[Record]:
    cycle = today().replace(day=1)
    return _rows(repo, """
        SELECT sub.id, sub.client_id, client.full_name AS client_name, client.phone, sub.plan_id, plan.name AS plan,
               plan.price_cents, sub.started_on, sub.status, sub.notes, sub.created_at,
               EXISTS (SELECT FROM clinic_manager.sale_items item
                       JOIN clinic_manager.sales sale ON sale.tenant_id = item.tenant_id AND sale.id = item.sale_id
                       WHERE item.tenant_id = sub.tenant_id AND item.subscription_id = sub.id
                         AND item.cycle_start = :cycle AND sale.status = 'closed') AS paid_this_month,
               (SELECT max(item.cycle_start) FROM clinic_manager.sale_items item
                JOIN clinic_manager.sales sale ON sale.tenant_id = item.tenant_id AND sale.id = item.sale_id
                WHERE item.tenant_id = sub.tenant_id AND item.subscription_id = sub.id AND sale.status = 'closed')
                   AS last_paid_cycle
        FROM clinic_manager.client_subscriptions sub
        JOIN clinic_manager.clients client ON client.tenant_id = sub.tenant_id AND client.id = sub.client_id
        JOIN clinic_manager.subscription_plans plan ON plan.tenant_id = sub.tenant_id AND plan.id = sub.plan_id
        WHERE sub.tenant_id = :tenant AND (CAST(:client AS uuid) IS NULL OR sub.client_id = :client)
          AND (CAST(:id AS uuid) IS NULL OR sub.id = :id)
        ORDER BY sub.status, client.full_name LIMIT 1000
    """, cycle=cycle, client=client_id, id=subscription_id)


@router.get("/subscriptions")
def list_subscriptions(tenant_id: UUID, database: Data, identity: CurrentUser) -> list[dict]:
    with clinic(database, identity, tenant_id) as repo:
        return subscriptions_of(repo)


@router.get("/clients/{client_id}/subscriptions")
def client_subscriptions(tenant_id: UUID, client_id: UUID, database: Data, identity: CurrentUser) -> list[dict]:
    with clinic(database, identity, tenant_id) as repo:
        require(repo.client(client_id), "Cliente")
        return subscriptions_of(repo, client_id=client_id)


@router.post("/subscriptions", status_code=201)
def subscribe(tenant_id: UUID, body: SubscriptionInput, database: Data, identity: CurrentUser) -> dict:
    with clinic(database, identity, tenant_id) as repo:
        require(repo.client(body.client_id), "Cliente")
        plan = require(next(iter(plans_of(repo, body.plan_id)), None), "Plano")
        if not plan["active"]:
            raise HTTPException(409, "Este plano não está mais disponível.")
        created = _row(repo, """INSERT INTO clinic_manager.client_subscriptions
            (tenant_id, client_id, plan_id, started_on, notes, created_by)
            VALUES (:tenant, :client, :plan, :started, :notes, :actor) RETURNING id""",
            client=body.client_id, plan=body.plan_id, started=body.started_on or today(), notes=body.notes,
            actor=repo.actor)
        return subscriptions_of(repo, subscription_id=created["id"])[0]


@router.patch("/subscriptions/{subscription_id}")
def update_subscription(tenant_id: UUID, subscription_id: UUID, body: SubscriptionUpdate, database: Data,
                        identity: CurrentUser) -> dict:
    values = body.model_dump(exclude_none=True)
    if not values:
        raise HTTPException(422, "Nada para alterar.")
    with clinic(database, identity, tenant_id) as repo:
        sets = ", ".join(f"{name} = :{name}" for name in values)
        require(_row(repo, f"UPDATE clinic_manager.client_subscriptions SET {sets}, updated_at = now() "
                           "WHERE tenant_id = :tenant AND id = :id RETURNING id", id=subscription_id, **values),
                "Assinatura")
        return subscriptions_of(repo, subscription_id=subscription_id)[0]


def subscription_item(repo: ClinicRepository, sale: Record, subscription_id: UUID, cycle: date | None) -> Record:
    """Item "mensalidade" da comanda: valor do plano, uma vez por mês por assinatura."""
    found = subscriptions_of(repo, subscription_id=subscription_id)
    subscription = require(found[0] if found else None, "Assinatura")
    if sale["client_id"] != subscription["client_id"]:
        raise HTTPException(409, "A assinatura é de outro cliente. Abra a comanda no nome do assinante.")
    if subscription["status"] != "active":
        raise HTTPException(409, "A assinatura está pausada ou cancelada.")
    cycle = (cycle or today()).replace(day=1)
    charged = _row(repo, """SELECT 1 AS charged FROM clinic_manager.sale_items item
        JOIN clinic_manager.sales sale ON sale.tenant_id = item.tenant_id AND sale.id = item.sale_id
        WHERE item.tenant_id = :tenant AND item.subscription_id = :id AND item.cycle_start = :cycle
          AND sale.status <> 'cancelled' LIMIT 1""", id=subscription_id, cycle=cycle)
    if charged:
        raise HTTPException(409, "A mensalidade deste mês já foi lançada.")
    return {"subscription_id": subscription_id, "cycle_start": cycle, "unit_price_cents": subscription["price_cents"],
            "description": f"Clube {subscription['plan']} — {cycle:%m/%Y}"[:160], "commission_bp": 0}


def _subscription_sessions(repo: ClinicRepository, sale: Record, item: Record) -> None:
    subscription = subscriptions_of(repo, subscription_id=item["subscription_id"])[0]
    plan = plans_of(repo, subscription["plan_id"])[0]
    total = sum(entry["sessions"] for entry in plan["items"]) or 1
    price = item["unit_price_cents"]
    left = price
    cycle = item["cycle_start"]
    for index, entry in enumerate(plan["items"]):
        share = left if index == len(plan["items"]) - 1 else price * entry["sessions"] // total
        left -= share
        repo.connection.execute(text("""
            INSERT INTO clinic_manager.packages (tenant_id, client_id, procedure_id, sessions_total, price_cents,
                expires_on, notes, sale_id, subscription_id, created_by)
            VALUES (:tenant, :client, :procedure, :sessions, :price, :expires, :notes, :sale, :subscription, :actor)
        """), {"tenant": repo.tenant, "client": sale["client_id"], "procedure": entry["procedure_id"],
               "sessions": entry["sessions"], "price": share, "expires": month_end(cycle),
               "notes": f"Clube {plan['name']} — {cycle:%m/%Y}"[:500], "sale": sale["id"],
               "subscription": item["subscription_id"], "actor": repo.actor})


# --- Vale-presente -------------------------------------------------------------------------------

def _code() -> str:
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(8))


def gift_cards_of(repo: ClinicRepository, *, code: str | None = None, card_id: UUID | None = None,
                  limit: int = 300) -> list[Record]:
    return _rows(repo, """
        SELECT card.id, card.code, card.amount_cents, card.recipient_name, card.expires_on, card.status, card.sale_id,
               card.created_at, buyer.full_name AS buyer_name,
               coalesce((SELECT sum(payment.amount_cents) FROM clinic_manager.sale_payments payment
                         JOIN clinic_manager.sales sale ON sale.tenant_id = payment.tenant_id AND sale.id = payment.sale_id
                         WHERE payment.tenant_id = card.tenant_id AND payment.gift_card_id = card.id
                           AND sale.status <> 'cancelled'), 0)::int AS used_cents
        FROM clinic_manager.gift_cards card
        LEFT JOIN clinic_manager.clients buyer ON buyer.tenant_id = card.tenant_id AND buyer.id = card.buyer_client_id
        WHERE card.tenant_id = :tenant AND (CAST(:code AS text) IS NULL OR card.code = :code)
          AND (CAST(:id AS uuid) IS NULL OR card.id = :id) AND (card.status <> 'pending' OR CAST(:id AS uuid) IS NOT NULL)
        ORDER BY card.created_at DESC LIMIT :limit
    """, code=code, id=card_id, limit=limit)


def _with_balance(card: Record) -> Record:
    card["balance_cents"] = card["amount_cents"] - card["used_cents"]
    card["expired"] = bool(card["expires_on"] and card["expires_on"] < today())
    return card


@router.get("/gift-cards")
def list_gift_cards(tenant_id: UUID, database: Data, identity: CurrentUser, code: str | None = None) -> list[dict]:
    with clinic(database, identity, tenant_id) as repo:
        wanted = code.strip().upper() if code else None
        return [_with_balance(card) for card in gift_cards_of(repo, code=wanted)]


@router.post("/gift-cards/{card_id}/cancel")
def cancel_gift_card(tenant_id: UUID, card_id: UUID, database: Data, identity: CurrentUser) -> dict:
    with clinic(database, identity, tenant_id, admin=True) as repo:
        require(_row(repo, """UPDATE clinic_manager.gift_cards SET status = 'cancelled'
            WHERE tenant_id = :tenant AND id = :id AND status = 'active' RETURNING id""", id=card_id), "Vale ativo")
        return _with_balance(gift_cards_of(repo, card_id=card_id)[0])


def gift_card_item(repo: ClinicRepository, sale: Record, amount: int, recipient: str, expires_on: date | None) -> Record:
    for _ in range(5):
        code = _code()
        if not _row(repo, "SELECT 1 AS taken FROM clinic_manager.gift_cards WHERE tenant_id = :tenant AND code = :code",
                    code=code):
            break
    card = _row(repo, """INSERT INTO clinic_manager.gift_cards (tenant_id, code, amount_cents, buyer_client_id,
            recipient_name, expires_on, sale_id, created_by)
        VALUES (:tenant, :code, :amount, :buyer, :recipient, :expires, :sale, :actor) RETURNING id""",
        code=code, amount=amount, buyer=sale["client_id"], recipient=recipient, expires=expires_on, sale=sale["id"],
        actor=repo.actor)
    label = f"Vale-presente {code}" + (f" para {recipient}" if recipient else "")
    return {"gift_card_id": card["id"], "unit_price_cents": amount, "description": label[:160], "commission_bp": 0}


def drop_pending_gift_card(repo: ClinicRepository, card_id: UUID | None) -> None:
    if card_id:
        repo.connection.execute(text("DELETE FROM clinic_manager.gift_cards WHERE tenant_id = :tenant AND id = :id "
                                     "AND status = 'pending'"), {"tenant": repo.tenant, "id": card_id})


def gift_card_for_payment(repo: ClinicRepository, code: str | None, amount: int) -> UUID:
    if not code:
        raise HTTPException(422, "Informe o código do vale-presente.")
    found = _row(repo, "SELECT id FROM clinic_manager.gift_cards WHERE tenant_id = :tenant AND code = :code FOR UPDATE",
                 code=code.strip().upper())
    if not found:
        raise HTTPException(404, "Vale-presente não encontrado.")
    card = _with_balance(gift_cards_of(repo, card_id=found["id"])[0])
    if card["status"] != "active":
        raise HTTPException(409, "Este vale-presente não está ativo (a comanda da venda precisa estar fechada).")
    if card["expired"]:
        raise HTTPException(409, "Este vale-presente venceu.")
    if amount > card["balance_cents"]:
        raise HTTPException(422, "O valor passa do saldo do vale-presente.")
    return card["id"]


# --- Fechamento da comanda ---------------------------------------------------------------------------

def on_close(repo: ClinicRepository, sale: Record) -> None:
    """Chamado por finance.close_sale, já na transação do fechamento."""
    for card_id in {payment["gift_card_id"] for payment in sale["payments"] if payment.get("gift_card_id")}:
        _row(repo, "SELECT id FROM clinic_manager.gift_cards WHERE tenant_id = :tenant AND id = :id FOR UPDATE", id=card_id)
        card = _with_balance(gift_cards_of(repo, card_id=card_id)[0])
        if card["balance_cents"] < 0 or card["status"] != "active" or card["expired"]:
            raise HTTPException(409, f"O vale-presente {card['code']} não cobre mais o valor usado. Ajuste o pagamento.")
    for item in sale["items"]:
        if item["kind"] == "subscription":
            _subscription_sessions(repo, sale, item)
        elif item["kind"] == "gift_card":
            _row(repo, "UPDATE clinic_manager.gift_cards SET status = 'active' WHERE tenant_id = :tenant AND id = :id "
                       "AND status = 'pending' RETURNING id", id=item["gift_card_id"])
    loyalty = loyalty_of(repo)
    if sale["client_id"] and loyalty["cashback_bp"]:
        base = sum(payment["amount_cents"] for payment in sale["payments"] if payment["method"] not in NO_CASHBACK)
        cashback = base * loyalty["cashback_bp"] // 10000
        if base >= loyalty["cashback_min_cents"] and cashback > 0:
            repo.connection.execute(text("""
                INSERT INTO clinic_manager.client_credits (tenant_id, client_id, amount_cents, kind, sale_id, reason,
                    created_by)
                VALUES (:tenant, :client, :amount, 'cashback', :sale, :reason, :actor)
            """), {"tenant": repo.tenant, "client": sale["client_id"], "amount": cashback, "sale": sale["id"],
                   "reason": f"Cashback de {loyalty['cashback_bp'] / 100:g}% da comanda", "actor": repo.actor})


# --- Cadastros duplicados --------------------------------------------------------------------------

class MergeInput(Strict):
    keep_id: UUID
    duplicate_id: UUID


@router.get("/client-duplicates")
def duplicates(tenant_id: UUID, database: Data, identity: CurrentUser) -> list[dict]:
    """Grupos de clientes ativos com o mesmo celular ou o mesmo nome (sem acento e maiúsculas)."""
    with clinic(database, identity, tenant_id, admin=True) as repo:
        rows = _rows(repo, """
            WITH people AS (
                SELECT client.id, client.full_name, client.phone, client.cpf, client.email, client.created_at,
                       translate(lower(regexp_replace(btrim(client.full_name), '\\s+', ' ', 'g')),
                                 'áàâãäéèêëíìîïóòôõöúùûüç', 'aaaaaeeeeiiiiooooouuuuc') AS name_key,
                       (SELECT count(*) FROM clinic_manager.appointments item WHERE item.tenant_id = client.tenant_id
                        AND item.client_id = client.id AND item.status = 'completed') AS visits
                FROM clinic_manager.clients client WHERE client.tenant_id = :tenant AND client.active
            ), groups AS (
                SELECT 'Mesmo celular' AS reason, phone AS group_key FROM people WHERE phone IS NOT NULL
                GROUP BY phone HAVING count(*) > 1
                UNION ALL
                SELECT 'Mesmo nome', name_key FROM people GROUP BY name_key HAVING count(*) > 1
            )
            SELECT groups.reason, groups.group_key, people.id, people.full_name, people.phone, people.cpf,
                   people.email, people.created_at, people.visits
            FROM groups JOIN people ON (groups.reason = 'Mesmo celular' AND people.phone = groups.group_key)
                                    OR (groups.reason = 'Mesmo nome' AND people.name_key = groups.group_key)
            ORDER BY groups.reason, groups.group_key, people.visits DESC, people.created_at
            LIMIT 600
        """)
    grouped: dict[tuple[str, str], dict] = {}
    for row in rows:
        group = grouped.setdefault((row["reason"], row["group_key"]), {"reason": row["reason"], "clients": []})
        group["clients"].append({key: row[key] for key in ("id", "full_name", "phone", "cpf", "email", "created_at",
                                                           "visits")})
    return list(grouped.values())[:200]


@router.post("/client-merge")
def merge(tenant_id: UUID, body: MergeInput, database: Data, identity: CurrentUser) -> dict:
    if body.keep_id == body.duplicate_id:
        raise HTTPException(422, "Escolha dois cadastros diferentes.")
    with clinic(database, identity, tenant_id, admin=True) as repo:
        require(repo.client(body.keep_id), "Cliente")
        require(repo.client(body.duplicate_id), "Cliente")
        try:
            moved = repo.connection.scalar(text("SELECT clinic_manager.merge_clients(:tenant, :keep, :drop)"),
                                           {"tenant": tenant_id, "keep": body.keep_id, "drop": body.duplicate_id})
        except DBAPIError as error:
            raise HTTPException(409, "Não foi possível juntar os cadastros.") from error
        return {"moved": moved, "client": repo.client(body.keep_id)}


# --- Campanhas segmentadas -------------------------------------------------------------------------

class CampaignFilters(Strict):
    did_procedure_ids: list[UUID] = Field(default_factory=list, max_length=20)
    never_procedure_ids: list[UUID] = Field(default_factory=list, max_length=20)
    last_visit_min_days: int | None = Field(None, ge=0, le=3650)
    last_visit_max_days: int | None = Field(None, ge=0, le=3650)
    min_visits: int | None = Field(None, ge=0, le=1000)
    birthday_month: int | None = Field(None, ge=1, le=12)
    referral_source: Annotated[Text, StringConstraints(max_length=80)] = ""
    has_active_package: bool | None = None
    no_future_appointment: bool = False


class CampaignInput(Strict):
    name: Annotated[Text, StringConstraints(min_length=2, max_length=100)]
    message: Annotated[Text, StringConstraints(min_length=5, max_length=700)]
    filters: CampaignFilters


class PreviewInput(Strict):
    filters: CampaignFilters


def segment(repo: ClinicRepository, filters: CampaignFilters, limit: int = 5000) -> list[Record]:
    """Clientes ativos que atendem a todos os filtros, com a informação de autorização de WhatsApp."""
    return _rows(repo, """
        WITH visits AS (
            SELECT client_id, count(*) AS total, max(starts_at) AS last_visit
            FROM clinic_manager.appointments WHERE tenant_id = :tenant AND status = 'completed' GROUP BY client_id
        )
        SELECT client.id, client.full_name, client.phone, client.whatsapp_opt_in,
               coalesce(visits.total, 0) AS visits, visits.last_visit,
               client.phone IS NOT NULL AND client.whatsapp_opt_in AND NOT coalesce(contact.opted_out, false) AS reachable
        FROM clinic_manager.clients client
        LEFT JOIN visits ON visits.client_id = client.id
        LEFT JOIN clinic_manager.wa_contacts contact ON contact.tenant_id = client.tenant_id AND contact.phone = client.phone
        WHERE client.tenant_id = :tenant AND client.active
          AND (cardinality(CAST(:did AS uuid[])) = 0 OR EXISTS (
                SELECT FROM clinic_manager.appointments item WHERE item.tenant_id = client.tenant_id
                AND item.client_id = client.id AND item.status = 'completed' AND item.procedure_id = ANY(CAST(:did AS uuid[]))))
          AND NOT EXISTS (
                SELECT FROM clinic_manager.appointments item WHERE item.tenant_id = client.tenant_id
                AND item.client_id = client.id AND item.status <> 'cancelled'
                AND item.procedure_id = ANY(CAST(:never AS uuid[])))
          AND (CAST(:min_days AS int) IS NULL OR visits.last_visit < now() - make_interval(days => CAST(:min_days AS int)))
          AND (CAST(:max_days AS int) IS NULL OR visits.last_visit >= now() - make_interval(days => CAST(:max_days AS int)))
          AND (CAST(:min_visits AS int) IS NULL OR coalesce(visits.total, 0) >= CAST(:min_visits AS int))
          AND (CAST(:month AS int) IS NULL OR extract(month FROM client.birth_date) = CAST(:month AS int))
          AND (:source = '' OR lower(client.referral_source) = lower(:source))
          AND (CAST(:package AS boolean) IS NULL OR CAST(:package AS boolean) = EXISTS (
                SELECT FROM clinic_manager.packages package WHERE package.tenant_id = client.tenant_id
                AND package.client_id = client.id AND package.status = 'active'
                AND (package.expires_on IS NULL OR package.expires_on >= CURRENT_DATE)))
          AND (NOT CAST(:no_future AS boolean) OR NOT EXISTS (
                SELECT FROM clinic_manager.appointments item WHERE item.tenant_id = client.tenant_id
                AND item.client_id = client.id AND item.starts_at > now() AND item.status IN ('scheduled', 'confirmed')))
        ORDER BY client.full_name LIMIT :limit
    """, did=[str(item) for item in filters.did_procedure_ids], never=[str(item) for item in filters.never_procedure_ids],
        min_days=filters.last_visit_min_days, max_days=filters.last_visit_max_days, min_visits=filters.min_visits,
        month=filters.birthday_month, source=filters.referral_source, package=filters.has_active_package,
        no_future=filters.no_future_appointment, limit=limit)


@router.post("/campaigns/preview")
def preview_campaign(tenant_id: UUID, body: PreviewInput, database: Data, identity: CurrentUser) -> dict:
    with clinic(database, identity, tenant_id, admin=True) as repo:
        people = segment(repo, body.filters)
        reachable = [person for person in people if person["reachable"]]
        return {"total": len(people), "reachable": len(reachable),
                "sample": [{"full_name": person["full_name"], "visits": person["visits"],
                            "last_visit": person["last_visit"], "reachable": person["reachable"]} for person in people[:30]]}


def campaigns_of(repo: ClinicRepository, campaign_id: UUID | None = None) -> list[Record]:
    return _rows(repo, """
        SELECT campaign.id, campaign.name, campaign.message, campaign.filters, campaign.status, campaign.created_at,
               count(target.client_id) AS total,
               count(target.client_id) FILTER (WHERE target.status = 'sent') AS sent,
               count(target.client_id) FILTER (WHERE target.status = 'pending') AS pending,
               count(target.client_id) FILTER (WHERE target.status IN ('failed', 'skipped')) AS failed
        FROM clinic_manager.campaigns campaign
        LEFT JOIN clinic_manager.campaign_recipients target ON target.tenant_id = campaign.tenant_id
         AND target.campaign_id = campaign.id
        WHERE campaign.tenant_id = :tenant AND (CAST(:id AS uuid) IS NULL OR campaign.id = :id)
        GROUP BY campaign.id ORDER BY campaign.created_at DESC LIMIT 100
    """, id=campaign_id)


@router.get("/campaigns")
def list_campaigns(tenant_id: UUID, database: Data, identity: CurrentUser) -> list[dict]:
    with clinic(database, identity, tenant_id, admin=True) as repo:
        return campaigns_of(repo)


@router.post("/campaigns", status_code=201)
def create_campaign(tenant_id: UUID, body: CampaignInput, database: Data, identity: CurrentUser) -> dict:
    with clinic(database, identity, tenant_id, admin=True) as repo:
        targets = [person for person in segment(repo, body.filters, limit=2000) if person["reachable"]]
        if not targets:
            raise HTTPException(409, "Nenhum cliente deste filtro autorizou mensagens pelo WhatsApp.")
        campaign = _row(repo, """INSERT INTO clinic_manager.campaigns (tenant_id, name, message, filters, created_by)
            VALUES (:tenant, :name, :message, CAST(:filters AS jsonb), :actor) RETURNING id""",
            name=body.name, message=body.message, filters=body.filters.model_dump_json(), actor=repo.actor)
        repo.connection.execute(text("""
            INSERT INTO clinic_manager.campaign_recipients (tenant_id, campaign_id, client_id)
            SELECT :tenant, :campaign, unnest(CAST(:clients AS uuid[]))
        """), {"tenant": tenant_id, "campaign": campaign["id"], "clients": [str(person["id"]) for person in targets]})
        return campaigns_of(repo, campaign["id"])[0]


@router.post("/campaigns/{campaign_id}/cancel")
def cancel_campaign(tenant_id: UUID, campaign_id: UUID, database: Data, identity: CurrentUser) -> dict:
    with clinic(database, identity, tenant_id, admin=True) as repo:
        require(_row(repo, """UPDATE clinic_manager.campaigns SET status = 'cancelled'
            WHERE tenant_id = :tenant AND id = :id AND status = 'sending' RETURNING id""", id=campaign_id),
                "Campanha em envio")
        return campaigns_of(repo, campaign_id)[0]


def render_campaign(message: str, name: str | None) -> str:
    first = (name or "").split(" ")[0]
    body = message.replace("{nome}", first or "").replace(" ,", ",").strip()
    return f"{body}\n\n(Para não receber mensagens, responda SAIR.)"
