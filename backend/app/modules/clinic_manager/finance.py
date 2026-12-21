"""Rotas da fase 3 do Clinic Manager: comanda, caixa, despesas, estoque e relatórios."""

from collections import defaultdict
from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import text

from ...dependencies import CurrentUser, Data
from .credits import balance, lock_client
from .finance_models import (
    METHODS,
    DiscountInput,
    ExpenseInput,
    Fee,
    PaymentInput,
    ProductInput,
    SaleCreate,
    SaleItemInput,
    StockAdjust,
    StockEntry,
    StockUse,
    commissions,
    share,
)
from .growth import (
    drop_pending_gift_card,
    gift_card_for_payment,
    gift_card_item,
    on_close,
    subscription_item,
)
from .models import CLINIC_TZ
from .records import packages_of, usable_package
from .repository import ClinicRepository, Record
from .routes import clinic, require

router = APIRouter(prefix="/api/v1/tenants/{tenant_id}/clinic", tags=["Clinic Manager"])
PRODUCT_FIELDS = "id, name, usage, unit, sale_price_cents, min_stock, commission_bp, active"


def _rows(repo: ClinicRepository, query: str, **params: Any) -> list[Record]:
    return repo._all(query, **params)


def _row(repo: ClinicRepository, query: str, **params: Any) -> Record | None:
    return repo._one(query, **params)


def _today() -> date:
    return datetime.now(CLINIC_TZ).date()


def _bounds(first: date, last: date) -> tuple[datetime, datetime]:
    return (datetime.combine(first, time(0), CLINIC_TZ).astimezone(UTC),
            datetime.combine(last, time(0), CLINIC_TZ).astimezone(UTC))


def _lock(repo: ClinicRepository) -> None:
    repo.connection.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('clinic-stock:' || :tenant, 0))"),
                            {"tenant": str(repo.tenant)})


# --- Taxas das formas de pagamento ---------------------------------------------------------------

def fees_of(repo: ClinicRepository) -> dict[str, int]:
    stored = {row["method"]: row["fee_bp"] for row in _rows(
        repo, "SELECT method, fee_bp FROM clinic_manager.payment_fees WHERE tenant_id = :tenant")}
    return {method: stored.get(method, 0) for method in METHODS}


@router.get("/finance/fees")
def get_fees(tenant_id: UUID, database: Data, identity: CurrentUser) -> dict[str, int]:
    with clinic(database, identity, tenant_id) as repo:
        return fees_of(repo)


@router.put("/finance/fees")
def put_fees(tenant_id: UUID, body: list[Fee], database: Data, identity: CurrentUser) -> dict[str, int]:
    with clinic(database, identity, tenant_id, admin=True) as repo:
        for fee in body:
            repo.connection.execute(text("""
                INSERT INTO clinic_manager.payment_fees (tenant_id, method, fee_bp) VALUES (:tenant, :method, :fee)
                ON CONFLICT (tenant_id, method) DO UPDATE SET fee_bp = EXCLUDED.fee_bp
            """), {"tenant": tenant_id, "method": fee.method, "fee": fee.fee_bp})
        return fees_of(repo)


# --- Produtos e estoque --------------------------------------------------------------------------

def products_of(repo: ClinicRepository, product_id: UUID | None = None) -> list[Record]:
    rows = _rows(repo, f"""
        SELECT {', '.join('product.' + name.strip() for name in PRODUCT_FIELDS.split(','))},
               coalesce(sum(lot.quantity), 0)::int AS stock,
               min(lot.expires_on) FILTER (WHERE lot.quantity > 0) AS next_expiry
        FROM clinic_manager.products product
        LEFT JOIN clinic_manager.stock_lots lot ON lot.tenant_id = product.tenant_id AND lot.product_id = product.id
        WHERE product.tenant_id = :tenant AND (CAST(:id AS uuid) IS NULL OR product.id = CAST(:id AS uuid))
        GROUP BY product.id ORDER BY product.active DESC, lower(product.name) LIMIT 1000
    """, id=product_id)
    soon = _today() + timedelta(days=30)
    for row in rows:
        row["low_stock"] = row["active"] and row["stock"] <= row["min_stock"]
        row["expiring"] = bool(row["next_expiry"] and row["next_expiry"] <= soon)
    return rows


@router.get("/products")
def list_products(tenant_id: UUID, database: Data, identity: CurrentUser) -> list[dict]:
    with clinic(database, identity, tenant_id) as repo:
        return products_of(repo)


@router.post("/products", status_code=201)
def create_product(tenant_id: UUID, body: ProductInput, database: Data, identity: CurrentUser) -> dict:
    with clinic(database, identity, tenant_id, admin=True) as repo:
        values = body.model_dump()
        created = _row(repo, f"""
            INSERT INTO clinic_manager.products (tenant_id, {', '.join(values)})
            VALUES (:tenant, {', '.join(':' + name for name in values)}) RETURNING id
        """, **values)
        return products_of(repo, created["id"])[0]


@router.put("/products/{product_id}")
def update_product(tenant_id: UUID, product_id: UUID, body: ProductInput, database: Data,
                   identity: CurrentUser) -> dict:
    with clinic(database, identity, tenant_id, admin=True) as repo:
        values = body.model_dump()
        require(_row(repo, f"""
            UPDATE clinic_manager.products SET {', '.join(f'{name} = :{name}' for name in values)}
            WHERE tenant_id = :tenant AND id = :id RETURNING id
        """, id=product_id, **values), "Produto")
        return products_of(repo, product_id)[0]


