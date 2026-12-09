"""Cotação no modelo da corretora: template Word (.docx) preenchido com os valores do PDF da SwissRe.

O template fica no banco (cotacao.quotation_template), editável no portal em "Envio da cotação". Ele
usa marcadores como {{NUMERO_COTACAO}}; o bot lê o PDF devolvido pela SwissRe, calcula as duas opções
e converte o documento preenchido em PDF com o Microsoft Word do computador onde o bot roda.

Regras da corretora (09/12/2026):
- Opção 1: prêmio da cobertura Básica (vida) + IOF (7,38%), dividido nas parcelas (6x).
- Opção 2: prêmio total da cotação SwissRe (todas as coberturas), dividido nas parcelas (6x).

Este arquivo é idêntico no bot local (RPA) e no serviço cotacao/: não importa nada do projeto.
"""
import contextlib
import io
import os
import re
import tempfile
import threading
import unicodedata
import zipfile
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

TAG = re.compile(r'\{\{\s*([A-Za-z0-9_]{1,60})\s*\}\}')
MAX_TEMPLATE_BYTES = 10 * 1024 * 1024
MAX_WHATSAPP_PDF_BYTES = 512 * 1024
DOCX_MIME = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
DEFAULT_DELIVERY = {'send_swissre_pdf': True, 'send_template': False, 'iof_percent': 7.38, 'installments': 6}

FIELDS = {
    'NUMERO_COTACAO': 'Número da cotação na SwissRe',
    'NOME_ANIMAL': 'Nome do animal, em maiúsculas',
    'DATA_COTACAO': 'Data da cotação',
    'VALIDADE_COTACAO': 'Data de validade informada pela SwissRe',
    'BASICA_LMI': 'Limite da cobertura Básica (vida e transporte)',
    'BASICA_FRANQUIA': 'Franquia (POS) da cobertura Básica',
    'BASICA_PREMIO': 'Prêmio da cobertura Básica, sem IOF',
    'VETERINARIA_LMI': 'Limite do reembolso de despesas veterinárias',
    'VETERINARIA_FRANQUIA': 'Franquia (POS) das despesas veterinárias',
    'VETERINARIA_PREMIO': 'Prêmio das despesas veterinárias, sem IOF',
    'NECROPSIA_LMI': 'Limite do reembolso de necropsia',
    'NECROPSIA_PREMIO': 'Prêmio do reembolso de necropsia, sem IOF',
    'SALVAMENTO_LMI': 'Limite das despesas de salvamento',
    'PREMIO_LIQUIDO': 'Prêmio líquido da cotação SwissRe',
    'IOF': 'IOF da cotação SwissRe',
    'PARCELAS': 'Número de parcelas (configurado no portal)',
    'OPCAO1_TOTAL': 'Opção 1: prêmio da Básica + IOF',
    'OPCAO1_PARCELA': 'Opção 1: valor de cada parcela',
    'OPCAO2_TOTAL': 'Opção 2: prêmio total da SwissRe',
    'OPCAO2_PARCELA': 'Opção 2: valor de cada parcela',
}

W = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
XML_SPACE = '{http://www.w3.org/XML/1998/namespace}space'
TEXT_PARTS = re.compile(r'^word/(document|header\d*|footer\d*|footnotes|endnotes)\.xml$')
MONEY = r'(\d{1,3}(?:\.\d{3})*,\d{2})'
CENTS = Decimal('0.01')


class TemplateError(Exception):
    """Template ou PDF da SwissRe fora do esperado; o bot envia só o PDF da SwissRe."""


# --- Configuração de envio --------------------------------------------------------------------------

def normalize_delivery(value: dict | None) -> dict:
    data = {**DEFAULT_DELIVERY, **{key: item for key, item in (value or {}).items() if key in DEFAULT_DELIVERY}}
    data['send_swissre_pdf'] = data['send_swissre_pdf'] is True
    data['send_template'] = data['send_template'] is True
    try:
        data['iof_percent'] = float(Decimal(str(data['iof_percent'])).quantize(CENTS))
        data['installments'] = int(data['installments'])
    except (InvalidOperation, TypeError, ValueError):
        raise TemplateError('IOF ou parcelas inválidos.') from None
    if not (0 <= data['iof_percent'] <= 100) or not (1 <= data['installments'] <= 24):
        raise TemplateError('Use IOF de 0% a 100% e de 1 a 24 parcelas.')
    if not (data['send_swissre_pdf'] or data['send_template']):
        raise TemplateError('Escolha ao menos um arquivo para enviar.')
    return data


# --- Leitura do template ------------------------------------------------------------------------------

def _paragraph_texts(xml: bytes) -> list[str]:
    """Texto de cada parágrafo: o Word costuma quebrar um marcador em vários trechos (runs)."""
    from lxml import etree
    root = etree.fromstring(xml)
    return [''.join(node.text or '' for node in _own_texts(paragraph)) for paragraph in root.iter(W + 'p')]


