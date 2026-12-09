"""API interna, webhook, worker do bot e isolamento no PostgreSQL (schema cotacao)."""
import hashlib
import hmac
import json
import time
from uuid import uuid4

import psycopg
import pytest
from psycopg.rows import dict_row

PHONE = '5511977776666'


def signed(body: dict, secret: str, timestamp: int | None = None) -> tuple[bytes, dict]:
    raw = json.dumps(body).encode()
    stamp = str(timestamp or int(time.time()))
    digest = hmac.new(secret.encode(), stamp.encode() + b'.' + raw, hashlib.sha256).hexdigest()
    return raw, {'X-Timestamp': stamp, 'X-Signature': f'sha256={digest}', 'Content-Type': 'application/json'}


def received(message: str, phone: str = PHONE) -> dict:
    return {'id': str(uuid4()), 'type': 'message.received', 'instance_id': str(uuid4()),
            'occurred_at': '2026-11-30T12:00:00+00:00', 'data': {'phone': phone, 'message': message, 'message_id': 'x'}}


def run_inbox(bot):
    from app.worker import run_one
    while event := bot.store.claim_inbound():
        run_one(bot, event)


def test_split_text_respects_whatsapp_limit():
    from app.whatsapp import split_text
    parts = split_text(('Parágrafo longo. ' * 300 + '\n\n') * 3)
    assert len(parts) > 1 and all(len(part) <= 4096 for part in parts)


def test_session_serialization_round_trip():
    from datetime import datetime

    from app.bot.conversation_flow import ConversationState
    from app.store import decode_session, encode_session
    state = {'state': ConversationState.COTACAO_CONCLUIDA, 'data': {'uf': 'SP'}, 'created_at': datetime(2026, 1, 2, 3, 4),
             'cotacoes_realizadas': [{'cotacao_id': '1', 'timestamp': '2026-01-01T00:00:00'}]}
    assert decode_session(json.loads(json.dumps(encode_session(state)))) == state


def test_cotacao_role_is_tenant_scoped_and_cannot_read_portal(pg, client):
    client.store.add_message(PHONE, 'user', 'da empresa A')
    with psycopg.connect(pg.app_url, autocommit=True, row_factory=dict_row) as conn:
        assert conn.execute('SELECT count(*) AS total FROM cotacao.messages').fetchone()['total'] == 0
        with conn.transaction():
            conn.execute("SELECT set_config('cotacao.tenant_id', %s, true)", (str(pg.other),))
            assert conn.execute('SELECT count(*) AS total FROM cotacao.messages').fetchone()['total'] == 0
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with conn.transaction():
                conn.execute("SELECT set_config('cotacao.tenant_id', %s, true)", (str(pg.tenant),))
                conn.execute("INSERT INTO cotacao.messages (tenant_id, phone, sender, message) "
                             "VALUES (%s, %s, 'user', 'x')", (pg.other, PHONE))
        for statement in ('SELECT * FROM futuranext.organizations', 'SELECT * FROM whatsapp.messages',
                          'DELETE FROM cotacao.messages', 'UPDATE cotacao.messages SET message = %s'):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(statement, ('x',) if '%s' in statement else ())
    rows = pg.sql('''SELECT relname FROM pg_class WHERE relnamespace = 'cotacao'::regnamespace AND relkind = 'r'
                     AND NOT (relrowsecurity AND relforcerowsecurity)''')
    assert rows == []


def test_service_requires_token_and_configured_tenant(client, pg):
    assert client.get(f'{client.base}/stats', headers={'Authorization': 'Bearer outro'}).status_code == 401
    assert client.get(f'/service/v1/tenants/{pg.other}/cotacao/stats').status_code == 404
    assert client.get(f'{client.base}/stats').json()['total_clients'] == 0
    assert client.get('/health/ready').json() == {'status': 'ok'}


