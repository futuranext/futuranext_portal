"""Montagem e validação da DPS (Declaração de Prestação de Serviço), leiaute 1.01.

Dois pacotes de esquemas estão em vigor, escolhidos pelo ambiente:
  20260209 (Produção) e 20261020 / NT 009 (Produção Restrita).
Diferenças tratadas aqui:
  - finNFSe: dentro de IBSCBS (20260209) | em infDPS, após tpEmit (NT 009)
  - cNBS:    depois de xDescServ (20260209) | antes de xDescServ (NT 009)
  - IBSCBS/valores/trib: gIBSCBS/CST+cClassTrib (20260209) | CST+cClassTrib direto (NT 009)
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from functools import lru_cache
from pathlib import Path

from lxml import etree

from ..fiscal_schema import EmissionSettings

NS = "http://www.sped.fazenda.gov.br/nfse"
BRT = timezone(timedelta(hours=-3))
XSD_DIR = Path(__file__).with_name("xsd")
LAYOUT_VERSION = "1.01"
APP_VERSION = "FuturaNext_NFSe_1.0"
# Quando a NT 009 entrar em produção, troque o pacote de "producao" (e traga a pasta do XSD).
LAYOUT_BY_ENVIRONMENT = {"producao": "20260209", "restrita": "20261020"}
TP_AMB = {"producao": 1, "restrita": 2}
MONTHS = ["janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho",
          "agosto", "setembro", "outubro", "novembro", "dezembro"]
CENT = Decimal("0.01")


class FutureCompetence(ValueError):
    """A competência ainda não chegou: a linha fica para outra execução."""


@dataclass(frozen=True)
class ServiceLine:
    """Uma linha da planilha, já validada."""

    reference: str
    taker_document: str  # CPF (11) ou CNPJ (14)
    taker_name: str
    amount: Decimal
    due_date: date | None = None
    competence: date | None = None  # informada na planilha (modelo genérico)
    description: str = ""  # informada na planilha (modelo genérico)
    nbs: str = ""
    cep: str = ""
    address_number: str = ""
    student_name: str = ""


@dataclass(frozen=True)
class Address:
    ibge: str
    street: str
    district: str


def dps_id(settings: EmissionSettings, series: str, number: int) -> str:
    """Id da DPS: 'DPS' + município (7) + tipo de inscrição (2 = CNPJ) + CNPJ (14) + série (5) + número (15)."""
    return ("DPS" + settings.municipality_ibge.zfill(7) + "2" + settings.issuer_cnpj.zfill(14)
            + series.zfill(5) + str(number).zfill(15))


def competence_for(settings: EmissionSettings, line: ServiceLine, today: date) -> date:
    if line.competence is not None:
        chosen = line.competence
    elif settings.competence_rule == "vencimento":
        if line.due_date is None:
            raise ValueError("data de vencimento ausente ou inválida")
        chosen = line.due_date
    else:
        return today  # mês do recebimento = data da emissão
    if chosen > today:
        raise FutureCompetence(chosen.strftime("%d/%m/%Y"))
    return chosen


class _Defaults(dict):
    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def description_for(settings: EmissionSettings, line: ServiceLine, today: date) -> str:
    if line.description:
        return line.description[:2000]
    template = settings.service_description.strip()
    if not template:
        raise ValueError("cadastre a descrição padrão do serviço nos parâmetros de emissão")
    values = _Defaults(
        mes_extenso=MONTHS[today.month - 1],
        mes=f"{today.month:02d}",
        ano=str(today.year),
        nome_aluno=line.student_name,
        aluno=line.reference,
        referencia=line.reference,
        tomador=line.taker_name,
        vencimento=line.due_date.strftime("%d/%m/%Y") if line.due_date else "",
        valor=f"{line.amount:.2f}".replace(".", ","),
    )
    return template.format_map(values)[:2000]


def _sub(parent, tag: str, value=None):
    child = etree.SubElement(parent, f"{{{NS}}}{tag}")
    if value is not None:
        child.text = str(value)
    return child


def _money(value: Decimal) -> str:
    return str(value.quantize(CENT, ROUND_HALF_UP))


def build_dps(
    settings: EmissionSettings,
    line: ServiceLine,
    series: str,
    number: int,
    *,
    now: datetime | None = None,
    address: Address | None = None,
) -> tuple[etree._Element, str, date, str]:
    """Devolve (DPS sem assinatura, Id, competência, descrição)."""
    moment = (now or datetime.now(BRT)).astimezone(BRT) - timedelta(minutes=1)  # folga de relógio
    today = moment.date()
    competence = competence_for(settings, line, today)
    description = description_for(settings, line, today)
    layout = LAYOUT_BY_ENVIRONMENT[settings.environment]
    nt009 = layout >= "20261020"
    ident = dps_id(settings, series, number)

    dps = etree.Element(f"{{{NS}}}DPS", nsmap={None: NS}, versao=LAYOUT_VERSION)
    inf = _sub(dps, "infDPS")
    inf.set("Id", ident)
    _sub(inf, "tpAmb", TP_AMB[settings.environment])
    _sub(inf, "dhEmi", moment.strftime("%Y-%m-%dT%H:%M:%S-03:00"))
    _sub(inf, "verAplic", APP_VERSION)
    _sub(inf, "serie", series)
    _sub(inf, "nDPS", number)
    _sub(inf, "dCompet", competence.isoformat())
    _sub(inf, "tpEmit", 1)
    if nt009:
        _sub(inf, "finNFSe", 0)
    _sub(inf, "cLocEmi", settings.municipality_ibge)

    prest = _sub(inf, "prest")
    _sub(prest, "CNPJ", settings.issuer_cnpj)
    if settings.municipal_registration:
        _sub(prest, "IM", settings.municipal_registration)
    regime = _sub(prest, "regTrib")
    _sub(regime, "opSimpNac", settings.simples_option)
    if settings.simples_option == 3:
        _sub(regime, "regApTribSN", settings.simples_regime)
    _sub(regime, "regEspTrib", settings.special_regime)

    toma = _sub(inf, "toma")
    _sub(toma, "CPF" if len(line.taker_document) == 11 else "CNPJ", line.taker_document)
    _sub(toma, "xNome", line.taker_name[:300])
    if address and line.cep:
        end = _sub(toma, "end")
        national = _sub(end, "endNac")
        _sub(national, "cMun", address.ibge)
        _sub(national, "CEP", line.cep)
        _sub(end, "xLgr", address.street[:255])
        _sub(end, "nro", (line.address_number or "S/N")[:60])
        _sub(end, "xBairro", (address.district or "NAO INFORMADO")[:60])

    serv = _sub(inf, "serv")
    _sub(_sub(serv, "locPrest"), "cLocPrestacao", settings.municipality_ibge)
    code = _sub(serv, "cServ")
    _sub(code, "cTribNac", settings.national_tax_code)
    if settings.municipal_tax_code:
        _sub(code, "cTribMun", settings.municipal_tax_code)
    nbs = line.nbs or settings.nbs_code
    if nt009 and nbs:
        _sub(code, "cNBS", nbs)
    _sub(code, "xDescServ", description)
    if not nt009 and nbs:
        _sub(code, "cNBS", nbs)

    values = _sub(inf, "valores")
    _sub(_sub(values, "vServPrest"), "vServ", _money(line.amount))
    trib = _sub(values, "trib")
    municipal = _sub(trib, "tribMun")
    _sub(municipal, "tribISSQN", settings.iss_taxation)
    _sub(municipal, "tpRetISSQN", settings.iss_retention)
    if settings.iss_rate is not None:
        _sub(municipal, "pAliq", _money(settings.iss_rate))
    if settings.piscofins_cst:
        piscofins = _sub(_sub(trib, "tribFed"), "piscofins")
        _sub(piscofins, "CST", settings.piscofins_cst)
        _sub(piscofins, "tpRetPisCofins", 0)
    total = _sub(trib, "totTrib")
    if settings.approx_tax_mode == "simples":
        _sub(total, "pTotTribSN", _money(settings.approx_tax_percent))
    else:
        _sub(total, "indTotTrib", 0)

    if settings.ibscbs_enabled:
        group = _sub(inf, "IBSCBS")
        if not nt009:
            _sub(group, "finNFSe", 0)
        _sub(group, "indFinal", settings.ibscbs_final_consumer)
        _sub(group, "cIndOp", settings.ibscbs_operation)
        _sub(group, "indDest", settings.ibscbs_destination)
        target = _sub(_sub(group, "valores"), "trib")
        if not nt009:
            target = _sub(target, "gIBSCBS")
        _sub(target, "CST", settings.ibscbs_cst)
        _sub(target, "cClassTrib", settings.ibscbs_class)

    return dps, ident, competence, description


@lru_cache(maxsize=4)
def _schema(layout: str) -> etree.XMLSchema:
    folder = XSD_DIR / layout
    candidates = sorted(folder.glob("DPS*.xsd"))
    if not candidates:
        raise FileNotFoundError(f"Esquema da DPS ausente para o leiaute {layout}")
    return etree.XMLSchema(etree.parse(str(candidates[-1])))


def validate_dps(xml: bytes, environment: str) -> None:
    schema = _schema(LAYOUT_BY_ENVIRONMENT[environment])
    if not schema.validate(etree.fromstring(xml)):
        errors = "; ".join(error.message for error in schema.error_log)
        raise ValueError(f"XML fora do leiaute oficial: {errors}"[:1500])
