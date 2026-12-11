"""Normalização e aplicação idempotente de eventos do gateway."""
import base64
import json
import re
from datetime import timedelta

from .core import fetch_one, new_id, now
from .providers import connection_state

RANKS = {'sent': 1, 'delivered': 2, 'read': 3}
LABEL_ID = re.compile(r'[0-9A-Za-z_.:-]{1,64}')
PHONE = re.compile(r'[1-9][0-9]{7,14}')
LID = re.compile(r'[0-9]{5,30}')
# O WhatsApp prefixa nomes de etiquetas/listas com marcas de direção (U+200E etc.), invisíveis na tela.
BIDI_MARKS = re.compile(r'[\u200e\u200f\u202a-\u202e\u2066-\u2069]')
LID_PENDING_SECONDS = 7 * 86400

OPT_OUT_WORDS = frozenset({'SAIR', 'PARAR', 'STOP'})
AUDIO_TEXT = '[Áudio recebido]'
MEDIA_TEXT = '[Mídia recebida; download não disponível no MVP]'
# Campos do audioMessage que o gateway precisa para baixar o arquivo do WhatsApp depois.
AUDIO_FIELDS = ('url', 'mimetype', 'fileSha256', 'fileLength', 'seconds', 'ptt', 'mediaKey', 'fileEncSha256',
                'directPath', 'mediaKeyTimestamp')
MAX_AUDIO_BYTES = 16 * 1024 * 1024


BYTE_FIELDS = ('mediaKey', 'fileSha256', 'fileEncSha256')
LONG_FIELDS = ('fileLength', 'mediaKeyTimestamp', 'seconds')


def as_base64(value):
    """Bytes do Baileys em base64, venham como texto, {type: Buffer, data}, lista ou {"0": n, ...}."""
    if isinstance(value, str):
        return value
    if isinstance(value, dict) and value.get('type') == 'Buffer':
        value = value.get('data')
        if isinstance(value, str):
            return value
    if isinstance(value, dict) and value and all(str(key).isdigit() for key in value):
        value = [value[key] for key in sorted(value, key=int)]
    if isinstance(value, list) and all(isinstance(item, int) and 0 <= item <= 255 for item in value):
        return base64.b64encode(bytes(value)).decode()
    return None


def as_number(value):
    """Long do protobuf: número, texto ou {low, high}."""
    if isinstance(value, dict) and 'low' in value:
        return (int(value.get('high') or 0) << 32) + (int(value['low']) & 0xFFFFFFFF)
    return int(value or 0)


def audio_media(key, audio):
    """Referência para baixar o áudio depois (fica cifrada); None se o áudio não pode ser usado."""
    if not isinstance(audio, dict):
        return None
    fields = {name: audio[name] for name in AUDIO_FIELDS if name in audio and audio[name] is not None}
    try:
        for name in BYTE_FIELDS:
            if name in fields:
                fields[name] = as_base64(fields[name])
        for name in LONG_FIELDS:
            if name in fields:
                fields[name] = as_number(fields[name])
        size = int(fields.get('fileLength') or 0)
        seconds = max(0, int(fields.get('seconds') or 0))
    except (TypeError, ValueError):
        return None
    if not fields.get('mediaKey') or not (fields.get('directPath') or fields.get('url')) or size > MAX_AUDIO_BYTES:
        return None
    reference = {'key': {name: key[name] for name in ('id', 'remoteJid', 'fromMe', 'participant') if name in key},
                 'message': {'audioMessage': fields}}
    if len(json.dumps(reference, default=str)) > 8192:
        return None
    return {'type': 'audio', 'seconds': seconds,
            'mimetype': str(fields.get('mimetype') or 'audio/ogg')[:100]}, reference


def label_name(value) -> str:
    return ' '.join(BIDI_MARKS.sub('', str(value or '')).split())[:100]


def chat_reference(jid):
    """Converte o JID da conversa em {'phone': ...} ou {'lid': ...}; grupos e outros tipos ficam de fora."""
    if not isinstance(jid, str):
        return None
    user, _, server = jid.partition('@')
    user = user.split(':')[0]
    if server == 's.whatsapp.net' and PHONE.fullmatch(user):
        return {'phone': user}
    if server == 'lid' and LID.fullmatch(user):
        return {'lid': user}
    return None


def label_color(value):
    try:
        color = int(value)
    except (TypeError, ValueError):
        return 0
    return color if 0 <= color <= 99 else 0


def chat_hash(rt, tenant, reference):
    """Mesmo HMAC de telefone das mensagens; LIDs usam um espaço de nomes próprio."""
    if 'phone' in reference:
        return rt.digest(f'{tenant}:{reference["phone"]}')
    return rt.digest(f'{tenant}:lid:{reference["lid"]}')