@router.get("/products/{product_id}/lots")
def product_lots(tenant_id: UUID, product_id: UUID, database: Data, identity: CurrentUser) -> list[dict]:
    with clinic(database, identity, tenant_id) as repo:
        return _rows(repo, """SELECT id, lot_code, expires_on, unit_cost_cents, quantity, received_at
            FROM clinic_manager.stock_lots WHERE tenant_id = :tenant AND product_id = :product
            ORDER BY quantity = 0, expires_on NULLS LAST, received_at""", product=product_id)


def _movement(repo: ClinicRepository, **values: Any) -> None:
    repo.connection.execute(text("""
        INSERT INTO clinic_manager.stock_movements (tenant_id, product_id, lot_id, kind, quantity, appointment_id,
            sale_id, reason, actor_id)
        VALUES (:tenant, :product_id, :lot_id, :kind, :quantity, :appointment_id, :sale_id, :reason, :actor)
    """), {"tenant": repo.tenant, "actor": repo.actor, "appointment_id": None, "sale_id": None, "reason": "",
           **values})


@router.post("/products/{product_id}/entries", status_code=201)
def stock_entry(tenant_id: UUID, product_id: UUID, body: StockEntry, database: Data, identity: CurrentUser) -> dict:
    with clinic(database, identity, tenant_id, admin=True) as repo:
        require(_row(repo, "SELECT id FROM clinic_manager.products WHERE tenant_id = :tenant AND id = :id",
                     id=product_id), "Produto")
        _lock(repo)
        lot = _row(repo, """
            INSERT INTO clinic_manager.stock_lots (tenant_id, product_id, lot_code, expires_on, unit_cost_cents, quantity)
            VALUES (:tenant, :product, :lot_code, :expires_on, :unit_cost_cents, :quantity) RETURNING id
        """, product=product_id, **body.model_dump())
        _movement(repo, product_id=product_id, lot_id=lot["id"], kind="entry", quantity=body.quantity,
                  reason=f"Lote {body.lot_code}".strip() if body.lot_code else "Entrada")
        return products_of(repo, product_id)[0]


@router.post("/products/{product_id}/adjust")
def stock_adjust(tenant_id: UUID, product_id: UUID, body: StockAdjust, database: Data, identity: CurrentUser) -> dict:
    with clinic(database, identity, tenant_id, admin=True) as repo:
        _lock(repo)
        lot = require(_row(repo, """SELECT id, quantity FROM clinic_manager.stock_lots
            WHERE tenant_id = :tenant AND id = :id AND product_id = :product""", id=body.lot_id, product=product_id),
            "Lote")
        delta = body.quantity - lot["quantity"] if body.kind == "adjust" else -body.quantity
        if delta == 0:
            raise HTTPException(422, "O saldo informado é igual ao atual.")
        if lot["quantity"] + delta < 0:
            raise HTTPException(409, "A perda é maior que o saldo do lote.")
        _row(repo, "UPDATE clinic_manager.stock_lots SET quantity = quantity + :delta WHERE tenant_id = :tenant "
                   "AND id = :id RETURNING id", id=body.lot_id, delta=delta)
        _movement(repo, product_id=product_id, lot_id=body.lot_id, kind=body.kind, quantity=delta, reason=body.reason)
        return products_of(repo, product_id)[0]


def take_stock(repo: ClinicRepository, product_id: UUID, quantity: int, kind: str, *,
               appointment_id: UUID | None = None, sale_id: UUID | None = None, reason: str = "") -> None:
    """Baixa FIFO por validade (lote que vence primeiro sai primeiro). Recusa se faltar saldo."""
    _lock(repo)
    lots = _rows(repo, """SELECT id, quantity FROM clinic_manager.stock_lots
        WHERE tenant_id = :tenant AND product_id = :product AND quantity > 0
        ORDER BY expires_on NULLS LAST, received_at, id""", product=product_id)
    if sum(lot["quantity"] for lot in lots) < quantity:
        name = _row(repo, "SELECT name FROM clinic_manager.products WHERE tenant_id = :tenant AND id = :id",
                    id=product_id)
        raise HTTPException(409, f"Estoque insuficiente de {name['name'] if name else 'produto'}.")
    left = quantity
    for lot in lots:
        if not left:
            break
        taken = min(left, lot["quantity"])
        done = repo.connection.execute(text("SELECT clinic_manager.take_from_lot(:tenant, :lot, :amount)"),
                                       {"tenant": repo.tenant, "lot": lot["id"], "amount": taken}).scalar()
        if not done:
            raise HTTPException(409, "O estoque mudou durante a baixa. Tente de novo.")
        _movement(repo, product_id=product_id, lot_id=lot["id"], kind=kind, quantity=-taken,
                  appointment_id=appointment_id, sale_id=sale_id, reason=reason)
        left -= taken


@router.post("/stock/use", status_code=201)
def stock_use(tenant_id: UUID, body: StockUse, database: Data, identity: CurrentUser) -> dict:
    with clinic(database, identity, tenant_id) as repo:
        found = products_of(repo, body.product_id)
        product = require(found[0] if found else None, "Produto")
        if body.appointment_id:
            require(repo.appointment(body.appointment_id), "Atendimento")
        take_stock(repo, body.product_id, body.quantity, "use", appointment_id=body.appointment_id,
                   reason=body.reason or "Consumo em atendimento")
        return products_of(repo, product["id"])[0]


