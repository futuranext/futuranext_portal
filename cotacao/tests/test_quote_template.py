"""Cotação no modelo da corretora: leitura do PDF da SwissRe, preenchimento do template e envio do bot."""
import io
import zipfile

import pytest
from app.bot import quote_template as qt

W_NS = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
SWISSRE_LINES = [
    'COTACAO DE SEGURO',
    '026401135081 04/12/2026 2026_03_01 19/12/2026 1 Anual',
    'Pr. Liquido(R$) Adic. Frac. (R$) Custo de Apolice (R$) IOF Premio Total (R$)',
    'R$ 2.974,40 R$ 0,00 R$ 0,00 R$ 219,51 R$ 3.193,91',
    'Avista - Boleto 3.193,91 0,00 3.193,91 0.00',
    '1 + 5 (1a a vista) - Boleto 532,32 532,32 3.193,91 0.00',
    'Cobertura: LMI: Prêmio: P.O.S.:',
    'Básica - Vida * 50.000,00 2.303,00 10%',
    'Reembolso de Necropsia 2.000,00 98,00',
    'Reembolso de Despesas Veterinárias 10.000,00 573,40 10%',
    'Despesas de Salvamento 3.000,00 0,00',
]


def swissre_pdf(lines=SWISSRE_LINES) -> bytes:
    """PDF mínimo com uma linha de texto por item, como o da SwissRe depois de extraído."""
    def literal(text: str) -> str:
        out = ''
        for byte in text.encode('cp1252'):
            char = chr(byte)
            out += f'\\{byte:03o}' if byte > 126 else ('\\' + char if char in '()\\' else char)
        return f'({out})'

    stream = 'BT /F1 9 Tf 40 800 Td 12 TL ' + ' '.join(f'{literal(line)} Tj T*' for line in lines) + ' ET'
    objects = [
        '<< /Type /Catalog /Pages 2 0 R >>',
        '<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
        ('<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 5 0 R >> >> '
         '/Contents 4 0 R >>'),
        f'<< /Length {len(stream)} >>\nstream\n{stream}\nendstream',
        '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>',
    ]
    body, offsets = b'%PDF-1.4\n', []
    for number, item in enumerate(objects, 1):
        offsets.append(len(body))
        body += f'{number} 0 obj\n{item}\nendobj\n'.encode('latin-1')
    xref = len(body)
    body += f'xref\n0 {len(objects) + 1}\n0000000000 65535 f \n'.encode()
    body += ''.join(f'{offset:010d} 00000 n \n' for offset in offsets).encode()
    body += f'trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n'.encode()
    return body


def docx(*paragraphs: list[str], textbox: list[str] | None = None) -> bytes:
    """Documento Word mínimo; cada parágrafo é uma lista de trechos (runs), como o Word grava."""
    def paragraph(runs, inner=''):
        return '<w:p>' + ''.join(f'<w:r><w:t xml:space="preserve">{run}</w:t></w:r>' for run in runs) + inner + '</w:p>'

    box = ''
    if textbox:
        box = ('<w:r><w:pict><v:shape xmlns:v="urn:schemas-microsoft-com:vml"><v:textbox><w:txbxContent>'
               + paragraph(textbox) + '</w:txbxContent></v:textbox></v:shape></w:pict></w:r>')
    xml = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document xmlns:w="{W_NS}"><w:body>'
           + ''.join(paragraph(runs) for runs in paragraphs[:-1]) + paragraph(paragraphs[-1], box)
           + '</w:body></w:document>')
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w') as archive:
        archive.writestr('[Content_Types].xml', '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>')
        archive.writestr('word/document.xml', xml)
        archive.writestr('word/media/image1.png', b'\x89PNG fake')
    return output.getvalue()


def document_text(content: bytes) -> list[str]:
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        return qt._paragraph_texts(archive.read('word/document.xml'))


