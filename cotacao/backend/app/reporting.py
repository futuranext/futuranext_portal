"""Indicadores e lista de conversas do portal (antes app/bot/portal_reporting.py sobre o MongoDB).

Mesma regra do original, com as somas por telefone feitas no PostgreSQL:
- mensagens reais (cotacao.messages) definem a lista, a última mensagem e a participação bot/humano;
- eventos de atendimento (cotacao.handoff_events) dizem se a conversa aguarda uma pessoa;
- o modo manual (cotacao.attendance_modes) prevalece sobre o histórico.
"""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

TZ_SP = ZoneInfo('America/Sao_Paulo')


def iso_sp(value: datetime | None) -> str | None:
    if not isinstance(value, datetime):
        return None
    value = value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value
    return value.astimezone(TZ_SP).isoformat()


def display_phone(phone: str) -> str:
    if phone.startswith('55') and len(phone) == 13:
        return f'+55 ({phone[2:4]}) {phone[4:9]}-{phone[9:]}'
    if phone.startswith('55') and len(phone) == 12:
        return f'+55 ({phone[2:4]}) {phone[4:8]}-{phone[8:]}'
    return phone


def _summary(phone: str) -> dict:
    return {
        'phone': phone, 'phone_display': display_phone(phone), 'name': '', 'last_message': '',
        'last_timestamp': None, 'message_count': 0, 'has_bot_response': False, 'has_human_response': False,
        'needs_human': False, 'quotation_completed': False, 'has_message_today': False, 'status': 'new',
        'attendance_mode': 'bot', '_mode_updated_at': None, '_mode_source': None, '_last_ts': None,
        '_last_pending': None, '_last_human': None,
    }


def _later(current, value):
    return value if value and (current is None or value > current) else current


def build_portal_reporting(store, now: datetime | None = None) -> dict:
    """Retorna {'stats': {...}, 'conversations': [...]} no mesmo formato do portal anterior."""
    now = (now or datetime.now(timezone.utc)).astimezone(TZ_SP)
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    rows = store.reporting_rows(midnight.astimezone(timezone.utc), (midnight + timedelta(days=1)).astimezone(timezone.utc))
    chats: dict[str, dict] = {}

    def get(phone):
        if not phone or len(phone) < 10:
            return None
        return chats.setdefault(phone, _summary(phone))

    last_text = {row['phone']: row['message'] for row in rows['last_messages']}
    for row in rows['messages']:
        c = get(row['phone'])
        if c is None:
            continue
        c['message_count'] = row['message_count']
        c['_last_ts'] = row['last_ts']
        c['last_timestamp'] = iso_sp(row['last_ts'])
        c['last_message'] = str(last_text.get(row['phone']) or '')
        c['has_message_today'] = bool(row['today'])
        c['has_bot_response'] = bool(row['has_bot'])
        c['has_human_response'] = bool(row['has_human'])
        c['_last_human'] = row['last_human']

    last_event = {row['phone']: row for row in rows['last_events']}
    for row in rows['events']:
        c = get(row['phone'])
        if c is None:
            continue
        c['has_bot_response'] |= bool(row['has_bot'])
        c['has_human_response'] |= bool(row['has_human'])
        c['_last_human'] = _later(c['_last_human'], row['last_human'])
        c['_last_pending'] = _later(c['_last_pending'], row['last_pending'])
        c['has_message_today'] |= bool(row['today'])
        if row['last_ts'] and (c['_last_ts'] is None or row['last_ts'] > c['_last_ts']):
            c['_last_ts'] = row['last_ts']
            c['last_timestamp'] = iso_sp(row['last_ts'])
            c['last_message'] = str((last_event.get(row['phone']) or {}).get('text') or '')

    for row in sorted(rows['names'], key=lambda item: item['priority']):
        c = get(row['phone'])
        if c is not None and not c['name'] and row['name']:
            c['name'] = str(row['name'])[:200]

    totals = {'completed': 0, 'bot': 0, 'human': 0, 'failed': 0}
    for row in rows['quotes']:
        c = get(row['phone'])
        if row['status'] == 'completed':
            totals['completed'] += 1
            if c:
                c['quotation_completed'] = True
            if row['completed_by'] in ('bot', 'human'):
                totals[row['completed_by']] += 1
        elif row['status'] == 'failed':
            totals['failed'] += 1

    for row in rows['modes']:
        c = get(row['phone'])
        if c is not None:
            c['attendance_mode'] = 'human' if row['mode'] == 'human' else 'bot'
            c['_mode_updated_at'] = row['updated_at']
            c['_mode_source'] = row['source']

    out = []
    for c in chats.values():
        pending, human = c['_last_pending'], c['_last_human']
        # Pendente quando a última transferência é posterior à última resposta humana.
        c['needs_human'] = bool(pending and (not human or pending > human))
        if c['attendance_mode'] == 'human':
            mode_at = c['_mode_updated_at']
            # Pausado pelo próprio cliente no WhatsApp: segue aguardando até um agente responder.
            c['needs_human'] = bool(c['_mode_source'] == 'whatsapp' and (not human or (mode_at and human < mode_at)))
        elif c['_mode_updated_at'] and pending and c['_mode_updated_at'] >= pending:
            c['needs_human'] = False  # devolvido ao bot: esperas anteriores deixam de valer
        c['status'] = ('human' if c['attendance_mode'] == 'human' else 'waiting' if c['needs_human'] else
                       'human' if c['has_human_response'] else 'bot' if c['has_bot_response'] else 'new')
        for key in ('_last_ts', '_last_pending', '_last_human', '_mode_updated_at', '_mode_source'):
            c.pop(key, None)
        out.append(c)

    out.sort(key=lambda c: c['last_timestamp'] or '', reverse=True)
    stats = {
        'total_clients': len(out),
        'bot_handled': sum(1 for c in out if c['has_bot_response']),
        'human_handled': sum(1 for c in out if c['has_human_response']),
        'human_needed': sum(1 for c in out if c['needs_human']),
        'quotations_completed': totals['completed'],
        'quotations_by_bot': totals['bot'],
        'quotations_by_human': totals['human'],
        'quotations_failed': totals['failed'],
        'today_conversations': sum(1 for c in out if c['has_message_today']),
    }
    return {'stats': stats, 'conversations': out}
