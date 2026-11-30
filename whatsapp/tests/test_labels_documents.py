"""Etiquetas do WhatsApp Business e envio de PDF, com PostgreSQL real (migração 0015)."""
import base64

import httpx
from backend.app.events import normalize_event
from backend.app.providers import (
    WEBHOOK_EVENTS,
    WEBHOOK_EVENTS_VERSION,
    EvolutionProvider,
)
from backend.app.worker import dispatch_one, process_events, sync_gateway
from conftest import INSTANCE_A, INSTANCE_B, WEBHOOK_SECRET, issue_key

PHONE = '5511988887777'
LID = '123456789012345'
HOOK = f'/internal/webhooks/evolution/{INSTANCE_A}'
PDF = base64.b64encode(b'%PDF-1.4\n% cotacao de teste\n').decode()


class NoRegistry:
    async def current(self):
        return {}


def deliver(client, event, data, when):
    return client.post(HOOK, json={'instance': f'wp_{INSTANCE_A}', 'event': event, 'data': data, 'date_time': when},
                       headers={'X-Webhook-Secret': WEBHOOK_SECRET})


def lookup(bot, *phones):
    response = bot.post('/api/v1/labels/lookup', json={'instance_id': str(INSTANCE_A), 'phones': list(phones)})
    assert response.status_code == 200, response.text
    return response.json()['items']


def test_normalizes_label_events_and_ignores_groups():
    edit = normalize_event('labels.edit', {'id': '7', 'name': '  Cliente   VIP ', 'color': 3, 'deleted': False,
                                           'instance': 'wp_x'})
    assert edit == [{'label_id': '7', 'name': 'Cliente VIP', 'color': 3, 'deleted': False}]
    assert normalize_event('labels.edit', {'id': '../x', 'name': 'x'}) == []
    association = normalize_event('labels.association', [
        {'type': 'add', 'chatId': f'{PHONE}@s.whatsapp.net', 'labelId': '7'},
        {'type': 'remove', 'chatId': f'{LID}@lid', 'labelId': '7'},
        {'type': 'add', 'chatId': '1203630@g.us', 'labelId': '7'},
        {'type': 'rename', 'chatId': f'{PHONE}@s.whatsapp.net', 'labelId': '7'},
    ])
    assert association == [{'label_id': '7', 'action': 'add', 'phone': PHONE},
                           {'label_id': '7', 'action': 'remove', 'lid': LID}]
    message = normalize_event('messages.upsert', {'key': {'id': 'm1', 'fromMe': False, 'remoteJid': f'{LID}@lid',
                                                          'remoteJidAlt': f'{PHONE}@s.whatsapp.net'},
                                                  'message': {'conversation': 'oi'}})
    assert message == [{'message_id': 'm1', 'phone': PHONE, 'message': 'oi', 'lid': LID}]


def test_label_events_build_chat_labels_with_add_remove_add(client, bot, rt, work):
    assert deliver(client, 'LABELS_EDIT', {'id': '7', 'name': 'Orçamento enviado', 'color': 2}, '1').status_code == 200
    assert deliver(client, 'LABELS_EDIT', {'id': '9', 'name': 'Novo cliente', 'color': 5}, '2').status_code == 200
    for index, action in enumerate(('add', 'remove', 'add'), start=3):
        response = deliver(client, 'LABELS_ASSOCIATION',
                           {'type': action, 'chatId': f'{PHONE}@s.whatsapp.net', 'labelId': '7'}, str(index))
        assert response.json() == {'status': 'accepted'}
    work(process_events, NoRegistry())

    labels = bot.get('/api/v1/labels').json()['items']
    assert [(item['id'], item['name'], item['color']) for item in labels] == [
        ('9', 'Novo cliente', 5), ('7', 'Orçamento enviado', 2)]
    assert lookup(bot, PHONE, '5511900000000') == {PHONE: ['7'], '5511900000000': []}
    stored = rt.pg.sql('SELECT * FROM whatsapp.chat_labels')
    assert len(stored) == 1 and PHONE not in str(stored)

    # Etiqueta apagada no WhatsApp sai da lista e das conversas.
    deliver(client, 'LABELS_EDIT', {'id': '7', 'name': 'Orçamento enviado', 'color': 2, 'deleted': True}, '9')
    work(process_events, NoRegistry())
    assert [item['id'] for item in bot.get('/api/v1/labels').json()['items']] == ['9']
    assert lookup(bot, PHONE) == {PHONE: []}


