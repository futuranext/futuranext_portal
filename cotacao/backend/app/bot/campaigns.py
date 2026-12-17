"""Campanhas de desconto da SwissRe, cadastradas no portal (swissre_rules.campanhas).

Dentro do período da campanha, uma cotação que atende produto, aptidão (código de utilização),
UF e LMI sai com o código de afinidade da campanha, e o desconto da campanha soma ao
Desconto/Agravo da aba Geral (contrato da corretora), limitado ao desconto máximo total.
O código de afinidade é obrigatório: a SwissRe limita o desconto pelo código, e o código padrão
recusou o desconto da campanha (HTTP 400 "Valor do Desconto ou Agravo informado fora do limite
permitido"). Campanha sem código fica de fora e a cotação sai sem ela.
Acima do LMI automático e até o LMI de subscrição, a cotação vai para um atendente, que envia
o caso à subscrição da SwissRe.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone

logger = logging.getLogger(__name__)

BRT = timezone(timedelta(hours=-3))


def hoje_brasilia() -> date:
    return datetime.now(BRT).date()


def _data(valor) -> date | None:
    if not valor:
        return None
    texto = str(valor).strip()[:10]
    for formato in ("%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(texto, formato).date()
        except ValueError:
            continue
    return None


def _numero(valor) -> float | None:
    if valor in (None, ""):
        return None
    try:
        return float(str(valor).replace(",", "."))
    except ValueError:
        return None


def _lista(valor) -> list[str]:
    if not valor:
        return []
    return [str(item).strip().upper() for item in valor if str(item).strip()]


def campanha_vigente(campanha: dict, hoje: date) -> bool:
    inicio, fim = _data(campanha.get("dataInicio")), _data(campanha.get("dataFim"))
    return bool(campanha.get("ativo", True) and inicio and fim and inicio <= hoje <= fim)


def avaliar_campanha(
    rules: dict,
    *,
    product_id,
    codigo_utilizacao,
    uf: str,
    valor_lmi: float,
    desconto_base: float = 0.0,
    hoje: date | None = None,
) -> dict | None:
    """Devolve a decisão da campanha para esta cotação, ou None se nenhuma se aplica.

    {"acao": "desconto", "campanha": {...}, "codAfinidade": "31", "desconto": 10.0}
    {"acao": "subscricao", "campanha": {...}, "mensagem": "..."}
    """
    hoje = hoje or hoje_brasilia()
    produto, utilizacao, estado = str(product_id), str(codigo_utilizacao).upper(), str(uf).strip().upper()
    for campanha in rules.get("campanhas") or []:
        if not isinstance(campanha, dict) or not campanha_vigente(campanha, hoje):
            continue
        produtos = _lista(campanha.get("produtos"))
        if produtos and produto not in produtos:
            continue
        if utilizacao not in _lista(campanha.get("utilizacoes")):
            continue
        if estado not in _lista(campanha.get("ufs")):
            continue
        limite = _numero(campanha.get("lmiMaximo"))
        subscricao = _numero(campanha.get("lmiSubscricao"))
        desconto = _numero(campanha.get("desconto"))
        afinidade = str(campanha.get("codAfinidade") or "").strip()
        if desconto is None:
            continue  # campanha incompleta: não arrisca mandar valores errados
        if not afinidade:
            logger.warning(
                "Campanha '%s' ignorada: sem código de afinidade da campanha (cadastre no portal).",
                campanha.get("nome") or campanha.get("id") or "sem nome",
            )
            continue
        if limite is None or valor_lmi <= limite:
            total = desconto_base + desconto
            teto = _numero(campanha.get("descontoMaximo"))
            if teto is not None and abs(total) > abs(teto):
                total = abs(teto) if total >= 0 else -abs(teto)
            return {"acao": "desconto", "campanha": campanha, "codAfinidade": afinidade, "desconto": round(total, 4)}
        if subscricao is not None and valor_lmi <= subscricao:
            nome = campanha.get("nome") or "campanha de desconto"
            return {
                "acao": "subscricao",
                "campanha": campanha,
                "mensagem": (
                    f"Cotação elegível à {nome}, mas o LMI de R$ {valor_lmi:,.2f} passa do limite automático "
                    f"de R$ {limite:,.2f}. Enviar para a subscrição da SwissRe."
                ).replace(",", "X").replace(".", ",").replace("X", "."),
            }
    return None