def test_webhook_signature_dedup_and_ignored_events(client, settings):
    secret = settings.whatsapp_webhook_secret.get_secret_value()
    body = received('Olá')
    raw, headers = signed(body, secret)
    assert client.post('/webhooks/whatsapp', content=raw, headers=headers).json() == {'status': 'accepted'}
    assert client.post('/webhooks/whatsapp', content=raw, headers=headers).json() == {'status': 'duplicate'}
    raw, headers = signed(body, 'segredo-errado')
    assert client.post('/webhooks/whatsapp', content=raw, headers=headers).status_code == 401
    raw, headers = signed(body, secret, int(time.time()) - 3600)
    assert client.post('/webhooks/whatsapp', content=raw, headers=headers).status_code == 401
    raw, headers = signed({**body, 'id': str(uuid4()), 'type': 'message.status'}, secret)
    assert client.post('/webhooks/whatsapp', content=raw, headers=headers).json() == {'status': 'ignored'}
    raw, headers = signed({**received(''), 'data': {}}, secret)
    assert client.post('/webhooks/whatsapp', content=raw, headers=headers).json() == {'status': 'ignored'}


def test_bot_answers_and_handoff_pauses_until_agent_returns_conversation(client, bot, whatsapp):
    for text in ('oi', 'quero falar com um atendente'):
        client.store.enqueue_inbound(uuid4(), PHONE, text, None)
        run_inbox(bot)
    assert whatsapp.sent and whatsapp.sent[0][0] == PHONE
    assert client.store.get_mode(PHONE) == 'human'
    replies = len(whatsapp.sent)

    client.store.enqueue_inbound(uuid4(), PHONE, 'alguém aí?', None)
    run_inbox(bot)
    assert len(whatsapp.sent) == replies  # modo humano: o bot não responde

    detail = client.get(f'{client.base}/conversations/{PHONE}').json()
    assert [m['sender'] for m in detail['messages']].count('user') == 3
    assert detail['attendance_mode'] == 'human'
    [summary] = client.get(f'{client.base}/conversations').json()
    assert summary['needs_human'] and summary['status'] == 'human'

    # O agente responde pelo portal e devolve a conversa ao bot.
    assert client.post(f'{client.base}/conversations/{PHONE}/send', json={'message': 'Olá, sou a Ana'}).json()['success']
    assert whatsapp.sent[-1] == (PHONE, 'Olá, sou a Ana')
    assert client.put(f'{client.base}/conversations/{PHONE}/mode', json={'mode': 'bot'}).json()['mode'] == 'bot'
    state, _ = client.store.load_session(PHONE)
    assert state['state'].value == 'initial'
    client.store.enqueue_inbound(uuid4(), PHONE, 'oi de novo', None)
    run_inbox(bot)
    assert len(whatsapp.sent) > replies + 1
    [summary] = client.get(f'{client.base}/conversations').json()
    assert not summary['needs_human'] and summary['has_human_response']


def test_media_is_logged_without_bot_and_unlicensed_tenant_stops(client, bot, whatsapp, pg):
    from app.store import MEDIA_PLACEHOLDER
    client.store.enqueue_inbound(uuid4(), PHONE, MEDIA_PLACEHOLDER, None)
    run_inbox(bot)
    assert whatsapp.sent == []
    assert client.store.messages(PHONE)[0]['message'] == '[Mídia recebida]'
    pg.sql('UPDATE futuranext.tenant_products SET active = false WHERE tenant_id = %s', (pg.tenant,), fetch=False)
    try:
        client.store.enqueue_inbound(uuid4(), PHONE, 'oi', None)
        run_inbox(bot)
        assert whatsapp.sent == []
        assert pg.sql("SELECT error_code FROM cotacao.inbound_events WHERE status = 'failed'")[0]['error_code'] == 'LICENSE_INACTIVE'
    finally:
        pg.sql('UPDATE futuranext.tenant_products SET active = true WHERE tenant_id = %s', (pg.tenant,), fetch=False)


def test_conversations_include_whatsapp_labels(client, whatsapp):
    client.store.add_message(PHONE, 'user', 'oi')
    client.store.add_message('5511900001111', 'user', 'olá')
    whatsapp.chat_labels = {PHONE: ['9', '7']}
    items = {item['phone']: item for item in client.get(f'{client.base}/conversations').json()}
    assert [label['name'] for label in items[PHONE]['labels']] == ['VIP', 'Orçamento enviado']
    assert items['5511900001111']['labels'] == []
    detail = client.get(f'{client.base}/conversations/{PHONE}').json()
    assert detail['labels_available'] and [label['id'] for label in detail['labels']] == ['9', '7']
    assert client.get(f'{client.base}/labels').json()['available'] is True


