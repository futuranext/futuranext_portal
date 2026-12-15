"""Leitura dos arquivos exportados do Avec (relatórios em Excel ou CSV) para importar no Clinic Manager.

Só interpreta e valida: nada aqui acessa o banco. Cada arquivo é reconhecido pelas colunas, não pelo
nome. Formatos aceitos (relatórios do Avec, em Relatórios → Excel):

* clientes — 0004 "Lista de dados de todos os clientes";
* agendamentos — 0051 "Clientes com agendamentos";
* pacotes ativos — 0067 "Clientes que possuem pacotes ativos";
* créditos e dívidas — 0006 "Clientes com crédito e/ou débito";
* serviços — a lista de Configurações → Serviços (Serviço, Categoria, Descrição, Duração, Custo, Valor).
"""

from __future__ import annotations

import csv
import io
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from typing import Any

from openpyxl import load_workbook

from .models import cpf_number, email_address, phone_number

MAX_FILE_BYTES = 3 * 1024 * 1024
MAX_ROWS = 20000
KINDS = ("clients", "services", "appointments", "packages", "credits")
LABELS = {"clients": "Clientes", "services": "Serviços", "appointments": "Agendamentos",
          "packages": "Pacotes ativos", "credits": "Créditos e dívidas"}


class ImportFileError(ValueError):
    """Arquivo ilegível ou de formato desconhecido (mensagem para o usuário)."""


def key(text: Any) -> str:
    """Nome de coluna ou de cadastro sem acento, minúsculo e com espaços simples (para comparar)."""
    value = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", " ", value.lower()).strip()


def clean(value: Any, limit: int = 300) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return re.sub(r"\s+", " ", str(value)).strip()[:limit]


def parse_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = clean(value, 40)
    for pattern in ("%d/%m/%Y", "%Y-%m-%d", "%d/%m/%y", "%d-%m-%Y"):
        try:
            return datetime.strptime(text[:10], pattern).date()
        except ValueError:
            continue
    return None


def parse_time(value: Any) -> time | None:
    if isinstance(value, datetime):
        return value.time().replace(second=0, microsecond=0)
    if isinstance(value, time):
        return value.replace(second=0, microsecond=0)
    found = re.match(r"^\s*(\d{1,2})[:h](\d{2})", clean(value, 20))
    if not found or int(found.group(1)) > 23 or int(found.group(2)) > 59:
        return None
    return time(int(found.group(1)), int(found.group(2)))


def parse_cents(value: Any) -> int | None:
    """Valor em reais (número do Excel, "1.234,56", "1234.56", "R$ 90,00") para centavos."""
    if value is None or value == "":
        return None
    if isinstance(value, int | float | Decimal):
        number = Decimal(str(value))
    else:
        text = re.sub(r"[^0-9,.\-]", "", str(value))
        if not text or text in "-.,":
            return None
        if "," in text:
            text = text.replace(".", "").replace(",", ".")
        elif text.count(".") > 1:
            text = text.replace(".", "")
        try:
            number = Decimal(text)
        except InvalidOperation:
            return None
    return int((number * 100).quantize(Decimal(1)))


def parse_int(value: Any) -> int | None:
    cents = parse_cents(value)
    return None if cents is None else cents // 100


def digits(value: Any) -> str:
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return re.sub(r"\D", "", str(value or ""))


def safe_phone(value: Any) -> str | None:
    number = digits(value)
    if not number:
        return None
    try:
        return phone_number(number)
    except ValueError:
        return None


def safe_cpf(value: Any) -> str | None:
    number = digits(value)
    if len(number) in (9, 10):  # Excel perde os zeros à esquerda
        number = number.zfill(11)
    try:
        return cpf_number(number) if number else None
    except ValueError:
        return None


def safe_email(value: Any) -> str | None:
    try:
        return email_address(clean(value, 320)) if clean(value) else None
    except ValueError:
        return None


# --- Leitura do arquivo ------------------------------------------------------------------------

def _table(content: bytes, name: str) -> list[list[Any]]:
    if len(content) > MAX_FILE_BYTES:
        raise ImportFileError(f"{name}: o arquivo passa de 3 MB.")
    if content[:2] == b"PK":
        try:
            book = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        except Exception as error:
            raise ImportFileError(f"{name}: não foi possível abrir a planilha.") from error
        rows = [list(row) for row in book.worksheets[0].iter_rows(values_only=True)]
        book.close()
        return rows
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            text = content.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ImportFileError(f"{name}: arquivo de texto com codificação desconhecida.")
    sample = text[:4096]
    delimiter = ";" if sample.count(";") >= sample.count(",") else ","
    return [list(row) for row in csv.reader(io.StringIO(text), delimiter=delimiter)]