@router.get("/stock/movements")
def movements(tenant_id: UUID, database: Data, identity: CurrentUser,
              limit: Annotated[int, Query(ge=1, le=500)] = 100) -> list[dict]:
    with clinic(database, identity, tenant_id) as repo:
        return _rows(repo, """
            SELECT movement.id, movement.product_id, product.name AS product, lot.lot_code, movement.kind,
                   movement.quantity, movement.appointment_id, movement.sale_id, movement.reason, movement.created_at
            FROM clinic_manager.stock_movements movement
            JOIN clinic_manager.products product ON product.tenant_id = movement.tenant_id AND product.id = movement.product_id
            LEFT JOIN clinic_manager.stock_lots lot ON lot.tenant_id = movement.tenant_id AND lot.id = movement.lot_id
            WHERE movement.tenant_id = :tenant ORDER BY movement.created_at DESC LIMIT :limit
        """, limit=limit)


# --- Comanda -------------------------------------------------------------------------------------

def sale_detail(repo: ClinicRepository, sale_id: UUID) -> Record:
    sale = require(_row(repo, """
        SELECT sale.id, sale.client_id, client.full_name AS client_name, sale.appointment_id, sale.status,
               sale.discount_cents, sale.notes, sale.created_at, sale.closed_at
        FROM clinic_manager.sales sale
        LEFT JOIN clinic_manager.clients client ON client.tenant_id = sale.tenant_id AND client.id = sale.client_id
        WHERE sale.tenant_id = :tenant AND sale.id = :id
    """, id=sale_id), "Comanda")
    sale["items"] = _rows(repo, """
        SELECT item.id, item.kind, item.procedure_id, item.product_id, item.package_id, item.professional_id,
               person.name AS professional, item.description, item.quantity, item.unit_price_cents, item.commission_bp,
               item.prepaid_sessions, item.session_package_id, item.subscription_id, item.cycle_start, item.gift_card_id
        FROM clinic_manager.sale_items item
        LEFT JOIN clinic_manager.professionals person ON person.tenant_id = item.tenant_id AND person.id = item.professional_id
        WHERE item.tenant_id = :tenant AND item.sale_id = :sale ORDER BY item.created_at, item.id
    """, sale=sale_id)
    sale["payments"] = _rows(repo, """SELECT id, method, installments, amount_cents, fee_bp, gift_card_id, created_at
        FROM clinic_manager.sale_payments WHERE tenant_id = :tenant AND sale_id = :sale ORDER BY created_at, id""",
        sale=sale_id)
    gross = sum(item["quantity"] * item["unit_price_cents"] for item in sale["items"])
    sale["gross_cents"] = gross
    sale["total_cents"] = max(gross - sale["discount_cents"], 0)
    sale["paid_cents"] = sum(payment["amount_cents"] for payment in sale["payments"])
    sale["fees_cents"] = sum(share(payment["amount_cents"], payment["fee_bp"]) for payment in sale["payments"])
    sale["due_cents"] = sale["total_cents"] - sale["paid_cents"]
    sale["client_balance_cents"] = balance(repo, sale["client_id"]) if sale["client_id"] else None
    return sale


def _credit_used(sale: Record) -> int:
    return sum(payment["amount_cents"] for payment in sale["payments"] if payment["method"] == "saldo_cliente")


def _open_sale(repo: ClinicRepository, sale_id: UUID) -> Record:
    sale = require(_row(repo, "SELECT id, status, appointment_id, client_id FROM clinic_manager.sales WHERE tenant_id = :tenant "
                              "AND id = :id FOR UPDATE", id=sale_id), "Comanda")
    if sale["status"] != "open":
        raise HTTPException(409, "A comanda já foi fechada ou cancelada.")
    return sale


def _add_item(repo: ClinicRepository, sale_id: UUID, values: Record) -> None:
    repo.connection.execute(text("""
        INSERT INTO clinic_manager.sale_items (tenant_id, sale_id, kind, procedure_id, product_id, package_id,
            professional_id, description, quantity, unit_price_cents, commission_bp, prepaid_sessions, session_package_id,
            subscription_id, cycle_start, gift_card_id)
        VALUES (:tenant, :sale, :kind, :procedure_id, :product_id, :package_id, :professional_id, :description,
            :quantity, :unit_price_cents, :commission_bp, :prepaid_sessions, :session_package_id,
            :subscription_id, :cycle_start, :gift_card_id)
    """), {"tenant": repo.tenant, "sale": sale_id, "procedure_id": None, "product_id": None, "package_id": None,
           "professional_id": None, "commission_bp": 0, "prepaid_sessions": 0, "session_package_id": None,
           "subscription_id": None, "cycle_start": None, "gift_card_id": None, **values})


def _session_from(repo: ClinicRepository, client_id: UUID | None, procedure_id: UUID, package_id: UUID | None,
                  quantity: int) -> Record | None:
    """Sessão já paga (pacote ou pré-venda) para baixar na comanda: a escolhida ou, sem escolha, nenhuma."""
    if package_id is None:
        return None
    if client_id is None:
        raise HTTPException(422, "Escolha o cliente da comanda para usar uma sessão já paga.")
    lock_client(repo, client_id)
    chosen = next((row for row in packages_of(repo, client_id) if row["id"] == package_id), None)
    if chosen is None or chosen["procedure_id"] != procedure_id or chosen["status"] != "active" \
            or chosen["sessions_left"] < quantity or (chosen["expires_on"] and chosen["expires_on"] < _today()):
        raise HTTPException(409, "Este cliente não tem sessões já pagas livres deste procedimento.")
    return chosen


def _professional_commission(repo: ClinicRepository, professional_id: UUID | None) -> int:
    if professional_id is None:
        return 0
    person = require(repo.catalog_item("professionals", professional_id), "Profissional")
    return person["commission_bp"]


