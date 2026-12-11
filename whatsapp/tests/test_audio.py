"""Áudio recebido: referência cifrada, aviso ao bot e download sob demanda para transcrição."""
import asyncio
import json

import httpx
from conftest import INSTANCE_A, INSTANCE_B, WEBHOOK_SECRET, issue_key

from backend.app.callbacks import _event_body, bot_destination
from backend.app.events import normalize_event
from backend.app.providers import EvolutionProvider
from backend.app.worker import process_events

PHONE = '5511977776666'
HOOK = f'/internal/webhooks/evolution/{INSTANCE_A}'
AUDIO = {'url': 'https://mmg.whatsapp.net/v/t62/abc.enc', 'mimetype': 'audio/ogg; codecs=opus',
         'fileSha256': 'c2hh', 'fileLength': '18233', 'seconds': 7, 'ptt': True, 'mediaKey': 'a2V5',
         'fileEncSha256': 'ZW5j', 'directPath': '/v/t62/abc.enc', 'mediaKeyTimestamp': '1765400000',
         'waveform': 'AAAA', 'contextInfo': {'x': 1}}


class NoRegistry:
    async def current(self):
        return {}


def upsert(message_id, message):
    return {'key': {'id': message_id, 'fromMe': False, 'remoteJid': f'{PHONE}@s.whatsapp.net'}, 'message': message}


def deliver(client, data):
    return client.post(HOOK, json={'instance': f'wp_{INSTANCE_A}', 'event': 'messages.upsert', 'data': data},
                       headers={'X-Webhook-Secret': WEBHOOK_SECRET})


def test_normalizes_audio_with_download_reference():
    [item] = normalize_event('messages.upsert', upsert('a1', {'audioMessage': AUDIO}))
    assert item['message'] == '[Áudio recebido]'
    assert item['media'] == {'type': 'audio', 'seconds': 7, 'mimetype': 'audio/ogg; codecs=opus'}
    reference = item['media_ref']
    assert reference['key'] == {'id': 'a1', 'fromMe': False, 'remoteJid': f'{PHONE}@s.whatsapp.net'}
    assert 'waveform' not in reference['message']['audioMessage']
    assert 'contextInfo' not in reference['message']['audioMessage']
    # Sem chave de mídia, ou grande demais, o áudio chega só como aviso.
    [broken] = normalize_event('messages.upsert', upsert('a2', {'audioMessage': {'seconds': 3}}))
    assert broken['message'] == '[Áudio recebido]' and 'media' not in broken
    [huge] = normalize_event('messages.upsert', upsert('a3', {'audioMessage': {**AUDIO, 'fileLength': 99_000_000}}))
    assert 'media' not in huge
    [image] = normalize_event('messages.upsert', upsert('i1', {'imageMessage': {'url': 'x'}}))
    assert image['message'].startswith('[Mídia recebida') and 'media' not in image


def test_audio_is_stored_sealed_hidden_from_listing_and_downloaded_on_demand(bot, rt, work):
    assert deliver(bot, upsert('audio-1', {'audioMessage': AUDIO})).status_code == 200
    assert deliver(bot, upsert('text-1', {'conversation': 'oi'})).status_code == 200
    work(process_events, NoRegistry())
    stored = rt.pg.sql("SELECT content FROM whatsapp.messages WHERE provider_message_id = 'audio-1'")[0]['content']
    assert 'mediaKey' not in str(stored) and 'a2V5' not in str(stored)  # cifrado
    listed = {item['provider_message_id']: item for item in bot.get('/api/v1/messages').json()['items']}
    assert listed['audio-1']['message'] == '[Áudio recebido]'
    assert listed['audio-1']['media']['type'] == 'audio' and 'media_ref' not in listed['audio-1']

    params = {'instance_id': str(INSTANCE_A), 'message_id': 'audio-1'}
    response = bot.get('/api/v1/inbound-media', params=params)
    assert response.status_code == 200, response.text
    assert response.json() == {'mimetype': 'audio/ogg; codecs=opus', 'base64': 'T2dnUw==', 'seconds': 7}
    reference, message = rt.provider.media.await_args.args
    assert reference == f'wp_{INSTANCE_A}' and message['message']['audioMessage']['mediaKey'] == 'a2V5'

    assert bot.get('/api/v1/inbound-media', params={**params, 'message_id': 'text-1'}).status_code == 404
    assert bot.get('/api/v1/inbound-media', params={**params, 'message_id': 'nao-existe'}).status_code == 404