def normalize_event(event, data):
    result = []
    for row in data if isinstance(data, list) else [data]:
        if not isinstance(row, dict):
            continue
        if event == 'connection.update':
            result.append({'state': connection_state(row.get('state')), 'wuid': str(row.get('wuid', ''))[:80]})
        elif event == 'messages.update':
            key = row.get('key') or {}
            message_id = row.get('keyId') or key.get('id')
            state = row.get('status', (row.get('update') or {}).get('status'))
            state = {1: 'PENDING', 2: 'SERVER_ACK', 3: 'DELIVERY_ACK', 4: 'READ', 5: 'PLAYED'}.get(state, state)
            mapped = {'SERVER_ACK': 'sent', 'DELIVERY_ACK': 'delivered', 'READ': 'read', 'PLAYED': 'read'}.get(state)
            if message_id and mapped:
                result.append({'message_id': str(message_id)[:200], 'status': mapped})
        elif event == 'labels.edit':
            label_id = str(row.get('id', ''))
            if not LABEL_ID.fullmatch(label_id):
                continue
            name = label_name(row.get('name')) or label_id
            result.append({'label_id': label_id, 'name': name, 'color': label_color(row.get('color')),
                           'deleted': row.get('deleted') is True})
        elif event == 'labels.association':
            label_id, action = str(row.get('labelId', '')), row.get('type')
            reference = chat_reference(row.get('chatId'))
            if reference and action in ('add', 'remove') and LABEL_ID.fullmatch(label_id):
                result.append({'label_id': label_id, 'action': action, **reference})
        else:
            key = row.get('key') or {}
            if key.get('fromMe') or not key.get('id'):
                continue
            jid = key.get('remoteJidAlt') or key.get('remoteJid', '')
            if not isinstance(jid, str) or not jid.endswith('@s.whatsapp.net'):
                continue
            phone = jid.split('@')[0]
            if not re.fullmatch(r'[1-9][0-9]{7,14}', phone):
                continue
            message = row.get('message') or {}
            text = message.get('conversation') or (message.get('extendedTextMessage') or {}).get('text')
            audio = None if text else audio_media(key, message.get('audioMessage'))
            fallback = AUDIO_TEXT if audio or message.get('audioMessage') else MEDIA_TEXT
            item = {'message_id': str(key['id'])[:200], 'phone': phone, 'message': str(text or fallback)[:4096]}
            if audio:
                item['media'], item['media_ref'] = audio
            # Conta com endereçamento LID: guarda o vínculo para achar as etiquetas pelo telefone.
            lid = chat_reference(key.get('remoteJid'))
            if lid and 'lid' in lid:
                item['lid'] = lid['lid']
            result.append(item)
    return result


async def save_alias(conn, tenant, iid, alias_hash, phone_hash):
    await conn.execute('''
        INSERT INTO whatsapp.chat_aliases (tenant_id, instance_id, alias_hash, phone_hash, updated_at)
        VALUES (%s, %s, %s, %s, now())
        ON CONFLICT (tenant_id, instance_id, alias_hash) DO UPDATE SET phone_hash = EXCLUDED.phone_hash,
            updated_at = EXCLUDED.updated_at''', (tenant, iid, alias_hash, phone_hash))


async def link_lid(rt, conn, tenant, iid, reference, lid) -> bool:
    """Liga o LID da conversa ao telefone, para o portal achar as etiquetas pelo número.

    A Evolution troca o LID pelo telefone nas mensagens, então o vínculo vem do mapeamento LID→telefone
    que o próprio WhatsApp entrega ao aparelho conectado. Sem vínculo ainda (contato sem conversa desde
    a conexão), o LID fica pendente (cifrado no Redis) e o worker tenta de novo por até 7 dias.
    """
    from .providers import ProviderError
    alias = chat_hash(rt, tenant, {'lid': lid})
    pending = f'lid-pending:{iid}'
    if await fetch_one(conn, 'SELECT 1 AS ok FROM whatsapp.chat_aliases WHERE tenant_id = %s AND instance_id = %s '
                             'AND alias_hash = %s', (tenant, iid, alias)):
        await rt.redis.hdel(pending, alias)
        return True
    try:
        phone = await rt.provider.pn_for_lid(reference, lid)
    except ProviderError:
        phone = None
    if not phone or not PHONE.fullmatch(phone):
        await rt.redis.hset(pending, alias, rt.seal({'lid': lid}))
        await rt.redis.expire(pending, LID_PENDING_SECONDS)
        return False
    await save_alias(conn, tenant, iid, alias, rt.digest(f'{tenant}:{phone}'))
    await rt.redis.hdel(pending, alias)
    return True