def _own_texts(paragraph) -> list:
    """Trechos w:t do parágrafo, sem os de caixas de texto aninhadas (que são outros parágrafos)."""
    found = []
    for node in paragraph.iter(W + 't'):
        parent = node.getparent()
        while parent is not None and parent.tag != W + 'p':
            parent = parent.getparent()
        if parent is paragraph:
            found.append(node)
    return found


def _open_docx(content: bytes) -> zipfile.ZipFile:
    if not content or len(content) > MAX_TEMPLATE_BYTES:
        raise TemplateError('Envie um arquivo Word (.docx) de até 10 MB.')
    try:
        archive = zipfile.ZipFile(io.BytesIO(content))
        names = set(archive.namelist())
    except zipfile.BadZipFile:
        raise TemplateError('O arquivo não é um documento Word (.docx).') from None
    if 'word/document.xml' not in names or '[Content_Types].xml' not in names:
        raise TemplateError('O arquivo não é um documento Word (.docx).')
    if sum(item.file_size for item in archive.infolist()) > 8 * MAX_TEMPLATE_BYTES:
        raise TemplateError('O documento Word é grande demais.')
    return archive


def template_tags(content: bytes) -> list[str]:
    """Marcadores {{...}} usados no template, na ordem em que aparecem."""
    archive = _open_docx(content)
    tags: list[str] = []
    try:
        for name in archive.namelist():
            if TEXT_PARTS.match(name):
                for text in _paragraph_texts(archive.read(name)):
                    tags += [match.group(1).upper() for match in TAG.finditer(text)]
    except Exception as error:  # XML corrompido
        raise TemplateError('Não foi possível ler o documento Word.') from error
    return list(dict.fromkeys(tags))


# --- Leitura do PDF da SwissRe ------------------------------------------------------------------------

def _plain(text: str) -> str:
    return ''.join(c for c in unicodedata.normalize('NFKD', text) if not unicodedata.combining(c)).lower()


def _decimal(value: str) -> Decimal:
    return Decimal(value.replace('.', '').replace(',', '.'))


def parse_swissre_pdf(content: bytes) -> dict:
    """Valores da cotação SwissRe (página "Coberturas" e "Total do prêmio")."""
    from pypdf import PdfReader
    try:
        text = '\n'.join(page.extract_text() or '' for page in PdfReader(io.BytesIO(content)).pages)
    except Exception as error:
        raise TemplateError('Não foi possível ler o PDF da SwissRe.') from error
    data: dict = {}
    header = re.search(r'(\d{8,20})\s+(\d{2}/\d{2}/\d{4})\s+\S+\s+(\d{2}/\d{2}/\d{4})', text)
    if header:
        data['numero'], data['data'], data['validade'] = header.groups()
    totals = re.search(r'\s+'.join([r'R\$\s*' + MONEY] * 5), text)
    if totals:
        data['liquido'], data['iof'], data['total'] = (_decimal(totals.group(index)) for index in (1, 4, 5))
    coverage = re.compile(r'^(.*?)\s+' + MONEY + r'\s+' + MONEY + r'(?:\s+(\d{1,3}(?:,\d+)?)\s*%)?\s*$')
    keys = (('basica', 'basica'), ('veterinaria', 'veterin'), ('necropsia', 'necropsia'), ('salvamento', 'salvamento'))
    for line in text.splitlines():
        found = coverage.match(line.strip())
        if not found:
            continue
        name = _plain(found.group(1))
        for key, word in keys:
            if word in name and key not in data:
                data[key] = {'lmi': _decimal(found.group(2)), 'premio': _decimal(found.group(3)),
                             'franquia': f'{found.group(4)}%' if found.group(4) else '-'}
    if 'basica' not in data or 'total' not in data:
        raise TemplateError('O PDF da SwissRe não trouxe a cobertura Básica e o prêmio total.')
    return data


# --- Valores do template ------------------------------------------------------------------------------

def money(value: Decimal | None) -> str:
    if value is None:
        return '-'
    text = f'{value.quantize(CENTS, ROUND_HALF_UP):,.2f}'
    return text.replace(',', '#').replace('.', ',').replace('#', '.')