@router.get("/sales")
def list_sales(tenant_id: UUID, database: Data, identity: CurrentUser,
               status: Annotated[str, Query(pattern="^(open|closed|cancelled)$")] = "open",
               start: Annotated[date | None, Query(alias="from")] = None,
               end: Annotated[date | None, Query(alias="to")] = None) -> list[dict]:
    with clinic(database, identity, tenant_id) as repo:
        first, last = (start or _today() - timedelta(days=30)), (end or _today() + timedelta(days=1))
        lower, upper = _bounds(first, last)
        ids = _rows(repo, """SELECT id FROM clinic_manager.sales WHERE tenant_id = :tenant AND status = :status
            AND (:status = 'open' OR coalesce(closed_at, created_at) BETWEEN :lower AND :upper)
            ORDER BY created_at DESC LIMIT 200""", status=status, lower=lower, upper=upper)
        return [sale_detail(repo, row["id"]) for row in ids]


@router.post("/sales", status_code=201)
def create_sale(tenant_id: UUID, body: SaleCreate, database: Data, identity: CurrentUser) -> dict:
    with clinic(database, identity, tenant_id) as repo:
        client_id = body.client_id
        appointment = None
        if body.appointment_id:
            appointment = require(repo.appointment(body.appointment_id), "Atendimento")
            if appointment["kind"] != "appointment" or appointment["status"] in ("cancelled", "no_show"):
                raise HTTPException(409, "Só atendimentos ativos ou concluídos têm comanda.")
            # Vários procedimentos no mesmo atendimento: uma comanda, presa ao primeiro horário do grupo.
            anchor = appointment["group_id"] or appointment["id"]
            existing = _row(repo, """SELECT id FROM clinic_manager.sales WHERE tenant_id = :tenant
                AND appointment_id = :appointment AND status <> 'cancelled'""", appointment=anchor)
            if existing:
                return sale_detail(repo, existing["id"])
            client_id = appointment["client_id"]
        if client_id:
            require(repo.client(client_id), "Cliente")
        sale = _row(repo, """INSERT INTO clinic_manager.sales (tenant_id, client_id, appointment_id, created_by)
            VALUES (:tenant, :client, :appointment, :actor) RETURNING id""",
            client=client_id, appointment=anchor if appointment else None, actor=repo.actor)
        if appointment:
            for member in repo.group(anchor) or [appointment]:
                appointment_item(repo, sale["id"], member)
        return sale_detail(repo, sale["id"])


def appointment_item(repo: ClinicRepository, sale_id: UUID, appointment: Record) -> None:
    """Item do procedimento de um horário na comanda (sessão do pacote, sessão já paga ou valor do atendimento)."""
    from_package = appointment["package_id"] is not None
    prepaid = None
    if not from_package:  # cliente com sessão já paga deste procedimento: baixa automática
        lock_client(repo, appointment["client_id"])
        prepaid = usable_package(repo, appointment["client_id"], appointment["procedure_id"], _today())
    if prepaid:
        _add_item(repo, sale_id, {
            "kind": "procedure", "procedure_id": appointment["procedure_id"],
            "professional_id": appointment["professional_id"],
            "description": f"{appointment['label']} (sessão já paga)"[:160], "quantity": 1,
            "unit_price_cents": 0, "commission_bp": 0, "session_package_id": prepaid["id"],
        })
        return
    _add_item(repo, sale_id, {
        "kind": "procedure", "procedure_id": appointment["procedure_id"],
        "professional_id": appointment["professional_id"],
        "description": (f"{appointment['label']} (sessão do pacote)" if from_package
                        else appointment["label"])[:160],
        "quantity": 1, "unit_price_cents": appointment["price_cents"],
        "commission_bp": 0 if from_package else _professional_commission(repo, appointment["professional_id"]),
    })


@router.get("/sales/{sale_id}")
def get_sale(tenant_id: UUID, sale_id: UUID, database: Data, identity: CurrentUser) -> dict:
    with clinic(database, identity, tenant_id) as repo:
        return sale_detail(repo, sale_id)


