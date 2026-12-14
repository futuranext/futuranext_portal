"""Leitura da planilha enviada no portal e montagem da planilha de retorno com o resultado da emissão.

Dois formatos são aceitos, reconhecidos pelos cabeçalhos da primeira linha:
  - ccp: aba "Base" do robô CCP (Aluno, CPF Responsável, Vlr Recebido, NF, Status...). Como no robô,
    só entram as linhas com Status em branco;
  - generico: aba "Emissão" do modelo genérico (referencia, tomador_documento, valor_servico...).
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from io import BytesIO
from zipfile import BadZipFile

from openpyxl import load_workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils.exceptions import InvalidFileException

from ..fiscal_schema import normalize_cnpj
from .dps import BRT, ServiceLine

MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_ROWS = 2000

CCP = {
    "reference": "aluno",
    "student_name": "nome aluno",
    "taker_name": "nome responsavel",
    "due_date": "data vencimento",
    "taker_document": "cpf responsavel",
    "address_number": "numero endereco",
    "cep": "cep",
    "amount": "vlr recebido",
    "nf": "nf",
    "status": "status",
    "nbs": "nbs",
}
CCP_REQUIRED = ("reference", "taker_name", "taker_document", "amount", "status")
GENERIC = {
    "reference": "referencia",
    "taker_document": "tomador_documento",
    "taker_name": "tomador_nome",
    "competence": "competencia",
    "cep": "cep",
    "address_number": "numero_endereco",
    "amount": "valor_servico",
    "description": "descricao_servico",
    "nbs": "codigo_nbs",
}
GENERIC_REQUIRED = ("taker_document", "taker_name", "amount")


class SpreadsheetError(ValueError):
    pass


@dataclass
class ParsedRow:
    row_number: int
    line: ServiceLine | None
    raw: dict
    problem: str = ""


@dataclass
class ParsedSheet:
    layout: str
    sheet_name: str
    rows: list[ParsedRow] = field(default_factory=list)
    skipped_rows: int = 0


def _key(value) -> str:
    text = unicodedata.normalize("NFKD", str(value or "")).encode("ascii", "ignore").decode()
    return re.sub(r"\s+", " ", text).strip().lower()


def _text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return re.sub(r"\s+", " ", str(value)).strip()


def _digits(value) -> str:
    return re.sub(r"\D", "", _text(value))


def _date(value) -> date | None:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = _text(value)
    for pattern in ("%d/%m/%Y", "%Y-%m-%d", "%d/%m/%y"):
        try:
            return datetime.strptime(text, pattern).date()
        except ValueError:
            continue
    raise ValueError("data inválida (use dd/mm/aaaa)")


def _amount(value) -> Decimal:
    if isinstance(value, bool):
        raise TypeError
    if isinstance(value, (int, float, Decimal)):
        number = Decimal(str(value))
    else:
        text = _text(value).replace("R$", "").replace(" ", "")
        if "," in text:
            text = text.replace(".", "").replace(",", ".")
        number = Decimal(text)
    if not number.is_finite():
        raise ValueError
    return number.quantize(Decimal("0.01"))


def valid_cpf(cpf: str) -> bool:
    if len(cpf) != 11 or len(set(cpf)) == 1:
        return False
    for size in (9, 10):
        total = sum(int(cpf[i]) * (size + 1 - i) for i in range(size))
        digit = (total * 10) % 11 % 10
        if digit != int(cpf[size]):
            return False
    return True


def _document(value) -> str:
    raw = _text(value).upper()
    digits = _digits(raw)
    if len(digits) == 11 and not re.search(r"[A-Z]", raw):
        if not valid_cpf(digits):
            raise ValueError("CPF do tomador inválido")
        return digits
    if len(digits) <= 10 and len(digits) >= 9 and not re.search(r"[A-Z]", raw):
        # CPF digitado como número no Excel perde os zeros à esquerda.
        padded = digits.zfill(11)
        if valid_cpf(padded):
            return padded
    try:
        return normalize_cnpj(raw)
    except ValueError:
        raise ValueError("CPF ou CNPJ do tomador inválido") from None


def _locate(workbook) -> tuple[str, object, dict[str, int]]:
    for sheet in workbook.worksheets:
        try:
            header = next(sheet.iter_rows(min_row=1, max_row=1, values_only=True))
        except StopIteration:
            continue
        columns = {_key(value): index for index, value in enumerate(header) if _key(value)}
        for layout, names, required in (("ccp", CCP, CCP_REQUIRED), ("generico", GENERIC, GENERIC_REQUIRED)):
            if all(names[item] in columns for item in required):
                return layout, sheet, {item: columns[name] for item, name in names.items() if name in columns}
    raise SpreadsheetError(
        "Não encontrei os cabeçalhos do modelo de emissão. Baixe um dos modelos nesta tela e mantenha "
        "a primeira linha como está."
    )


def fingerprint(layout: str, line: ServiceLine) -> str:
    """Identifica a mesma cobrança em planilhas diferentes, para evitar nota em duplicidade."""
    when = line.due_date if layout == "ccp" else line.competence
    parts = (layout, line.reference.lower(), line.taker_document, str(line.amount),
             when.isoformat() if when else "")
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:40]


def parse(content: bytes) -> ParsedSheet:
    if len(content) > MAX_FILE_BYTES:
        raise SpreadsheetError("A planilha passa de 5 MB. Divida as linhas em mais de um arquivo.")
    try:
        workbook = load_workbook(BytesIO(content), data_only=True, read_only=True)
    except (InvalidFileException, BadZipFile, KeyError, OSError, ValueError) as exc:
        raise SpreadsheetError("Envie a planilha no formato .xlsx (Excel).") from exc
    try:
        layout, sheet, columns = _locate(workbook)
        result = ParsedSheet(layout, sheet.title)

        def cell(values, item):
            index = columns.get(item)
            return values[index] if index is not None and index < len(values) else None

        for number, values in enumerate(sheet.iter_rows(min_row=2, values_only=True), start=2):
            if not any(_text(value) for value in values):
                continue
            if layout == "ccp":
                if _text(cell(values, "status")):
                    result.skipped_rows += 1
                    continue
                if not _text(cell(values, "reference")) and not _text(cell(values, "taker_document")):
                    continue
            if len(result.rows) >= MAX_ROWS:
                raise SpreadsheetError(f"A planilha passa de {MAX_ROWS} notas. Divida em mais de um arquivo.")
            raw = {
                "reference": _text(cell(values, "reference"))[:100],
                "taker_document": _digits(cell(values, "taker_document"))[:14],
                "taker_name": _text(cell(values, "taker_name"))[:300],
                "student_name": _text(cell(values, "student_name"))[:300],
            }
            try:
                line = _line(layout, values, cell)
                result.rows.append(ParsedRow(number, line, raw))
            except ValueError as exc:
                result.rows.append(ParsedRow(number, None, raw, str(exc) or "dados inválidos"))
        if not result.rows:
            raise SpreadsheetError(
                "A planilha não tem linhas para emitir"
                + (" (todas já têm Status preenchido)." if result.skipped_rows else ".")
            )
        return result
    finally:
        workbook.close()


def _line(layout: str, values, cell) -> ServiceLine:
    document = _document(cell(values, "taker_document"))
    name = _text(cell(values, "taker_name"))
    if not name:
        raise ValueError("nome do tomador em branco")
    try:
        amount = _amount(cell(values, "amount"))
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError("valor inválido") from None
    if amount <= 0:
        raise ValueError("valor precisa ser maior que zero")
    cep = _digits(cell(values, "cep"))
    if cep:
        cep = cep.zfill(8)
        if len(cep) != 8:
            raise ValueError("CEP inválido")
    nbs = _digits(cell(values, "nbs"))
    if nbs and len(nbs) != 9:
        raise ValueError("código NBS precisa ter 9 dígitos")
    due = competence = None
    if layout == "ccp":
        try:
            due = _date(cell(values, "due_date"))
        except ValueError:
            due = None  # só é exigida quando a competência segue o vencimento
    else:
        competence = _date(cell(values, "competence"))
    return ServiceLine(
        reference=_text(cell(values, "reference"))[:100],
        taker_document=document,
        taker_name=name[:300],
        amount=amount,
        due_date=due,
        competence=competence,
        description=_text(cell(values, "description"))[:2000],
        nbs=nbs,
        cep=cep,
        address_number=_text(cell(values, "address_number"))[:60],
        student_name=_text(cell(values, "student_name"))[:300],
    )


STATUS_TEXT = {
    "emitida": "NFSE Emitida com sucesso: Número: {nfse_number} | Chave de Acesso: {access_key}",
    "rejeitada": "NF nao emitida devido o erro: {message}",
    "invalida": "NF nao emitida: {message}",
    "duplicada": "NF nao emitida: {message}",
    "verificar": "VERIFICAR: sem resposta do servidor. Confira no portal a {dps_id} antes de reenviar.",
}
EXTRA_HEADERS = ("Chave de Acesso", "Data Emissão", "Número DPS", "Situação no portal")
STATUS_LABEL = {
    "pendente": "Pendente", "invalida": "Dados inválidos", "duplicada": "Já emitida antes",
    "enviando": "Em envio", "emitida": "Emitida", "rejeitada": "Rejeitada",
    "verificar": "Verificar", "pulada": "Competência futura",
}


def result_workbook(content: bytes, layout: str, rows: list[dict]) -> bytes:
    """Planilha original com NF e Status preenchidos, mais colunas com os dados da emissão."""
    workbook = load_workbook(BytesIO(content))
    _, sheet_ro, columns = _locate(workbook)
    sheet = workbook[sheet_ro.title]
    header = [cell.value for cell in sheet[1]]
    keys = [_key(value) for value in header]

    def column(name: str) -> int:
        if _key(name) in keys:
            return keys.index(_key(name)) + 1
        keys.append(_key(name))
        index = len(keys)
        cell = sheet.cell(1, index, name)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="164E63")
        sheet.column_dimensions[cell.column_letter].width = 24 if name != "Status" else 60
        return index

    nf_column = columns["nf"] + 1 if layout == "ccp" and "nf" in columns else column("NF")
    status_column = columns["status"] + 1 if layout == "ccp" else column("Status")
    key_column, date_column, dps_column, label_column = (column(name) for name in EXTRA_HEADERS)
    for row in rows:
        number = row["row_number"]
        template = STATUS_TEXT.get(row["status"])
        if template:
            sheet.cell(number, status_column).value = template.format(**{k: row.get(k) or "" for k in (
                "nfse_number", "access_key", "message", "dps_id")})[:2000]
        if row["status"] == "emitida":
            sheet.cell(number, nf_column).value = row.get("nfse_number") or ""
            sheet.cell(number, key_column).value = row.get("access_key") or ""
            issued = row.get("issued_at")
            if issued:
                cell = sheet.cell(number, date_column)
                cell.value = issued.astimezone(BRT).replace(tzinfo=None) if issued.tzinfo else issued
                cell.number_format = "dd/mm/yyyy hh:mm"
        if row.get("dps_number"):
            sheet.cell(number, dps_column).value = f"{row.get('dps_series') or ''}/{row['dps_number']}"
        sheet.cell(number, label_column).value = STATUS_LABEL.get(row["status"], row["status"])
    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()