def test_lid_association_is_found_by_phone_after_a_message(client, bot, work):
    deliver(client, 'LABELS_ASSOCIATION', {'type': 'add', 'chatId': f'{LID}@lid', 'labelId': '9'}, '1')
    work(process_events, NoRegistry())
    assert lookup(bot, PHONE) == {PHONE: []}
    deliver(client, 'MESSAGES_UPSERT', {'key': {'id': 'lid-1', 'fromMe': False, 'remoteJid': f'{LID}@lid',
                                                'remoteJidAlt': f'{PHONE}@s.whatsapp.net'},
                                        'message': {'conversation': 'Bom dia'}}, '2')
    work(process_events, NoRegistry())
    assert lookup(bot, PHONE) == {PHONE: ['9']}


def test_lid_association_uses_gateway_mapping_or_retries_later(client, bot, rt, work):
    # Vínculo LID→telefone já conhecido pelo gateway: a etiqueta aparece pelo telefone na hora.
    rt.provider.pn_for_lid.return_value = PHONE
    deliver(client, 'LABELS_EDIT', {'id': '5', 'name': '‎Novo cliente', 'color': 1}, '1')
    deliver(client, 'LABELS_ASSOCIATION', {'type': 'add', 'chatId': f'{LID}@lid', 'labelId': '5'}, '2')
    work(process_events, NoRegistry())
    assert lookup(bot, PHONE) == {PHONE: ['5']}
    assert [item['name'] for item in bot.get('/api/v1/labels').json()['items']] == ['Novo cliente']
    rt.provider.pn_for_lid.assert_awaited_with(f'wp_{INSTANCE_A}', LID)

    # Vínculo ainda desconhecido: fica pendente (cifrado) e o ciclo de manutenção resolve depois.
    other_phone, other_lid = '5511977776666', '998877665544'
    rt.provider.pn_for_lid.return_value = None
    deliver(client, 'LABELS_ASSOCIATION', {'type': 'add', 'chatId': f'{other_lid}@lid', 'labelId': '5'}, '3')
    work(process_events, NoRegistry())
    assert lookup(bot, other_phone) == {other_phone: []}
    pending = rt.redis.values[f'lid-pending:{INSTANCE_A}']
    assert len(pending) == 1 and other_lid not in str(pending)
    rt.provider.pn_for_lid.return_value = other_phone
    work(sync_gateway)
    assert lookup(bot, other_phone) == {other_phone: ['5']}
    assert rt.redis.values[f'lid-pending:{INSTANCE_A}'] == {}


def test_evolution_provider_reads_lid_mapping():
    import asyncio
    import json

    class Store:
        async def hget(self, key, field):
            assert key == 'evolution:instance:evo-uuid'
            values = {f'lid-mapping-{LID}_reverse': json.dumps(json.dumps(PHONE)),  # formato da Evolution
                      'lid-mapping-222222_reverse': json.dumps('5511900001111')}
            return values.get(field)

    def handler(request):
        assert request.url.path == '/instance/fetchInstances'
        return httpx.Response(200, json=[{'id': 'evo-uuid', 'name': f'wp_{INSTANCE_A}'}])

    async def run():
        async with httpx.AsyncClient(base_url='http://evolution', transport=httpx.MockTransport(handler)) as http:
            provider = EvolutionProvider(http, Store())
            return (await provider.pn_for_lid(f'wp_{INSTANCE_A}', LID),
                    await provider.pn_for_lid(f'wp_{INSTANCE_A}', '222222'),
                    await provider.pn_for_lid(f'wp_{INSTANCE_A}', '111111'),
                    await EvolutionProvider(http).pn_for_lid(f'wp_{INSTANCE_A}', LID))

    assert asyncio.run(run()) == (PHONE, '5511900001111', None, None)


def test_labels_are_tenant_scoped(client, bot, rt, work):
    deliver(client, 'LABELS_EDIT', {'id': '1', 'name': 'Da empresa A', 'color': 1}, '1')
    work(process_events, NoRegistry())
    other = {'Authorization': 'Bearer ' + issue_key(rt, rt.pg.tenant_b, [INSTANCE_B])}
    assert bot.get('/api/v1/labels', headers=other).json()['items'] == []
    assert bot.post('/api/v1/labels/lookup', headers=other,
                    json={'instance_id': str(INSTANCE_A), 'phones': [PHONE]}).status_code == 404
    assert bot.get('/api/v1/labels', params={'instance_id': str(INSTANCE_B)}).status_code == 404
    limited = {'Authorization': 'Bearer ' + issue_key(rt, rt.pg.tenant_a, [INSTANCE_A], scopes=('messages:send',))}
    assert bot.get('/api/v1/labels', headers=limited).status_code == 403