def test_reads_swissre_pdf_and_applies_broker_rules():
    data = qt.parse_swissre_pdf(swissre_pdf())
    values = qt.template_values(data, '  Alaia   sky dencer ', qt.DEFAULT_DELIVERY)
    assert values['NUMERO_COTACAO'] == '026401135081' and values['NOME_ANIMAL'] == 'ALAIA SKY DENCER'
    assert (values['DATA_COTACAO'], values['VALIDADE_COTACAO']) == ('04/12/2026', '19/12/2026')
    assert (values['BASICA_LMI'], values['BASICA_PREMIO'], values['BASICA_FRANQUIA']) == ('50.000,00', '2.303,00', '10%')
    assert (values['VETERINARIA_LMI'], values['VETERINARIA_FRANQUIA']) == ('10.000,00', '10%')
    assert (values['NECROPSIA_LMI'], values['NECROPSIA_PREMIO'], values['SALVAMENTO_LMI']) == ('2.000,00', '98,00', '3.000,00')
    assert (values['PREMIO_LIQUIDO'], values['IOF']) == ('2.974,40', '219,51')
    # Exemplo enviado pela corretora (cotação 026401135081): básica + 7,38% de IOF e total, em 6x.
    assert (values['OPCAO1_TOTAL'], values['OPCAO1_PARCELA']) == ('2.472,96', '412,16')
    assert (values['OPCAO2_TOTAL'], values['OPCAO2_PARCELA']) == ('3.193,91', '532,32')
    other = qt.template_values(data, 'x', {'iof_percent': 0, 'installments': 10})
    assert (other['OPCAO1_TOTAL'], other['OPCAO1_PARCELA'], other['PARCELAS']) == ('2.303,00', '230,30', '10')


def test_pdf_without_basic_coverage_or_total_is_rejected():
    with pytest.raises(qt.TemplateError):
        qt.parse_swissre_pdf(swissre_pdf(SWISSRE_LINES[:3]))
    with pytest.raises(qt.TemplateError):
        qt.parse_swissre_pdf(b'%PDF-1.4 quebrado')


def test_fills_tags_split_across_runs_and_text_boxes():
    template = docx(['Nº COTAÇÃO: {{NUMERO_', 'COTACAO}} - ', '{{ nome_animal }}'],
                    ['{{PARCELAS}}x {{OPCAO2', '_PARCELA}}', ' {{DESCONHECIDO}} fim'],
                    textbox=['Total: {{OPCAO2_TOTAL}}'])
    assert qt.template_tags(template) == ['NUMERO_COTACAO', 'NOME_ANIMAL', 'PARCELAS', 'OPCAO2_PARCELA',
                                          'DESCONHECIDO', 'OPCAO2_TOTAL']
    values = {'NUMERO_COTACAO': '026401135081', 'NOME_ANIMAL': 'A {{NUMERO_COTACAO}} B', 'PARCELAS': '6',
              'OPCAO2_PARCELA': '532,32', 'OPCAO2_TOTAL': '3.193,91'}
    filled = qt.fill_template(template, values)
    assert document_text(filled) == ['Nº COTAÇÃO: 026401135081 - A {{NUMERO_COTACAO}} B', '6x 532,32  fim',
                                      'Total: 3.193,91']
    with zipfile.ZipFile(io.BytesIO(filled)) as archive:
        assert archive.read('word/media/image1.png') == b'\x89PNG fake'


def test_invalid_templates_are_rejected():
    for content in (b'', b'not a zip', docx(['x'])[:50]):
        with pytest.raises(qt.TemplateError):
            qt.template_tags(content)
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w') as archive:
        archive.writestr('word/other.xml', '<x/>')
    with pytest.raises(qt.TemplateError, match='Word'):
        qt.template_tags(output.getvalue())


def test_delivery_options_are_validated():
    assert qt.normalize_delivery(None) == qt.DEFAULT_DELIVERY
    assert qt.normalize_delivery({'send_template': True, 'iof_percent': '7.384', 'extra': 1})['iof_percent'] == 7.38
    for value in ({'send_swissre_pdf': False}, {'installments': 0}, {'iof_percent': 101}, {'iof_percent': 'x'}):
        with pytest.raises(qt.TemplateError):
            qt.normalize_delivery(value)