def test_agent_send_reports_whatsapp_problems(client, whatsapp):
    whatsapp.fail_with = 'NOT_CONNECTED'
    response = client.post(f'{client.base}/conversations/{PHONE}/send', json={'message': 'Olá'})
    assert response.status_code == 409 and 'desconectado' in response.json()['detail']
    assert client.store.messages(PHONE) == []


def test_admin_only_configuration(client):
    topic = {'titulo': 'Carência', 'resumo': 'Prazo de carência', 'palavras_chave': ['carencia'], 'ativo': True}
    assert client.post(f'{client.base}/faq/topics', json=topic).status_code == 403
    assert client.put(f'{client.base}/swissre/rules', json={'general': {}}).status_code == 403
    admin = {'X-Actor-Role': 'admin'}
    created = client.post(f'{client.base}/faq/topics', json=topic, headers=admin).json()['topic']
    assert created['_id'] == 1 and created['updated_by'] == 'agente@example.test'
    updated = client.put(f'{client.base}/faq/topics/1', json={**topic, 'titulo': 'Carência (dias)'}, headers=admin)
    assert updated.json()['topic']['titulo'] == 'Carência (dias)'
    assert client.delete(f'{client.base}/faq/topics/1', headers=admin).json()['success']
    assert client.get(f'{client.base}/faq/topics').json()[0]['ativo'] is False
    rules = client.get(f'{client.base}/swissre/rules').json()
    assert '64014' in rules['products']
    rules['general']['codAfinidade'] = '27'
    assert client.put(f'{client.base}/swissre/rules', json=rules, headers=admin).json()['success']
    assert client.get(f'{client.base}/swissre/rules').json()['general']['codAfinidade'] == '27'
    schedule = client.get(f'{client.base}/bot/schedule').json()
    assert schedule['timezone'] == 'America/Sao_Paulo'


def test_quotations_and_protected_pdf(client):
    client.store.add_message(PHONE, 'bot', '*Cotação #026401130960 concluída com sucesso!*')
    client.store.save_pdf('026401130960', 'Cotacao_026401130960.pdf', b'%PDF-1.4 teste')
    client.store.add_quotation(PHONE, {'nome_solicitante': 'Maria'}, pdf_path=None, status='completed',
                               completed_by='bot', cotacao_id='026401130961')
    detail = client.get(f'{client.base}/conversations/{PHONE}').json()
    assert [file['cotacao_id'] for file in detail['files']] == ['026401130960']
    assert detail['client_data'] == {'nome_solicitante': 'Maria'}
    pdf = client.get(f'{client.base}/quotations/026401130960/pdf')
    assert pdf.content == b'%PDF-1.4 teste' and pdf.headers['content-type'] == 'application/pdf'
    assert client.get(f'{client.base}/quotations/..%2Fx/pdf').status_code in {404, 422}
    [quote] = client.get(f'{client.base}/quotations').json()
    assert quote['client_data']['nome_solicitante'] == 'Maria' and quote['created_at'].endswith('-03:00')
    stats = client.get(f'{client.base}/stats').json()
    assert stats['quotations_completed'] == 1 and stats['quotations_by_bot'] == 1
    [summary] = client.get(f'{client.base}/conversations').json()
    assert summary['name'] == 'Maria' and summary['quotation_completed']


def test_complete_quotation_uses_collected_data(client, whatsapp):
    assert client.post(f'{client.base}/conversations/{PHONE}/complete').status_code == 404
    client.store.save_session(PHONE, {'state': 'x', 'data': {'nome_solicitante': 'João', 'uf': 'MG'}})
    assert client.post(f'{client.base}/conversations/{PHONE}/complete').json()['success']
    assert 'Cotação finalizada' in whatsapp.sent[-1][1]
    [quote] = client.get(f'{client.base}/quotations').json()
    assert quote['completed_by'] == 'human' and quote['agent_email'] == 'agente@example.test'