@router.post("/sales/{sale_id}/items", status_code=201)
def add_sale_item(tenant_id: UUID, sale_id: UUID, body: SaleItemInput, database: Data, identity: CurrentUser) -> dict:
    with clinic(database, identity, tenant_id) as repo:
        sale = _open_sale(repo, sale_id)
        commission = _professional_commission(repo, body.professional_id)
        if body.kind == "procedure":
            procedure = require(repo.catalog_item("procedures", body.procedure_id), "Procedimento")
            values = {"procedure_id": body.procedure_id, "description": procedure["name"],
                      "unit_price_cents": procedure["price_cents"] if body.unit_price_cents is None else body.unit_price_cents,
                      "commission_bp": commission, "prepaid_sessions": body.prepaid_sessions}
            if body.prepaid_sessions and not sale["client_id"]:
                raise HTTPException(422, "Escolha o cliente da comanda para deixar sessões para depois.")
            session = _session_from(repo, sale["client_id"], body.procedure_id, body.session_package_id, body.quantity)
            if session:
                values |= {"description": f"{procedure['name']} (sessão já paga)"[:160], "unit_price_cents": 0,
                           "commission_bp": 0, "session_package_id": session["id"]}
        elif body.kind == "product":
            found = products_of(repo, body.product_id)
            product = require(found[0] if found else None, "Produto")
            if product["usage"] == "use" or not product["active"]:
                raise HTTPException(409, "Este produto não está à venda.")
            values = {"product_id": body.product_id, "description": product["name"],
                      "unit_price_cents": product["sale_price_cents"] if body.unit_price_cents is None
                      else body.unit_price_cents,
                      # Comissão de produto: a do produto, se o vendedor for informado.
                      "commission_bp": product["commission_bp"] if body.professional_id else 0}
        elif body.kind == "subscription":
            values = subscription_item(repo, sale, body.subscription_id, body.cycle_start)
        elif body.kind == "gift_card":
            if body.gift_expires_on and body.gift_expires_on <= _today():
                raise HTTPException(422, "A validade do vale-presente precisa ser futura.")
            values = gift_card_item(repo, sale, body.gift_amount_cents, body.recipient_name, body.gift_expires_on)
        else:
            package = require(_row(repo, """SELECT package.id, package.client_id, package.price_cents, package.status,
                    package.sale_id, procedure.name FROM clinic_manager.packages package
                JOIN clinic_manager.procedures procedure ON procedure.tenant_id = package.tenant_id
                 AND procedure.id = package.procedure_id
                WHERE package.tenant_id = :tenant AND package.id = :id""", id=body.package_id), "Pacote")
            current = _row(repo, "SELECT client_id FROM clinic_manager.sales WHERE tenant_id = :tenant AND id = :id",
                           id=sale_id)
            if package["status"] != "active" or (current["client_id"] and current["client_id"] != package["client_id"]):
                raise HTTPException(409, "O pacote está cancelado ou é de outro cliente.")
            if package["sale_id"]:
                raise HTTPException(409, "Essas sessões já foram pagas (pré-venda).")
            charged = _row(repo, """SELECT 1 AS charged FROM clinic_manager.sale_items item
                JOIN clinic_manager.sales sale ON sale.tenant_id = item.tenant_id AND sale.id = item.sale_id
                WHERE item.tenant_id = :tenant AND item.package_id = :package AND sale.status <> 'cancelled' LIMIT 1""",
                package=body.package_id)
            if charged:
                raise HTTPException(409, "Este pacote já foi cobrado em outra comanda.")
            values = {"package_id": body.package_id, "description": f"Pacote: {package['name']}"[:160],
                      "unit_price_cents": package["price_cents"], "commission_bp": commission}
        _add_item(repo, sale["id"], {"kind": body.kind, "professional_id": body.professional_id,
                                     "quantity": body.quantity, **values})
        return sale_detail(repo, sale_id)


@router.delete("/sales/{sale_id}/items/{item_id}")
def remove_sale_item(tenant_id: UUID, sale_id: UUID, item_id: UUID, database: Data, identity: CurrentUser) -> dict:
    with clinic(database, identity, tenant_id) as repo:
        _open_sale(repo, sale_id)
        removed = require(_row(repo, "DELETE FROM clinic_manager.sale_items WHERE tenant_id = :tenant AND sale_id = :sale "
                                     "AND id = :id RETURNING id, gift_card_id", sale=sale_id, id=item_id), "Item")
        drop_pending_gift_card(repo, removed["gift_card_id"])
        return sale_detail(repo, sale_id)


@router.put("/sales/{sale_id}/discount")
def sale_discount(tenant_id: UUID, sale_id: UUID, body: DiscountInput, database: Data, identity: CurrentUser) -> dict:
    with clinic(database, identity, tenant_id) as repo:
        _open_sale(repo, sale_id)
        if body.discount_cents > sale_detail(repo, sale_id)["gross_cents"]:
            raise HTTPException(422, "O desconto é maior que o total.")
        _row(repo, "UPDATE clinic_manager.sales SET discount_cents = :discount, notes = :notes "
                   "WHERE tenant_id = :tenant AND id = :id RETURNING id",
             id=sale_id, discount=body.discount_cents, notes=body.notes)
        return sale_detail(repo, sale_id)


@router.post("/sales/{sale_id}/payments", status_code=201)
def add_payment(tenant_id: UUID, sale_id: UUID, body: PaymentInput, database: Data, identity: CurrentUser) -> dict:
    with clinic(database, identity, tenant_id) as repo:
        _open_sale(repo, sale_id)
        current = sale_detail(repo, sale_id)
        if body.amount_cents > current["due_cents"]:
            raise HTTPException(422, "O pagamento passa do valor em aberto.")
        fee = 0
        card = None
        if body.method == "vale_presente":
            card = gift_card_for_payment(repo, body.gift_card_code, body.amount_cents)
        elif body.method == "saldo_cliente":
            if not current["client_id"]:
                raise HTTPException(422, "Escolha o cliente da comanda para usar o saldo dele.")
            available = balance(repo, current["client_id"]) - _credit_used(current)
            if body.amount_cents > available:
                raise HTTPException(422, "O cliente não tem crédito suficiente para este valor.")
        else:
            fee = fees_of(repo)[body.method]
        repo.connection.execute(text("""
            INSERT INTO clinic_manager.sale_payments (tenant_id, sale_id, method, installments, amount_cents, fee_bp,
                gift_card_id)
            VALUES (:tenant, :sale, :method, :installments, :amount, :fee, :card)
        """), {"tenant": tenant_id, "sale": sale_id, "method": body.method, "installments": body.installments,
               "amount": body.amount_cents, "fee": fee, "card": card})
        return sale_detail(repo, sale_id)


@router.delete("/sales/{sale_id}/payments/{payment_id}")
def remove_payment(tenant_id: UUID, sale_id: UUID, payment_id: UUID, database: Data, identity: CurrentUser) -> dict:
    with clinic(database, identity, tenant_id) as repo:
        _open_sale(repo, sale_id)
        require(_row(repo, "DELETE FROM clinic_manager.sale_payments WHERE tenant_id = :tenant AND sale_id = :sale "
                           "AND id = :id RETURNING id", sale=sale_id, id=payment_id), "Pagamento")
        return sale_detail(repo, sale_id)