def test_render_names_file_and_enforces_whatsapp_size():
    template = docx(['{{NUMERO_COTACAO}} {{NOME_ANIMAL}}'])
    seen = []

    def convert(content):
        seen.append(document_text(content))
        return b'%PDF-1.7 ok'

    name, pdf = qt.render_quotation(swissre_pdf(), template, 'Alaiá/Sky', qt.DEFAULT_DELIVERY, convert=convert)
    assert (name, pdf) == ('COTAÇÃO SWISS RE 026401135081 - ANIMAL ALAIÁ SKY.pdf', b'%PDF-1.7 ok')
    assert seen == [['026401135081 ALAIÁ/SKY']]
    with pytest.raises(qt.TemplateError, match='512 KB'):
        qt.render_quotation(swissre_pdf(), template, 'x', {}, convert=lambda _: b'%PDF-' + b'0' * qt.MAX_WHATSAPP_PDF_BYTES)
    with pytest.raises(qt.TemplateError):
        qt.render_quotation(swissre_pdf(), template, 'x', {}, convert=lambda _: b'<html>')


class Storage:
    def __init__(self, options, template):
        self.options, self.template, self.saved = options, template, []

    def quotation_delivery(self):
        if isinstance(self.options, Exception):
            raise self.options
        return self.options

    def quotation_template(self):
        return self.template

    def save_document(self, cotacao_id, filename, content):
        self.saved.append((cotacao_id, filename, content))


@pytest.mark.parametrize('options, template, expected', [
    ({'send_swissre_pdf': True, 'send_template': False}, None, ['swissre']),
    ({'send_swissre_pdf': True, 'send_template': True}, 'ok', ['swissre', 'modelo']),
    ({'send_swissre_pdf': False, 'send_template': True}, 'ok', ['modelo']),
    # Sem template ou com falha no modelo, o cliente recebe o PDF da SwissRe.
    ({'send_swissre_pdf': False, 'send_template': True}, None, ['swissre']),
    ({'send_swissre_pdf': False, 'send_template': True}, 'broken', ['swissre']),
    (RuntimeError('banco fora'), 'ok', ['swissre']),
])
def test_bot_sends_files_chosen_in_portal(tmp_path, monkeypatch, options, template, expected):
    from app.bot.bot_handler import BotHandler
    swissre = tmp_path / 'Cotacao_026401135081.pdf'
    swissre.write_bytes(swissre_pdf())
    content = {'ok': docx(['{{NUMERO_COTACAO}}']), 'broken': b'not a docx', None: None}[template]
    storage = Storage(options, content)
    monkeypatch.setattr(qt, 'docx_to_pdf', lambda _content: b'%PDF-1.7 modelo')
    files = BotHandler(db_manager=storage)._arquivos_da_cotacao('026401135081', str(swissre), {'nome_animal': 'Alaia'})
    kinds = ['swissre' if path == str(swissre) else 'modelo' for path in files]
    assert kinds == expected
    if 'modelo' in expected:
        model = tmp_path / 'COTAÇÃO SWISS RE 026401135081 - ANIMAL ALAIA.pdf'
        assert files[-1] == str(model) and model.read_bytes() == b'%PDF-1.7 modelo'
        assert storage.saved == [('026401135081_modelo', model.name, b'%PDF-1.7 modelo')]
    else:
        assert storage.saved == []


@pytest.mark.parametrize('answers, expected', [
    (['queued', 'processing', 'sent'], True),
    (['queued', 'delivered'], True),
    (['processing', 'failed'], False),
    ([403], None),  # chave sem messages:read: espera fixa, sem confirmação
    (['queued'] * 50, None),  # tempo esgotado
])
def test_waits_for_whatsapp_queue_before_next_message(monkeypatch, answers, expected):
    """O texto final só sai depois dos PDFs: a fila do WhatsApp envia o que estiver pronto primeiro."""
    import httpx
    from app import whatsapp
    calls = []
    clock = iter(range(1000))
    monkeypatch.setattr(whatsapp.time, 'monotonic', lambda: next(clock))
    monkeypatch.setattr(whatsapp.time, 'sleep', lambda _seconds: None)

    def handler(request):
        calls.append(request.url.path)
        answer = answers[min(len(calls), len(answers)) - 1]
        if isinstance(answer, int):
            return httpx.Response(answer, json={'error': {'code': 'FORBIDDEN'}})
        return httpx.Response(200, json={'id': 'm1', 'status': answer})

    client = whatsapp.WhatsAppClient('http://whatsapp', 'wp_test-key', transport=httpx.MockTransport(handler))
    assert client.wait_sent('m1', timeout=10) is expected
    assert set(calls) == {'/api/v1/messages/m1'}