def test_sync_reconfigures_webhook_once_and_keeps_event_names(rt, work):
    rt.provider.labels.return_value = [{'id': '4', 'name': 'Oramento', 'color': '6'}, {'id': 'x y', 'name': 'ruim'}]
    rt.pg.sql("INSERT INTO whatsapp.labels (tenant_id, instance_id, label_id, name, color) "
              "VALUES (%s, %s, '4', 'Orçamento', 1)", (rt.pg.tenant_a, INSTANCE_A), fetch=False)
    work(sync_gateway)
    work(sync_gateway)
    assert rt.provider.configure_webhook.await_count == 2  # uma vez por instância (A e B)
    calls = rt.provider.configure_webhook.await_args_list
    assert {call.args[1].rsplit('/', 1)[-1] for call in calls} == {str(INSTANCE_A), str(INSTANCE_B)}
    assert {call.args[2] for call in calls} == {WEBHOOK_SECRET}
    rows = rt.pg.sql("SELECT label_id, name, color FROM whatsapp.labels WHERE instance_id = %s", (INSTANCE_A,))
    # O nome com acento vindo do evento é preservado; a cor é atualizada.
    assert rows == [{'label_id': '4', 'name': 'Orçamento', 'color': 6}]
    assert rt.redis.values[f'webhook-events:{INSTANCE_A}'] == WEBHOOK_EVENTS_VERSION
    assert {'LABELS_EDIT', 'LABELS_ASSOCIATION'} <= set(WEBHOOK_EVENTS)


def test_document_is_queued_encrypted_sent_and_media_removed(bot, rt, work):
    body = {'instance_id': str(INSTANCE_A), 'phone': PHONE, 'file_name': 'Cotacao_123.pdf', 'base64': PDF,
            'caption': 'Sua cotação', 'idempotency_key': 'pdf-1'}
    first = bot.post('/api/v1/messages/send-document', json=body)
    assert first.status_code == 202, first.text
    assert bot.post('/api/v1/messages/send-document', json=body).json()['id'] == first.json()['id']
    [media] = rt.pg.sql('SELECT data FROM whatsapp.message_media')
    assert PDF not in media['data']
    work(dispatch_one)
    rt.provider.send_document.assert_awaited_once()
    reference, phone, document, caption = rt.provider.send_document.await_args.args
    assert (reference, phone, caption) == (f'wp_{INSTANCE_A}', PHONE, 'Sua cotação')
    assert document == {'file_name': 'Cotacao_123.pdf', 'mimetype': 'application/pdf', 'size': 28, 'base64': PDF}
    assert rt.pg.sql('SELECT count(*) AS total FROM whatsapp.message_media')[0]['total'] == 0
    message = bot.get('/api/v1/messages/' + first.json()['id']).json()
    assert message['status'] == 'sent' and message['kind'] == 'document'
    assert message['document']['file_name'] == 'Cotacao_123.pdf'


def test_document_validation(bot):
    base = {'instance_id': str(INSTANCE_A), 'phone': PHONE, 'file_name': 'Cotacao.pdf', 'idempotency_key': 'pdf-2'}
    for changes in ({'base64': base64.b64encode(b'<html>').decode()}, {'base64': 'nao-e-base64!'},
                    {'base64': PDF, 'file_name': '../etc/passwd'}, {'base64': PDF, 'file_name': 'x.exe'},
                    {'base64': base64.b64encode(b'%PDF-' + b'0' * (512 * 1024)).decode()}):
        assert bot.post('/api/v1/messages/send-document', json={**base, **changes}).status_code == 422, changes


def test_provider_sends_media_as_base64_and_sets_webhook():
    import asyncio

    import httpx

    calls = []

    def handler(request):
        calls.append((request.method, request.url.path, request.read()))
        return httpx.Response(201, json={'key': {'id': 'x'}})

    async def scenario():
        async with httpx.AsyncClient(base_url='http://evolution', transport=httpx.MockTransport(handler)) as http:
            provider = EvolutionProvider(http)
            await provider.send_document('wp_a', PHONE, {'file_name': 'a.pdf', 'mimetype': 'application/pdf',
                                                         'base64': PDF}, 'legenda')
            await provider.configure_webhook('wp_a', 'http://backend:8000/hook', 'segredo')
    asyncio.run(scenario())
    assert calls[0][1] == '/message/sendMedia/wp_a' and b'"mediatype":"document"' in calls[0][2].replace(b' ', b'')
    assert calls[1][1] == '/webhook/set/wp_a' and b'LABELS_ASSOCIATION' in calls[1][2]