@router.post("/sales/{sale_id}/close")
def close_sale(tenant_id: UUID, sale_id: UUID, database: Data, identity: CurrentUser) -> dict:
    with clinic(database, identity, tenant_id) as repo:
        _open_sale(repo, sale_id)
        current = sale_detail(repo, sale_id)
        if not current["items"]:
            raise HTTPException(409, "Inclua ao menos um item na comanda.")
        if current["due_cents"] != 0:
            raise HTTPException(409, "Os pagamentos precisam somar o total da comanda.")
        used = _credit_used(current)
        if used:
            if not current["client_id"]:
                raise HTTPException(409, "A comanda usa saldo do cliente, mas não tem cliente.")
            lock_client(repo, current["client_id"])
            if balance(repo, current["client_id"]) < used:
                raise HTTPException(409, "O saldo do cliente mudou e não cobre mais o valor usado. Ajuste o pagamento.")
            repo.connection.execute(text("""
                INSERT INTO clinic_manager.client_credits (tenant_id, client_id, amount_cents, kind, sale_id, reason,
                    created_by)
                VALUES (:tenant, :client, :amount, 'comanda', :sale, 'Usado na comanda', :actor)
            """), {"tenant": tenant_id, "client": current["client_id"], "amount": -used, "sale": sale_id,
                   "actor": repo.actor})
        prepaid: dict[UUID, list[int]] = {}
        for item in current["items"]:
            if item["prepaid_sessions"]:
                sessions, cents = prepaid.get(item["procedure_id"], [0, 0])
                prepaid[item["procedure_id"]] = [sessions + item["prepaid_sessions"],
                                                 cents + item["prepaid_sessions"] * item["unit_price_cents"]]
        if prepaid and not current["client_id"]:
            raise HTTPException(409, "A comanda tem sessões para depois, mas não tem cliente.")
        for procedure_id, (sessions, cents) in prepaid.items():
            if sessions > 60:
                raise HTTPException(409, "No máximo 60 sessões para depois por procedimento.")
            repo.connection.execute(text("""
                INSERT INTO clinic_manager.packages (tenant_id, client_id, procedure_id, sessions_total, price_cents,
                    notes, sale_id, created_by)
                VALUES (:tenant, :client, :procedure, :sessions, :cents, :notes, :sale, :actor)
            """), {"tenant": tenant_id, "client": current["client_id"], "procedure": procedure_id, "sessions": sessions,
                   "cents": cents, "notes": f"Pré-venda na comanda de {_today():%d/%m/%Y}", "sale": sale_id,
                   "actor": repo.actor})
        for item in current["items"]:
            if item["kind"] == "product":
                take_stock(repo, item["product_id"], item["quantity"], "sale", sale_id=sale_id,
                           appointment_id=current["appointment_id"], reason="Venda na comanda")
        on_close(repo, current)
        _row(repo, """UPDATE clinic_manager.sales SET status = 'closed', closed_at = now(), closed_by = :actor
                      WHERE tenant_id = :tenant AND id = :id RETURNING id""", id=sale_id, actor=repo.actor)
        _finish_appointment(repo, current["appointment_id"])
        return sale_detail(repo, sale_id)


def _finish_appointment(repo: ClinicRepository, appointment_id: UUID | None) -> None:
    """Fechar a comanda conclui o atendimento ainda aberto (como no Avec), se o horário já começou."""
    if not appointment_id:
        return
    for member in repo.group(appointment_id):  # todos os horários do atendimento (vários procedimentos)
        appointment = repo.appointment(member["id"], lock=True)
        if (appointment and appointment["status"] in ("scheduled", "confirmed", "checked_in")
                and appointment["starts_at"] <= datetime.now(UTC)):
            repo.update_appointment(member["id"], {"status": "completed"})


@router.post("/sales/{sale_id}/cancel")
def cancel_sale(tenant_id: UUID, sale_id: UUID, database: Data, identity: CurrentUser) -> dict:
    with clinic(database, identity, tenant_id) as repo:
        _open_sale(repo, sale_id)
        _row(repo, "UPDATE clinic_manager.sales SET status = 'cancelled' WHERE tenant_id = :tenant AND id = :id "
                   "RETURNING id", id=sale_id)
        return sale_detail(repo, sale_id)


# --- Caixa do dia (equipe) -----------------------------------------------------------------------

@router.get("/cash")
def cash(tenant_id: UUID, database: Data, identity: CurrentUser, day: date | None = None) -> dict:
    day = day or _today()
    with clinic(database, identity, tenant_id) as repo:
        lower, upper = _bounds(day, day + timedelta(days=1))
        rows = _rows(repo, """
            SELECT payment.method, count(DISTINCT payment.sale_id) AS sales, sum(payment.amount_cents)::bigint AS amount,
                   sum((payment.amount_cents * payment.fee_bp + 5000) / 10000)::bigint AS fees
            FROM clinic_manager.sale_payments payment
            JOIN clinic_manager.sales sale ON sale.tenant_id = payment.tenant_id AND sale.id = payment.sale_id
            WHERE payment.tenant_id = :tenant AND sale.status = 'closed' AND sale.closed_at >= :lower
              AND sale.closed_at < :upper
            GROUP BY payment.method ORDER BY payment.method
        """, lower=lower, upper=upper)
        count = _row(repo, """SELECT count(*) AS sales FROM clinic_manager.sales WHERE tenant_id = :tenant
            AND status = 'closed' AND closed_at >= :lower AND closed_at < :upper""", lower=lower, upper=upper)
        open_count = _row(repo, "SELECT count(*) AS open FROM clinic_manager.sales WHERE tenant_id = :tenant "
                                "AND status = 'open'")
        total = sum(row["amount"] for row in rows)
        fees = sum(row["fees"] for row in rows)
        return {"day": day.isoformat(), "methods": rows, "sales": count["sales"], "open_sales": open_count["open"],
                "gross_cents": total, "fees_cents": fees, "net_cents": total - fees}


