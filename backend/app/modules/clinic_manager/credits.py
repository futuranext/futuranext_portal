"""Saldo do cliente no Clinic Manager: crédito a favor (positivo) ou dívida (negativo).

O extrato (clinic_manager.client_credits) é imutável: correção é um novo lançamento. A recepção vê o
saldo e usa o crédito como forma de pagamento na comanda ("Saldo do cliente"); lançar crédito ou dívida
à mão é do administrador.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import text

from ...dependencies import CurrentUser, Data
from .repository import ClinicRepository
from .routes import clinic, require

router = APIRouter(prefix="/api/v1/tenants/{tenant_id}/clinic", tags=["Clinic Manager"])


class CreditInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    amount_cents: int = Field(ge=-99_999_999, le=99_999_999)
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=300)]


def balance(repo: ClinicRepository, client_id: UUID) -> int:
    row = repo._one("SELECT coalesce(sum(amount_cents), 0)::bigint AS total FROM clinic_manager.client_credits "
                    "WHERE tenant_id = :tenant AND client_id = :client", client=client_id)
    return int(row["total"])


def lock_client(repo: ClinicRepository, client_id: UUID) -> None:
    """Serializa usos do saldo do mesmo cliente (duas comandas fechando ao mesmo tempo)."""
    repo.connection.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:name, 0))"),
                            {"name": f"clinic-credit:{repo.tenant}:{client_id}"})


def statement(repo: ClinicRepository, client_id: UUID) -> dict:
    moves = repo._all("""
        SELECT id, amount_cents, kind, sale_id, reason, created_at FROM clinic_manager.client_credits
        WHERE tenant_id = :tenant AND client_id = :client ORDER BY created_at DESC, id LIMIT 200
    """, client=client_id)
    return {"balance_cents": balance(repo, client_id), "moves": moves}


@router.get("/clients/{client_id}/credits")
def client_credits(tenant_id: UUID, client_id: UUID, database: Data, identity: CurrentUser) -> dict:
    with clinic(database, identity, tenant_id) as repo:
        require(repo.client(client_id), "Cliente")
        return statement(repo, client_id)


@router.post("/clients/{client_id}/credits", status_code=201)
def add_credit(tenant_id: UUID, client_id: UUID, body: CreditInput, database: Data, identity: CurrentUser) -> dict:
    if body.amount_cents == 0:
        raise HTTPException(422, "Informe um valor diferente de zero.")
    with clinic(database, identity, tenant_id, admin=True) as repo:
        require(repo.client(client_id), "Cliente")
        lock_client(repo, client_id)
        repo.connection.execute(text("""
            INSERT INTO clinic_manager.client_credits (tenant_id, client_id, amount_cents, kind, reason, created_by)
            VALUES (:tenant, :client, :amount, 'ajuste', :reason, :actor)
        """), {"tenant": tenant_id, "client": client_id, "amount": body.amount_cents, "reason": body.reason,
               "actor": repo.actor})
        return statement(repo, client_id)