def _header(rows: list[list[Any]]) -> tuple[int, list[str]]:
    for index, row in enumerate(rows[:15]):
        names = [key(cell) for cell in row]
        if sum(1 for item in names if item) >= 3:
            return index, names
    raise ImportFileError("Não encontrei a linha de títulos das colunas.")


def detect(names: list[str]) -> str | None:
    found = set(names)
    if "data reserva" in found and "cliente" in found:
        return "appointments"
    if {"pacote", "total", "utilizados"} <= found:
        return "packages"
    if "credito ou divida r" in found or "credito ou divida" in found:
        return "credits"
    if "cliente" in found and ({"celular", "cpf"} & found) and ({"cadastrado", "aniversario", "sexo"} & found):
        return "clients"
    if ("servico" in found or "nome" in found) and ({"valor r", "valor"} & found) and ({"duracao min", "duracao"} & found):
        return "services"
    return None


@dataclass
class ParsedFile:
    kind: str
    name: str
    records: list[dict] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


def _pick(row: dict[str, Any], *names: str) -> Any:
    for name in names:
        if name in row and row[name] not in (None, ""):
            return row[name]
    return None


def read_file(content: bytes, name: str) -> ParsedFile:
    rows = _table(content, name)
    start, names = _header(rows)
    kind = detect(names)
    if kind is None:
        raise ImportFileError(
            f"{name}: formato não reconhecido. Use os relatórios do Avec 0004 (clientes), 0051 (agendamentos), "
            "0067 (pacotes ativos), 0006 (créditos e dívidas) ou a lista de serviços.")
    data = [dict(zip(names, row, strict=False)) for row in rows[start + 1:] if any(clean(cell) for cell in row)]
    if len(data) > MAX_ROWS:
        raise ImportFileError(f"{name}: mais de {MAX_ROWS} linhas.")
    parsed = ParsedFile(kind, name)
    reader = {"clients": _client, "services": _service, "appointments": _appointment,
              "packages": _package, "credits": _credit}[kind]
    for number, row in enumerate(data, start=start + 2):
        record = reader(row, parsed.problems, number)
        if record:
            record["line"] = number
            parsed.records.append(record)
    return parsed


# --- Cada tipo de registro ---------------------------------------------------------------------

GENDERS = {"f": "feminino", "feminino": "feminino", "m": "masculino", "masculino": "masculino",
           "p": "nao_informar", "prefiro nao dizer": "nao_informar", "o": "outro", "outro": "outro"}


def _client(row: dict, problems: list[str], line: int) -> dict | None:
    name = clean(_pick(row, "cliente", "nome"), 120)
    if len(name) < 2:
        problems.append(f"Linha {line}: cliente sem nome — ignorado.")
        return None
    raw_phone = _pick(row, "celular", "telefone")
    phone = safe_phone(raw_phone)
    if raw_phone and not phone:
        problems.append(f"Linha {line} ({name}): celular inválido — importado sem celular.")
    raw_cpf = _pick(row, "cpf")
    cpf = safe_cpf(raw_cpf)
    if raw_cpf and not cpf:
        problems.append(f"Linha {line} ({name}): CPF inválido — importado sem CPF.")
    raw_email = _pick(row, "e mail", "email")
    email = safe_email(raw_email)
    if raw_email and not email:
        problems.append(f"Linha {line} ({name}): e-mail inválido — importado sem e-mail.")
    birthday = _pick(row, "aniversario", "nascimento", "data de nascimento")
    birth = parse_date(birthday)
    notes = []
    if birth and not date(1900, 1, 2) <= birth <= date.today():
        birth = None
    if birthday and not birth:
        notes.append(f"Aniversário: {clean(birthday, 20)}")
    address = ", ".join(part for part in (
        clean(_pick(row, "endereco"), 120), clean(_pick(row, "numero"), 20), clean(_pick(row, "complemento"), 60),
        clean(_pick(row, "bairro"), 60), " - ".join(p for p in (clean(_pick(row, "cidade"), 60),
                                                               clean(_pick(row, "estado"), 30)) if p),
        f"CEP {clean(_pick(row, 'cep'), 12)}" if _pick(row, "cep") else "") if part and part != "0")
    for label, names in (("Telefone fixo", ("telefone",)), ("Profissão", ("profissao",)), ("RG", ("rg",)),
                         ("Observações do Avec", ("obs", "observacao"))):
        value = clean(_pick(row, *names), 500)
        if value and not (label == "Telefone fixo" and safe_phone(value) == phone):
            notes.append(f"{label}: {value}")
    since = parse_date(_pick(row, "cadastrado"))
    code = clean(_pick(row, "codigo"), 40)
    notes.append("Importado do Avec" + (f" (código {code})" if code else "")
                 + (f", cliente desde {since:%d/%m/%Y}" if since else "") + ".")
    return {
        "full_name": name, "phone": phone, "cpf": cpf, "email": email, "birth_date": birth,
        "gender": GENDERS.get(key(_pick(row, "sexo", "genero")), ""), "address": address[:300],
        "referral_source": clean(_pick(row, "como conheceu"), 80), "notes": "\n".join(notes)[:2000],
        "code": code, "since": since,
    }