def test_audio_download_is_tenant_and_instance_scoped(client, rt, work):
    client.headers['Authorization'] = 'Bearer ' + issue_key(rt, rt.pg.tenant_a, [INSTANCE_A])
    assert deliver(client, upsert('audio-2', {'audioMessage': AUDIO})).status_code == 200
    work(process_events, NoRegistry())
    other = issue_key(rt, rt.pg.tenant_b, [INSTANCE_B])
    response = client.get('/api/v1/inbound-media', params={'instance_id': str(INSTANCE_A), 'message_id': 'audio-2'},
                          headers={'Authorization': f'Bearer {other}'})
    assert response.status_code == 404
    no_read = issue_key(rt, rt.pg.tenant_a, [INSTANCE_A], scopes=('messages:send',))
    response = client.get('/api/v1/inbound-media', params={'instance_id': str(INSTANCE_A), 'message_id': 'audio-2'},
                          headers={'Authorization': f'Bearer {no_read}'})
    assert response.status_code == 403


def test_bot_callback_carries_media_type_but_not_the_reference(rt, work):
    target = bot_destination({'tenant_id': str(rt.pg.tenant_a), 'instance_id': str(INSTANCE_A),
                              'url': 'https://bot.example.com/hook', 'include_message': True}, 's' * 40)
    [item] = normalize_event('messages.upsert', upsert('audio-3', {'audioMessage': AUDIO}))
    rt.pg.sql('''INSERT INTO whatsapp.gateway_events (event_key, tenant_id, instance_id, type, data, expires_at)
                 VALUES ('aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', %s, %s, 'messages.upsert', %s, now() + interval '1 day')''',
              (rt.pg.tenant_a, INSTANCE_A, rt.seal(item)), fetch=False)
    delivery = {'source_event': 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', 'event_id': 'e1', 'event_type': 'message.received',
                'instance_id': INSTANCE_A, 'occurred_at': __import__('datetime').datetime.now()}
    body = json.loads(work(_event_body, delivery, target))
    assert body['data'] == {'phone': PHONE, 'message': '[Áudio recebido]', 'message_id': 'audio-3',
                            'media': {'type': 'audio', 'seconds': 7, 'mimetype': 'audio/ogg; codecs=opus'}}


def test_provider_downloads_media_with_the_stored_message():
    calls = []

    def handler(request):
        calls.append((request.url.path, json.loads(request.read())))
        return httpx.Response(201, json={'base64': 'T2dnUw==', 'mimetype': 'audio/ogg'})

    async def scenario():
        async with httpx.AsyncClient(base_url='http://evolution', transport=httpx.MockTransport(handler)) as http:
            return await EvolutionProvider(http).media('wp_a', {'key': {'id': 'x'}, 'message': {'audioMessage': {}}})
    assert asyncio.run(scenario()) == {'base64': 'T2dnUw==', 'mimetype': 'audio/ogg'}
    assert calls == [('/chat/getBase64FromMediaMessage/wp_a',
                      {'message': {'key': {'id': 'x'}, 'message': {'audioMessage': {}}}, 'convertToMp4': False})]


def test_audio_keys_in_any_baileys_format_become_base64():
    raw = {**AUDIO, 'mediaKey': {'0': 1, '1': 2, '2': 255}, 'fileSha256': {'type': 'Buffer', 'data': [7, 8]},
           'fileLength': {'low': 18233, 'high': 0, 'unsigned': True}, 'mediaKeyTimestamp': '1765400000'}
    [item] = normalize_event('messages.upsert', upsert('a9', {'audioMessage': raw}))
    fields = item['media_ref']['message']['audioMessage']
    assert fields['mediaKey'] == 'AQL/' and fields['fileSha256'] == 'Bwg='
    assert fields['fileLength'] == 18233 and fields['mediaKeyTimestamp'] == 1765400000


def test_provider_falls_back_to_the_stored_message_by_id():
    calls = []

    def handler(request):
        body = json.loads(request.read())
        calls.append(body)
        if 'message' in body['message']:
            return httpx.Response(400, json={'error': 'bad media'})
        return httpx.Response(201, json={'base64': 'T2dnUw==', 'mimetype': 'audio/ogg'})

    async def scenario():
        async with httpx.AsyncClient(base_url='http://evolution', transport=httpx.MockTransport(handler)) as http:
            return await EvolutionProvider(http).media('wp_a', {'key': {'id': 'x'}, 'message': {'audioMessage': {}}})
    assert asyncio.run(scenario())['base64'] == 'T2dnUw=='
    assert calls[1] == {'message': {'key': {'id': 'x'}}, 'convertToMp4': False}