# --- Despesas (administrador) --------------------------------------------------------------------

EXPENSE_FIELDS = "id, category, description, supplier, amount_cents, due_on, paid_on, cancelled, created_at"


@router.get("/expenses")
def list_expenses(tenant_id: UUID, database: Data, identity: CurrentUser,
                  start: Annotated[date | None, Query(alias="from")] = None,
                  end: Annotated[date | None, Query(alias="to")] = None) -> list[dict]:
    with clinic(database, identity, tenant_id, admin=True) as repo:
        first = start or _today().replace(day=1)
        last = end or (first + timedelta(days=32)).replace(day=1)
        return _rows(repo, f"""SELECT {EXPENSE_FIELDS} FROM clinic_manager.expenses WHERE tenant_id = :tenant
            AND ((due_on >= :first AND due_on < :last) OR (paid_on IS NULL AND NOT cancelled AND due_on < :last))
            ORDER BY due_on, created_at LIMIT 500""", first=first, last=last)


@router.post("/expenses", status_code=201)
def create_expense(tenant_id: UUID, body: ExpenseInput, database: Data, identity: CurrentUser) -> dict:
    with clinic(database, identity, tenant_id, admin=True) as repo:
        values = body.model_dump()
        return _row(repo, f"""INSERT INTO clinic_manager.expenses (tenant_id, {', '.join(values)}, created_by)
            VALUES (:tenant, {', '.join(':' + name for name in values)}, :actor) RETURNING {EXPENSE_FIELDS}""",
            actor=repo.actor, **values)


@router.put("/expenses/{expense_id}")
def update_expense(tenant_id: UUID, expense_id: UUID, body: ExpenseInput, database: Data, identity: CurrentUser) -> dict:
    with clinic(database, identity, tenant_id, admin=True) as repo:
        values = body.model_dump()
        return require(_row(repo, f"""UPDATE clinic_manager.expenses
            SET {', '.join(f'{name} = :{name}' for name in values)} WHERE tenant_id = :tenant AND id = :id
            RETURNING {EXPENSE_FIELDS}""", id=expense_id, **values), "Despesa")


def client_insights(repo: ClinicRepository, lower, upper, month: int | None = None) -> dict:
    """Relacionamento com clientes (sem valores): aniversariantes, sem retorno, taxa de retorno, horários e origem."""
    month = month or _today().month
    birthdays = _rows(repo, """SELECT id, full_name, phone, birth_date FROM clinic_manager.clients
        WHERE tenant_id = :tenant AND active AND extract(month FROM birth_date) = :month
        ORDER BY extract(day FROM birth_date) LIMIT 200""", month=month)
    inactive = _rows(repo, """
        SELECT client.id, client.full_name, client.phone, max(item.starts_at) AS last_visit
        FROM clinic_manager.clients client
        JOIN clinic_manager.appointments item ON item.tenant_id = client.tenant_id AND item.client_id = client.id
         AND item.status = 'completed'
        WHERE client.tenant_id = :tenant AND client.active
        GROUP BY client.id
        HAVING max(item.starts_at) < now() - interval '90 days'
           AND NOT bool_or(item.starts_at > now())
        ORDER BY max(item.starts_at) LIMIT 200""")
    # Retorno: dos clientes atendidos no período, quantos voltaram ou já têm novo horário depois.
    returning = _row(repo, """
        WITH served AS (
            SELECT client_id, max(starts_at) AS last_in_period FROM clinic_manager.appointments
            WHERE tenant_id = :tenant AND status = 'completed' AND starts_at >= :lower AND starts_at < :upper
            GROUP BY client_id
        )
        SELECT count(*) AS served,
               count(*) FILTER (WHERE EXISTS (
                   SELECT FROM clinic_manager.appointments later WHERE later.tenant_id = :tenant
                   AND later.client_id = served.client_id AND later.starts_at > served.last_in_period
                   AND later.status IN ('scheduled', 'confirmed', 'checked_in', 'completed'))) AS came_back,
               count(*) FILTER (WHERE NOT EXISTS (
                   SELECT FROM clinic_manager.appointments earlier WHERE earlier.tenant_id = :tenant
                   AND earlier.client_id = served.client_id AND earlier.status = 'completed'
                   AND earlier.starts_at < :lower)) AS first_timers
        FROM served""", lower=lower, upper=upper)
    # Mapa de calor: atendimentos (não cancelados) por dia da semana (0 = segunda) e hora local.
    heatmap = _rows(repo, """
        SELECT (extract(isodow FROM starts_at AT TIME ZONE 'America/Sao_Paulo')::int - 1) AS weekday,
               extract(hour FROM starts_at AT TIME ZONE 'America/Sao_Paulo')::int AS hour, count(*) AS total
        FROM clinic_manager.appointments
        WHERE tenant_id = :tenant AND kind = 'appointment' AND status <> 'cancelled'
          AND starts_at >= :lower AND starts_at < :upper
        GROUP BY 1, 2 ORDER BY 1, 2""", lower=lower, upper=upper)
    origins = _rows(repo, """
        SELECT coalesce(nullif(btrim(referral_source), ''), 'Não informado') AS source, count(*) AS clients
        FROM clinic_manager.clients WHERE tenant_id = :tenant AND created_at >= :lower AND created_at < :upper
        GROUP BY 1 ORDER BY 2 DESC LIMIT 30""", lower=lower, upper=upper)
    return {"birthdays": birthdays, "inactive_clients": inactive,
            "returning": {**returning, "rate": round(returning["came_back"] / returning["served"], 4)
                          if returning["served"] else 0},
            "heatmap": heatmap, "origins": origins}