async def process_event(rt, conn, event):
    """Aplica um evento na transação do worker. Retorna False quando ainda não há correlação."""
    from .api import suppress
    data = rt.unseal(event['data'])
    tenant, iid = event['tenant_id'], event['instance_id']
    instance = await fetch_one(conn, 'SELECT * FROM whatsapp.instances WHERE id = %s AND tenant_id = %s', (iid, tenant))
    if not instance:
        return True
    if event['type'] == 'connection.update':
        state = data['state']
        update = {'connection_state': state, 'observed_at': now()}
        if state in ('connected', 'disconnected') and state != instance['connection_state']:
            update['last_connected_at' if state == 'connected' else 'last_disconnected_at'] = now()
            await rt.audit(conn, tenant, 'gateway', 'instance.connection.' + state, iid)
        phone = data.get('wuid', '').split('@')[0]
        if phone:
            update['phone_masked'] = '•••• ' + phone[-4:]
            update['connected_phone'] = rt.seal(phone)
        update['last_event_at'] = event['created_at']
        assignments = ', '.join(f'{column} = %s' for column in update)
        await conn.execute(
            f'UPDATE whatsapp.instances SET {assignments} WHERE id = %s AND tenant_id = %s '
            "AND connection_state <> 'deleting' AND (last_event_at IS NULL OR last_event_at < %s)",
            (*update.values(), iid, tenant, event['created_at']))
        if state == 'connected':
            await rt.redis.delete(f'qr:{iid}')
            await rt.redis.delete(f'labels-sync:{iid}')  # sincroniza as etiquetas no próximo ciclo
    elif event['type'] == 'labels.edit':
        if data['deleted']:
            await conn.execute('DELETE FROM whatsapp.chat_labels WHERE tenant_id = %s AND instance_id = %s '
                               'AND label_id = %s', (tenant, iid, data['label_id']))
            await conn.execute('DELETE FROM whatsapp.labels WHERE tenant_id = %s AND instance_id = %s '
                               'AND label_id = %s', (tenant, iid, data['label_id']))
        else:
            await conn.execute('''
                INSERT INTO whatsapp.labels (tenant_id, instance_id, label_id, name, color, updated_at)
                VALUES (%s, %s, %s, %s, %s, now())
                ON CONFLICT (tenant_id, instance_id, label_id) DO UPDATE SET name = EXCLUDED.name,
                    color = EXCLUDED.color, updated_at = EXCLUDED.updated_at''',
                (tenant, iid, data['label_id'], data['name'], data['color']))
    elif event['type'] == 'labels.association':
        target = chat_hash(rt, tenant, data)
        if 'lid' in data:
            await link_lid(rt, conn, tenant, iid, instance['provider_ref'], data['lid'])
        if data['action'] == 'add':
            await conn.execute('''
                INSERT INTO whatsapp.chat_labels (tenant_id, instance_id, chat_hash, label_id)
                VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING''', (tenant, iid, target, data['label_id']))
        else:
            await conn.execute('DELETE FROM whatsapp.chat_labels WHERE tenant_id = %s AND instance_id = %s '
                               'AND chat_hash = %s AND label_id = %s', (tenant, iid, target, data['label_id']))
    elif event['type'] == 'messages.update':
        doc = await fetch_one(conn, '''
            SELECT id, status FROM whatsapp.messages WHERE tenant_id = %s AND instance_id = %s
              AND provider_message_id = %s AND direction = 'outbound' ORDER BY created_at LIMIT 1''',
            (tenant, iid, data['message_id']))
        if not doc:
            return False
        if RANKS.get(doc['status'], 0) < RANKS[data['status']]:
            await conn.execute('UPDATE whatsapp.messages SET status = %s, updated_at = now(), error_code = NULL '
                               'WHERE id = %s AND tenant_id = %s AND status = %s',
                               (data['status'], doc['id'], tenant, doc['status']))
    else:
        phone_hash = rt.digest(f'{tenant}:{data["phone"]}')
        if data.get('lid'):
            await save_alias(conn, tenant, iid, chat_hash(rt, tenant, {'lid': data['lid']}), phone_hash)
        # CANCELAR não entra: o cliente usa a palavra para desmarcar atendimento, e o bot confirma antes.
        if data['message'].strip().upper() in OPT_OUT_WORDS:
            await suppress(rt, conn, tenant, phone_hash, 'Solicitação recebida por WhatsApp')
        created = now()
        await conn.execute('''
            INSERT INTO whatsapp.messages (id, tenant_id, instance_id, provider_message_id, direction, status,
                phone_hash, content, created_at, content_expires_at, expires_at)
            VALUES (%s, %s, %s, %s, 'inbound', 'received', %s, %s, %s, %s, %s)
            ON CONFLICT (tenant_id, instance_id, provider_message_id) WHERE direction = 'inbound' DO NOTHING''',
            (new_id(), tenant, iid, data['message_id'], phone_hash,
             rt.seal({key: data[key] for key in ('phone', 'message', 'media', 'media_ref') if key in data}), created,
             created + timedelta(days=30), created + timedelta(days=90)))
    return True
