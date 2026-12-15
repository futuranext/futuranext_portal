"""Contratos da fase 3: comanda, pagamentos, despesas, estoque e relatórios."""

from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StringConstraints, model_validator

from .models import Strict

Method = Literal["dinheiro", "pix", "debito", "credito", "credito_parcelado", "outro"]
METHODS: tuple[str, ...] = ("dinheiro", "pix", "debito", "credito", "credito_parcelado", "outro")
# Pagamento com o crédito do cliente (saldo a favor): sem taxa, debitado do extrato ao fechar a comanda.
PaymentMethod = Literal["dinheiro", "pix", "debito", "credito", "credito_parcelado", "outro", "saldo_cliente",
                        "vale_presente"]
ExpenseCategory = Literal["aluguel", "pessoal", "produtos", "equipamentos", "marketing", "impostos", "servicos", "outros"]
Reason = Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)]


class Fee(Strict):
    method: Method
    fee_bp: int = Field(ge=0, le=3000)


class ProductInput(Strict):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=120)]
    usage: Literal["use", "sale", "both"] = "both"
    unit: Literal["un", "ml", "g", "cx", "fr"] = "un"
    sale_price_cents: int = Field(0, ge=0, le=99_999_999)
    min_stock: int = Field(0, ge=0, le=1_000_000)
    commission_bp: int = Field(0, ge=0, le=10000)
    active: bool = True


class StockEntry(Strict):
    quantity: int = Field(ge=1, le=1_000_000)
    lot_code: Annotated[str, StringConstraints(strip_whitespace=True, max_length=60)] = ""
    expires_on: date | None = None
    unit_cost_cents: int = Field(0, ge=0, le=99_999_999)


class StockAdjust(Strict):
    lot_id: UUID
    kind: Literal["adjust", "loss"] = "adjust"
    # Novo saldo do lote (contagem) para ajuste; quantidade perdida para perda.
    quantity: int = Field(ge=0, le=1_000_000)
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=200)]


class StockUse(Strict):
    product_id: UUID
    quantity: int = Field(ge=1, le=100_000)
    appointment_id: UUID | None = None
    reason: Reason = ""


class SaleCreate(Strict):
    client_id: UUID | None = None
    appointment_id: UUID | None = None


class SaleItemInput(Strict):
    kind: Literal["procedure", "product", "package", "subscription", "gift_card"]
    procedure_id: UUID | None = None
    product_id: UUID | None = None
    package_id: UUID | None = None
    professional_id: UUID | None = None
    quantity: int = Field(1, ge=1, le=1000)
    unit_price_cents: int | None = Field(None, ge=0, le=999_999_999)
    # Pré-venda: quantas das sessões ficam pagas para depois. Baixa: sessão já paga (pacote ou pré-venda).
    prepaid_sessions: int = Field(0, ge=0, le=60)
    session_package_id: UUID | None = None
    # Mensalidade do clube (mês de referência: o atual, se omitido) e vale-presente.
    subscription_id: UUID | None = None
    cycle_start: date | None = None
    gift_amount_cents: int | None = Field(None, ge=100, le=99_999_999)
    recipient_name: Annotated[str, StringConstraints(strip_whitespace=True, max_length=120)] = ""
    gift_expires_on: date | None = None

    @model_validator(mode="after")
    def target(self):
        if self.kind == "subscription":
            if self.subscription_id is None or self.quantity != 1:
                raise ValueError("Escolha a assinatura (uma mensalidade por item).")
            return self
        if self.kind == "gift_card":
            if self.gift_amount_cents is None or self.quantity != 1:
                raise ValueError("Informe o valor do vale-presente.")
            return self
        if (self.prepaid_sessions or self.session_package_id) and self.kind != "procedure":
            raise ValueError("Pré-venda e sessão já paga valem só para procedimentos.")
        if self.prepaid_sessions > self.quantity:
            raise ValueError("As sessões para depois não podem passar da quantidade.")
        if self.prepaid_sessions and self.session_package_id:
            raise ValueError("Escolha pré-venda ou sessão já paga, não as duas.")
        wanted = {"procedure": self.procedure_id, "product": self.product_id, "package": self.package_id}
        if wanted[self.kind] is None or sum(value is not None for value in wanted.values()) != 1:
            raise ValueError("Informe só o item do tipo escolhido.")
        if self.kind == "package" and self.quantity != 1:
            raise ValueError("Um pacote é cobrado uma vez.")
        return self


class PaymentInput(Strict):
    method: PaymentMethod
    amount_cents: int = Field(ge=1, le=999_999_999)
    installments: int = Field(1, ge=1, le=24)
    gift_card_code: Annotated[str, StringConstraints(strip_whitespace=True, max_length=20)] | None = None

    @model_validator(mode="after")
    def parcels(self):
        if self.method not in ("credito", "credito_parcelado") and self.installments != 1:
            raise ValueError("Parcelas só no cartão de crédito.")
        return self


class DiscountInput(Strict):
    discount_cents: int = Field(ge=0, le=999_999_999)
    notes: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] = ""


class ExpenseInput(Strict):
    category: ExpenseCategory
    description: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=160)]
    supplier: Annotated[str, StringConstraints(strip_whitespace=True, max_length=120)] = ""
    amount_cents: int = Field(ge=1, le=999_999_999)
    due_on: date
    paid_on: date | None = None
    cancelled: bool = False


def share(cents: int, bp: int) -> int:
    """Percentual em pontos-base, arredondado (metade para cima)."""
    return (cents * bp + 5000) // 10000


def proportional(totals: list[int], amount: int) -> list[int]:
    """Reparte `amount` entre os itens, proporcional a `totals`, sem perder centavos."""
    total = sum(totals)
    if not total or not amount:
        return [0] * len(totals)
    parts = [amount * value // total for value in totals]
    for index in sorted(range(len(totals)), key=lambda i: -totals[i])[: amount - sum(parts)]:
        parts[index] += 1
    return parts


def commissions(items: list[dict], discount: int, fees: int) -> list[dict]:
    """Base de comissão de cada item: valor menos a parte do desconto e das taxas de pagamento."""
    totals = [item["quantity"] * item["unit_price_cents"] for item in items]
    discounts = proportional(totals, discount)
    nets = [total - cut for total, cut in zip(totals, discounts, strict=True)]
    fee_parts = proportional(nets, fees)
    result = []
    for item, net, fee in zip(items, nets, fee_parts, strict=True):
        base = max(net - fee, 0)
        result.append({**item, "base_cents": base, "commission_cents": share(base, item["commission_bp"])})
    return result