@router.get("/client-insights")
def get_client_insights(tenant_id: UUID, database: Data, identity: CurrentUser,
                        start: Annotated[date | None, Query(alias="from")] = None,
                        end: Annotated[date | None, Query(alias="to")] = None) -> dict:
    first = start or _today().replace(day=1)
    last = end or (first + timedelta(days=32)).replace(day=1)
    if last <= first or (last - first).days > 366:
        raise HTTPException(422, "Escolha um período de 1 a 366 dias.")
    with clinic(database, identity, tenant_id) as repo:
        return client_insights(repo, *_bounds(first, last), month=first.month)


# --- Relatórios (administrador) ------------------------------------------------------------------

@router.get("/reports")
def reports(tenant_id: UUID, database: Data, identity: CurrentUser,
            start: Annotated[date | None, Query(alias="from")] = None,
            end: Annotated[date | None, Query(alias="to")] = None) -> dict:
    first = start or _today().replace(day=1)
    last = end or (first + timedelta(days=32)).replace(day=1)
    if last <= first or (last - first).days > 366:
        raise HTTPException(422, "Escolha um período de 1 a 366 dias.")
    with clinic(database, identity, tenant_id, admin=True) as repo:
        lower, upper = _bounds(first, last)
        sale_ids = [row["id"] for row in _rows(repo, """SELECT id FROM clinic_manager.sales WHERE tenant_id = :tenant
            AND status = 'closed' AND closed_at >= :lower AND closed_at < :upper LIMIT 5000""", lower=lower, upper=upper)]
        by_method: dict[str, int] = defaultdict(int)
        by_procedure: dict[str, int] = defaultdict(int)
        by_professional: dict[str, dict] = {}
        products_cents = gross = discounts = fees = 0
        for sale_id in sale_ids:
            sale = sale_detail(repo, sale_id)
            gross += sale["gross_cents"]
            discounts += sale["discount_cents"]
            fees += sale["fees_cents"]
            for payment in sale["payments"]:
                by_method[payment["method"]] += payment["amount_cents"]
            for item in commissions(sale["items"], sale["discount_cents"], sale["fees_cents"]):
                total = item["quantity"] * item["unit_price_cents"]
                if item["kind"] == "product":
                    products_cents += total
                elif item["kind"] == "procedure":
                    by_procedure[item["description"]] += total
                if item["professional_id"]:
                    entry = by_professional.setdefault(str(item["professional_id"]), {
                        "professional": item["professional"], "items": 0, "base_cents": 0, "commission_cents": 0})
                    entry["items"] += item["quantity"]
                    entry["base_cents"] += item["base_cents"]
                    entry["commission_cents"] += item["commission_cents"]
        expenses = _row(repo, """SELECT coalesce(sum(amount_cents), 0)::bigint AS paid FROM clinic_manager.expenses
            WHERE tenant_id = :tenant AND NOT cancelled AND paid_on >= :first AND paid_on < :last""",
            first=first, last=last)["paid"]
        agenda = _row(repo, """SELECT count(*) FILTER (WHERE status = 'completed') AS completed,
                   count(*) FILTER (WHERE status = 'no_show') AS no_show,
                   count(*) FILTER (WHERE status = 'cancelled') AS cancelled,
                   count(*) AS total
            FROM clinic_manager.appointments WHERE tenant_id = :tenant AND kind = 'appointment'
              AND starts_at >= :lower AND starts_at < :upper""", lower=lower, upper=upper)
        insights = client_insights(repo, lower, upper)
        net = gross - discounts - fees
        commission_total = sum(entry["commission_cents"] for entry in by_professional.values())
        stock = products_of(repo)
        return {
            "range_start": first.isoformat(), "range_end": last.isoformat(), "sales": len(sale_ids),
            "gross_cents": gross, "discount_cents": discounts, "fees_cents": fees, "net_cents": net,
            "products_cents": products_cents, "expenses_paid_cents": expenses, "commissions_cents": commission_total,
            "result_cents": net - expenses - commission_total,
            "by_method": dict(by_method),
            "by_procedure": sorted(({"procedure": key, "cents": value} for key, value in by_procedure.items()),
                                   key=lambda row: -row["cents"]),
            "by_professional": sorted(by_professional.values(), key=lambda row: -row["base_cents"]),
            "agenda": agenda,
            "no_show_rate": round(agenda["no_show"] / agenda["total"], 4) if agenda["total"] else 0,
            **insights,
            "low_stock": [item for item in stock if item["low_stock"]],
            "expiring_stock": [item for item in stock if item["expiring"]],
        }


@router.post("/sales/{sale_id}/email", status_code=202)
def email_receipt(tenant_id: UUID, sale_id: UUID, database: Data, identity: CurrentUser) -> dict:
    from .emails import enqueue

    with clinic(database, identity, tenant_id) as repo:
        sale = sale_detail(repo, sale_id)
        if sale["status"] != "closed" or not sale["client_id"]:
            raise HTTPException(409, "Só comandas fechadas e com cliente têm recibo.")
        return {"queued": enqueue(repo.connection, tenant_id, "receipt", f"{sale_id}:{_today():%Y%m%d}", identity.user_id)}


@router.get("/emails")
def recent_emails(tenant_id: UUID, database: Data, identity: CurrentUser) -> list[dict]:
    with clinic(database, identity, tenant_id, admin=True) as repo:
        return _rows(repo, """SELECT kind, status, last_error, created_at, sent_at FROM clinic_manager.email_outbox
            WHERE tenant_id = :tenant ORDER BY id DESC LIMIT 50""")