def _service(row: dict, problems: list[str], line: int) -> dict | None:
    name = clean(_pick(row, "servico", "nome"), 120)
    if len(name) < 2:
        problems.append(f"Linha {line}: serviço sem nome — ignorado.")
        return None
    duration = parse_int(_pick(row, "duracao min", "duracao")) or 60
    if not 5 <= duration <= 480:
        problems.append(f"Linha {line} ({name}): duração {duration} min fora de 5 a 480 — usada 60 min.")
        duration = 60
    price_text = clean(_pick(row, "valor r", "valor"), 40)
    price = parse_cents(price_text)
    description = clean(_pick(row, "descricao"), 1000)
    if price is None or price < 0 or "partir" in price_text.lower():
        if price_text:
            description = (description + f" Preço no Avec: {price_text}.").strip()[:1000]
        price = max(price or 0, 0) if "partir" in price_text.lower() else 0
    return {"name": name, "category": clean(_pick(row, "categoria"), 60), "description": description,
            "duration_minutes": duration, "price_cents": min(price, 99_999_999),
            "external_id": clean(_pick(row, "avec id", "codigo", "id"), 40)}


APPOINTMENT_STATUS = {
    "agendado": "scheduled", "confirmado": "confirmed", "aguardando": "scheduled", "em espera": "scheduled",
    "em atendimento": "checked_in", "chegou": "checked_in", "finalizado": "completed", "atendido": "completed",
    "concluido": "completed", "pago": "completed", "fechado": "completed", "faltou": "no_show", "falta": "no_show",
    "nao compareceu": "no_show", "cancelado": "cancelled", "desmarcado": "cancelled",
}


def _appointment(row: dict, problems: list[str], line: int) -> dict | None:
    client = clean(_pick(row, "cliente"), 120)
    day, start = parse_date(_pick(row, "data reserva")), parse_time(_pick(row, "hora"))
    service = clean(_pick(row, "servico"), 120)
    if len(client) < 2 or not day or not start or len(service) < 2:
        problems.append(f"Linha {line}: agendamento sem cliente, data, hora ou serviço — ignorado.")
        return None
    status_text = clean(_pick(row, "status"), 40)
    status = APPOINTMENT_STATUS.get(key(status_text))
    if status is None:
        problems.append(f"Linha {line} ({client}, {day:%d/%m/%Y}): situação \"{status_text}\" desconhecida — ignorado.")
        return None
    return {"client": client, "phone": safe_phone(_pick(row, "celular")), "email": safe_email(_pick(row, "e mail")),
            "day": day, "start": start, "service": service, "professional": clean(_pick(row, "profissional"), 100),
            "status": status, "status_text": status_text, "notes": clean(_pick(row, "observacao"), 500)}


def _package(row: dict, problems: list[str], line: int) -> dict | None:
    client, service = clean(_pick(row, "cliente"), 120), clean(_pick(row, "servico"), 120)
    total, used = parse_int(_pick(row, "total")), parse_int(_pick(row, "utilizados")) or 0
    if len(client) < 2 or len(service) < 2 or not total:
        problems.append(f"Linha {line}: pacote sem cliente, serviço ou total de sessões — ignorado.")
        return None
    return {"client": client, "package": clean(_pick(row, "pacote"), 120), "service": service, "total": total,
            "used": used, "expires_on": parse_date(_pick(row, "validade")), "bought_on": parse_date(_pick(row, "compra")),
            "sale_cents": parse_cents(_pick(row, "valor de venda")), "pending_cents": parse_cents(_pick(row, "valor pendente"))}


def _credit(row: dict, problems: list[str], line: int) -> dict | None:
    client = clean(_pick(row, "cliente"), 120)
    amount = parse_cents(_pick(row, "credito ou divida r", "credito ou divida"))
    if len(client) < 2 or amount is None:
        problems.append(f"Linha {line}: saldo sem cliente ou valor — ignorado.")
        return None
    if amount == 0:
        return None
    return {"client": client, "phone": safe_phone(_pick(row, "celular")), "amount_cents": amount,
            "last_move": parse_date(_pick(row, "ultima movimentacao"))}