def template_values(swissre: dict, animal_name: str, delivery: dict) -> dict[str, str]:
    delivery = normalize_delivery(delivery)
    installments = delivery['installments']
    iof = Decimal(str(delivery['iof_percent']))
    option1 = (swissre['basica']['premio'] * (1 + iof / 100)).quantize(CENTS, ROUND_HALF_UP)
    option2 = swissre['total'].quantize(CENTS, ROUND_HALF_UP)

    def part(key: str, field: str):
        item = swissre.get(key) or {}
        value = item.get(field)
        return value if isinstance(value, str) else money(value)

    return {
        'NUMERO_COTACAO': str(swissre.get('numero') or ''),
        'NOME_ANIMAL': ' '.join(str(animal_name or '').split()).upper(),
        'DATA_COTACAO': swissre.get('data') or '',
        'VALIDADE_COTACAO': swissre.get('validade') or '',
        'BASICA_LMI': part('basica', 'lmi'), 'BASICA_FRANQUIA': part('basica', 'franquia'),
        'BASICA_PREMIO': part('basica', 'premio'),
        'VETERINARIA_LMI': part('veterinaria', 'lmi'), 'VETERINARIA_FRANQUIA': part('veterinaria', 'franquia'),
        'VETERINARIA_PREMIO': part('veterinaria', 'premio'),
        'NECROPSIA_LMI': part('necropsia', 'lmi'), 'NECROPSIA_PREMIO': part('necropsia', 'premio'),
        'SALVAMENTO_LMI': part('salvamento', 'lmi'),
        'PREMIO_LIQUIDO': money(swissre.get('liquido')), 'IOF': money(swissre.get('iof')),
        'PARCELAS': str(installments),
        'OPCAO1_TOTAL': money(option1),
        'OPCAO1_PARCELA': money((option1 / installments).quantize(CENTS, ROUND_HALF_UP)),
        'OPCAO2_TOTAL': money(option2),
        'OPCAO2_PARCELA': money((option2 / installments).quantize(CENTS, ROUND_HALF_UP)),
    }


# --- Preenchimento ------------------------------------------------------------------------------------

def _replace_in_paragraph(paragraph, values: dict[str, str]) -> None:
    nodes = _own_texts(paragraph)
    position = 0
    while True:
        texts = [node.text or '' for node in nodes]
        match = TAG.search(''.join(texts), position)
        if not match:
            return
        start, end = match.span()
        replacement = values.get(match.group(1).upper(), '')
        position = start + len(replacement)
        offset = 0
        first = True
        for node, text in zip(nodes, texts):
            low, high = offset, offset + len(text)
            offset = high
            if high <= start or low >= end:
                continue
            before = text[:max(start - low, 0)]
            after = text[min(end - low, len(text)):] if end <= high else ''
            node.text = before + (replacement if first else '') + after
            node.set(XML_SPACE, 'preserve')
            first = False


def fill_template(content: bytes, values: dict[str, str]) -> bytes:
    from lxml import etree
    archive = _open_docx(content)
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as target:
        for item in archive.infolist():
            data = archive.read(item.filename)
            if TEXT_PARTS.match(item.filename):
                root = etree.fromstring(data)
                for paragraph in root.iter(W + 'p'):
                    _replace_in_paragraph(paragraph, values)
                data = etree.tostring(root, xml_declaration=True, encoding='UTF-8', standalone=True)
            target.writestr(item, data)
    return output.getvalue()


# --- Conversão para PDF com o Word ---------------------------------------------------------------------

_word_lock = threading.Lock()


def docx_to_pdf(content: bytes) -> bytes:
    """Converte com o Microsoft Word (Windows). Um documento por vez: o Word não é seguro em paralelo."""
    try:
        import pythoncom
        import win32com.client
    except ImportError:
        raise TemplateError('Microsoft Word indisponível neste computador.') from None
    with _word_lock, tempfile.TemporaryDirectory(prefix='cotacao-modelo-') as folder:
        source, target = os.path.join(folder, 'modelo.docx'), os.path.join(folder, 'modelo.pdf')
        with open(source, 'wb') as handle:
            handle.write(content)
        pythoncom.CoInitialize()
        word = None
        try:
            word = win32com.client.DispatchEx('Word.Application')
            word.Visible = False
            word.DisplayAlerts = 0
            document = word.Documents.Open(source, False, True, False)
            try:
                document.ExportAsFixedFormat(target, 17, False, 1)  # PDF, otimizado para tela
            finally:
                document.Close(0)
            with open(target, 'rb') as handle:
                return handle.read()
        except Exception as error:
            raise TemplateError(f'O Word não converteu o modelo: {error}') from error
        finally:
            if word is not None:
                with contextlib.suppress(Exception):  # o Word já pode ter fechado
                    word.Quit()
            pythoncom.CoUninitialize()


def output_filename(values: dict[str, str]) -> str:
    name = f"COTAÇÃO SWISS RE {values.get('NUMERO_COTACAO', '')} - ANIMAL {values.get('NOME_ANIMAL', '')}"
    name = re.sub(r'[^\w\- ().,]', ' ', name)
    return ' '.join(name.split())[:110].strip() + '.pdf'


def render_quotation(swissre_pdf: bytes, template: bytes, animal_name: str, delivery: dict,
                     convert=None) -> tuple[str, bytes]:
    """PDF do modelo da corretora pronto para o WhatsApp: (nome do arquivo, conteúdo)."""
    values = template_values(parse_swissre_pdf(swissre_pdf), animal_name, delivery)
    pdf = (convert or docx_to_pdf)(fill_template(template, values))
    if not pdf.startswith(b'%PDF-'):
        raise TemplateError('A conversão não gerou um PDF.')
    if len(pdf) > MAX_WHATSAPP_PDF_BYTES:
        raise TemplateError(f'O PDF do modelo tem {len(pdf) // 1024} KB; o WhatsApp aceita até 512 KB. '
                            'Reduza as imagens do template.')
    return output_filename(values), pdf