def test_delivery_options_and_template_are_managed_by_admin(client):
    from urllib.parse import quote

    from test_quote_template import docx
    base, admin = client.base, {'X-Actor-Role': 'admin'}
    current = client.get(f'{base}/delivery').json()
    assert (current['send_swissre_pdf'], current['send_template'], current['template']) == (True, False, None)
    assert (current['iof_percent'], current['installments']) == (7.38, 6)
    assert {'NUMERO_COTACAO', 'OPCAO1_TOTAL', 'OPCAO2_PARCELA'} <= {field['name'] for field in current['fields']}

    options = {'send_swissre_pdf': False, 'send_template': True, 'iof_percent': 7.38, 'installments': 6}
    template = docx(['Nº {{NUMERO_COTACAO}}', ' {{XYZ}}'])
    assert client.put(f'{base}/delivery', json=options).status_code == 403
    assert client.put(f'{base}/delivery/template', content=template, headers={'X-Filename': 'a.docx'}).status_code == 403
    missing = client.put(f'{base}/delivery', json=options, headers=admin)
    assert missing.status_code == 422 and 'template' in missing.json()['detail']
    nothing = client.put(f'{base}/delivery', json={**options, 'send_template': False}, headers=admin)
    assert nothing.status_code == 422 and 'ao menos um' in nothing.json()['detail']
    for body, name in ((b'nao e word', 'a.docx'), (template, 'a.pdf'), (b'', 'a.docx')):
        assert client.put(f'{base}/delivery/template', content=body,
                          headers={**admin, 'X-Filename': name}).status_code == 422, name

    saved = client.put(f'{base}/delivery/template', content=template,
                       headers={**admin, 'X-Filename': quote('C:\\Modelos\\Cotação Equinos.docx')}).json()
    assert saved['template']['filename'] == 'Cotação Equinos.docx' and saved['template']['size'] == len(template)
    assert saved['template']['tags'] == ['NUMERO_COTACAO', 'XYZ'] and saved['template']['unknown_tags'] == ['XYZ']
    assert saved['template']['updated_by'] == 'agente@example.test'
    updated = client.put(f'{base}/delivery', json={**options, 'iof_percent': 7.5, 'installments': 10}, headers=admin)
    assert (updated.json()['send_template'], updated.json()['installments']) == (True, 10)
    assert client.store.setting('quotation_delivery') == {**options, 'iof_percent': 7.5, 'installments': 10}
    download = client.get(f'{base}/delivery/template')
    assert download.content == template and download.headers['content-type'].startswith('application/vnd.openxml')

    # O PDF do modelo gerado pelo bot aparece ao lado do PDF da SwissRe na conversa.
    client.store.add_quotation(PHONE, {'nome_animal': 'Alaia'}, pdf_path='x', status='completed',
                               completed_by='bot', cotacao_id='026401135081')
    client.store.save_pdf('026401135081', 'Cotacao_026401135081.pdf', b'%PDF-1.4 swissre')
    client.store.save_pdf('026401135081_modelo', 'COTAÇÃO SWISS RE 026401135081 - ANIMAL ALAIA.pdf', b'%PDF-1.4 modelo')
    files = client.get(f'{base}/conversations/{PHONE}').json()['files']
    assert [item['cotacao_id'] for item in files] == ['026401135081', '026401135081_modelo']
    assert client.get(f'{base}/quotations/026401135081_modelo/pdf').content == b'%PDF-1.4 modelo'


def test_bot_reads_delivery_and_template_from_database(client):
    from app.worker import BotStorage
    from test_quote_template import docx
    storage = BotStorage(client.store)
    assert storage.quotation_delivery()['send_template'] is False and storage.quotation_template() is None
    client.store.save_template('modelo.docx', docx(['{{NUMERO_COTACAO}}']), user_email='admin@example.test')
    assert storage.quotation_template().startswith(b'PK')
    storage.save_document('026401135081_modelo', 'modelo.pdf', b'%PDF-1.4 x')
    assert bytes(client.store.pdf('026401135081_modelo')['content']) == b'%PDF-1.4 x'
