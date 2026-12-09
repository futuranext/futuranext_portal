"""Persistência no PostgreSQL da FuturaNext (schema cotacao), no lugar das coleções do MongoDB.

Um único `store` por processo, configurado na inicialização da API ou do worker. Os módulos do bot
usam as funções daqui em vez de abrir conexões próprias.
"""
import copy
import json
from datetime import datetime, timezone
from enum import Enum
from typing import Any

from psycopg.types.json import Jsonb

from .bot.defaults import DEFAULT_SCHEDULE, default_swissre_rules
from .bot.quote_template import DEFAULT_DELIVERY
from .database import Database

SETTING_DEFAULTS = {'bot_schedule': lambda: copy.deepcopy(DEFAULT_SCHEDULE), 'swissre_rules': default_swissre_rules,
                    'quotation_delivery': lambda: dict(DEFAULT_DELIVERY)}
MEDIA_PLACEHOLDER = '[Mídia recebida; download não disponível no MVP]'


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _clean(value):
    """Remove metadados internos dos documentos JSON (o portal antigo devolvia sem eles)."""
    return {key: item for key, item in value.items() if key not in ('_id', 'updated_at', 'updated_by', 'created_at')}


# --- Sessão do bot: estado de conversation_flow serializado em JSON -------------------------------

def encode_session(value):
    from .bot.conversation_flow import ConversationState
    if isinstance(value, ConversationState):
        return {'__state__': value.value}
    if isinstance(value, datetime):
        return {'__datetime__': value.isoformat()}
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, dict):
        return {str(key): encode_session(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [encode_session(item) for item in value]
    return value


def decode_session(value):
    from .bot.conversation_flow import ConversationState
    if isinstance(value, dict):
        if set(value) == {'__state__'}:
            try:
                return ConversationState(value['__state__'])
            except ValueError:
                return ConversationState.INITIAL
        if set(value) == {'__datetime__'}:
            return datetime.fromisoformat(value['__datetime__'])
        return {key: decode_session(item) for key, item in value.items()}
    if isinstance(value, list):
        return [decode_session(item) for item in value]
    return value


class Store:
    def __init__(self, database: Database):
        self.db = database

    @property
    def tenant(self):
        return self.db.tenant_id

    def licensed(self) -> bool:
        with self.db.tx() as conn:
            return bool(conn.execute('SELECT cotacao.tenant_licensed(%s) AS ok', (self.tenant,)).fetchone()['ok'])

    # --- Mensagens e eventos de atendimento --------------------------------------------------------

    def add_message(self, phone: str, sender: str, message: str, *, message_type: str = 'text',
                    agent_email: str | None = None) -> None:
        with self.db.tx() as conn:
            conn.execute('''
                INSERT INTO cotacao.messages (tenant_id, phone, sender, message, message_type, agent_email)
                VALUES (%s, %s, %s, %s, %s, %s)''',
                (self.tenant, phone, sender, str(message or '')[:20000], message_type, agent_email))

    def add_handoff(self, phone: str, *, message: str = '', response: str = '', message_type: str = 'bot',
                    agent_email: str | None = None, needs_human: bool = False) -> None:
        with self.db.tx() as conn:
            conn.execute('''
                INSERT INTO cotacao.handoff_events (tenant_id, phone, message, response, message_type,
                    agent_email, needs_human) VALUES (%s, %s, %s, %s, %s, %s, %s)''',
                (self.tenant, phone, str(message or '')[:20000], str(response or '')[:20000], message_type,
                 agent_email, needs_human))

    def messages(self, phone: str) -> list[dict]:
        with self.db.tx() as conn:
            return conn.execute('''
                SELECT sender, message, message_type, created_at FROM cotacao.messages
                WHERE tenant_id = %s AND phone = %s ORDER BY created_at, id''', (self.tenant, phone)).fetchall()

    # --- Modo de atendimento ----------------------------------------------------------------------

    def get_mode(self, phone: str) -> str:
        with self.db.tx() as conn:
            row = conn.execute('SELECT mode FROM cotacao.attendance_modes WHERE tenant_id = %s AND phone = %s',
                               (self.tenant, phone)).fetchone()
        return 'human' if row and row['mode'] == 'human' else 'bot'

    def set_mode(self, phone: str, mode: str, *, updated_by: str | None, source: str | None = None,
                 reason: str | None = None) -> datetime:
        with self.db.tx() as conn:
            row = conn.execute('''
                INSERT INTO cotacao.attendance_modes (tenant_id, phone, mode, updated_at, updated_by, source, reason)
                VALUES (%s, %s, %s, now(), %s, %s, %s)
                ON CONFLICT (tenant_id, phone) DO UPDATE SET mode = EXCLUDED.mode, updated_at = EXCLUDED.updated_at,
                    updated_by = EXCLUDED.updated_by, source = EXCLUDED.source, reason = EXCLUDED.reason
                RETURNING updated_at''', (self.tenant, phone, mode, updated_by, source, reason)).fetchone()
        return row['updated_at']

    # --- Cotações e PDFs --------------------------------------------------------------------------

    def add_quotation(self, phone: str, client_data: dict, *, pdf_path: str | None, status: str,
                      completed_by: str | None, agent_email: str | None = None,
                      cotacao_id: str | None = None) -> None:
        done = utcnow() if status == 'completed' else None
        with self.db.tx() as conn:
            conn.execute('''
                INSERT INTO cotacao.quotations (tenant_id, phone, cotacao_id, client_data, pdf_path, status,
                    completed_by, agent_email, completed_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)''',
                (self.tenant, phone, str(cotacao_id) if cotacao_id else None,
                 Jsonb(json.loads(json.dumps(client_data or {}, default=str))), pdf_path, status, completed_by,
                 agent_email, done))

    def quotations(self, limit: int = 1000) -> list[dict]:
        with self.db.tx() as conn:
            return conn.execute('''
                SELECT phone, cotacao_id, client_data, status, completed_by, agent_email, created_at
                FROM cotacao.quotations WHERE tenant_id = %s ORDER BY created_at DESC LIMIT %s''',
                (self.tenant, limit)).fetchall()

    def phone_quotations(self, phone: str) -> list[dict]:
        with self.db.tx() as conn:
            return conn.execute('''
                SELECT cotacao_id, pdf_path, client_data, created_at FROM cotacao.quotations
                WHERE tenant_id = %s AND phone = %s ORDER BY created_at''', (self.tenant, phone)).fetchall()

    def save_pdf(self, cotacao_id: str, filename: str, content: bytes) -> str:
        with self.db.tx() as conn:
            conn.execute('''
                INSERT INTO cotacao.quotation_pdfs (tenant_id, cotacao_id, filename, content)
                VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING''', (self.tenant, cotacao_id, filename, content))
        return cotacao_id

    def pdf(self, cotacao_id: str) -> dict | None:
        with self.db.tx() as conn:
            return conn.execute('SELECT filename, content FROM cotacao.quotation_pdfs WHERE tenant_id = %s '
                                'AND cotacao_id = %s', (self.tenant, cotacao_id)).fetchone()

    def pdf_names(self, ids: list[str]) -> dict[str, str]:
        if not ids:
            return {}
        with self.db.tx() as conn:
            rows = conn.execute('SELECT cotacao_id, filename FROM cotacao.quotation_pdfs WHERE tenant_id = %s '
                                'AND cotacao_id = ANY(%s)', (self.tenant, list(ids))).fetchall()
        return {row['cotacao_id']: row['filename'] for row in rows}

    # --- FAQ ----------------------------------------------------------------------------------------

    def faq_topics(self, include_inactive: bool = False) -> list[dict]:
        with self.db.tx() as conn:
            rows = conn.execute('''
                SELECT id, titulo, resumo, palavras_chave, ativo, ordem, created_at, updated_at, updated_by
                FROM cotacao.faq_topics WHERE tenant_id = %s AND (%s OR ativo) ORDER BY ordem, id''',
                (self.tenant, include_inactive)).fetchall()
        return [{**row, '_id': row['id']} for row in rows]

    def faq_topic(self, topic_id: int) -> dict | None:
        with self.db.tx() as conn:
            row = conn.execute('''
                SELECT id, titulo, resumo, palavras_chave, ativo, ordem, created_at, updated_at, updated_by
                FROM cotacao.faq_topics WHERE tenant_id = %s AND id = %s''', (self.tenant, topic_id)).fetchone()
        return {**row, '_id': row['id']} if row else None

    def save_faq_topic(self, topic: dict, *, user_email: str | None, create: bool) -> dict | None:
        with self.db.tx() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(hashtext('cotacao.faq:' || %s))", (str(self.tenant),))
            topic_id = topic.get('id')
            if create and not topic_id:
                topic_id = conn.execute('SELECT coalesce(max(id), 0) + 1 AS next FROM cotacao.faq_topics '
                                        'WHERE tenant_id = %s', (self.tenant,)).fetchone()['next']
            values = (topic['titulo'], topic['resumo'], topic['palavras_chave'], topic['ativo'],
                      topic.get('ordem') or topic_id, user_email)
            if create:
                row = conn.execute('''
                    INSERT INTO cotacao.faq_topics (tenant_id, id, titulo, resumo, palavras_chave, ativo, ordem,
                        updated_by) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING id''',
                    (self.tenant, topic_id, *values)).fetchone()
            else:
                row = conn.execute('''
                    UPDATE cotacao.faq_topics SET titulo = %s, resumo = %s, palavras_chave = %s, ativo = %s,
                        ordem = %s, updated_by = %s, updated_at = now()
                    WHERE tenant_id = %s AND id = %s RETURNING id''', (*values, self.tenant, topic_id)).fetchone()
        return self.faq_topic(row['id']) if row else None

    def deactivate_faq_topic(self, topic_id: int, *, user_email: str | None) -> bool:
        with self.db.tx() as conn:
            result = conn.execute('UPDATE cotacao.faq_topics SET ativo = false, updated_at = now(), updated_by = %s '
                                  'WHERE tenant_id = %s AND id = %s', (user_email, self.tenant, topic_id))
        return bool(result.rowcount)

    # --- Configurações (horário do bot e regras SwissRe) ------------------------------------------

    def setting(self, key: str) -> dict:
        with self.db.tx() as conn:
            row = conn.execute('SELECT value FROM cotacao.settings WHERE tenant_id = %s AND key = %s',
                               (self.tenant, key)).fetchone()
            if row:
                return row['value']
            value = SETTING_DEFAULTS[key]()
            conn.execute('INSERT INTO cotacao.settings (tenant_id, key, value) VALUES (%s, %s, %s) '
                         'ON CONFLICT DO NOTHING', (self.tenant, key, Jsonb(value)))
            return value

    def save_setting(self, key: str, value: dict, *, user_email: str | None) -> None:
        with self.db.tx() as conn:
            conn.execute('''
                INSERT INTO cotacao.settings (tenant_id, key, value, updated_by) VALUES (%s, %s, %s, %s)
                ON CONFLICT (tenant_id, key) DO UPDATE SET value = EXCLUDED.value, updated_at = now(),
                    updated_by = EXCLUDED.updated_by''', (self.tenant, key, Jsonb(_clean(value)), user_email))

    # --- Template da cotação no modelo da corretora ---------------------------------------------

    def template(self, *, content: bool = True) -> dict | None:
        columns = 'filename, content, octet_length(content) AS size' if content else 'filename, octet_length(content) AS size'
        with self.db.tx() as conn:
            return conn.execute(f'SELECT {columns}, updated_at, updated_by FROM cotacao.quotation_template '
                                'WHERE tenant_id = %s', (self.tenant,)).fetchone()

    def save_template(self, filename: str, content: bytes, *, user_email: str | None) -> None:
        with self.db.tx() as conn:
            conn.execute('''
                INSERT INTO cotacao.quotation_template (tenant_id, filename, content, updated_by)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (tenant_id) DO UPDATE SET filename = EXCLUDED.filename, content = EXCLUDED.content,
                    updated_at = now(), updated_by = EXCLUDED.updated_by''', (self.tenant, filename, content, user_email))

    # --- Sessão do bot ----------------------------------------------------------------------------

    def load_session(self, phone: str) -> tuple[dict | None, datetime | None]:
        with self.db.tx() as conn:
            row = conn.execute('SELECT state, updated_at FROM cotacao.bot_sessions WHERE tenant_id = %s '
                               'AND phone = %s', (self.tenant, phone)).fetchone()
        if not row:
            return None, None
        return decode_session(row['state']), row['updated_at']

    def session_version(self, phone: str) -> datetime | None:
        with self.db.tx() as conn:
            row = conn.execute('SELECT updated_at FROM cotacao.bot_sessions WHERE tenant_id = %s AND phone = %s',
                               (self.tenant, phone)).fetchone()
        return row['updated_at'] if row else None

    def save_session(self, phone: str, state: dict) -> datetime:
        payload = json.loads(json.dumps(encode_session(state), default=str))
        with self.db.tx() as conn:
            row = conn.execute('''
                INSERT INTO cotacao.bot_sessions (tenant_id, phone, state, updated_at) VALUES (%s, %s, %s, now())
                ON CONFLICT (tenant_id, phone) DO UPDATE SET state = EXCLUDED.state, updated_at = EXCLUDED.updated_at
                RETURNING updated_at''', (self.tenant, phone, Jsonb(payload))).fetchone()
        return row['updated_at']

    def client_data(self, phone: str) -> dict | None:
        """Dados coletados pelo bot (sessão) ou, na falta deles, os da última cotação."""
        state, _ = self.load_session(phone)
        data = (state or {}).get('data') or {}
        if data:
            return data
        quotes = self.phone_quotations(phone)
        return (quotes[-1]['client_data'] or None) if quotes else None

    # --- Caixa de entrada do webhook --------------------------------------------------------------

    def enqueue_inbound(self, event_id, phone: str, message: str, provider_message_id: str | None) -> bool:
        with self.db.tx() as conn:
            result = conn.execute('''
                INSERT INTO cotacao.inbound_events (event_id, tenant_id, phone, message, provider_message_id)
                VALUES (%s, %s, %s, %s, %s) ON CONFLICT (event_id) DO NOTHING''',
                (event_id, self.tenant, phone, message[:4096], provider_message_id))
        return bool(result.rowcount)

    def claim_inbound(self, lease_seconds: int = 900) -> dict | None:
        with self.db.tx() as conn:
            return conn.execute('''
                UPDATE cotacao.inbound_events SET status = 'processing', attempts = attempts + 1,
                    lease_until = now() + make_interval(secs => %s)
                WHERE event_id = (
                    SELECT event_id FROM cotacao.inbound_events WHERE tenant_id = %s AND status = 'pending'
                    ORDER BY received_at LIMIT 1 FOR UPDATE SKIP LOCKED)
                RETURNING *''', (lease_seconds, self.tenant)).fetchone()

    def finish_inbound(self, event_id, status: str, error_code: str | None = None) -> None:
        with self.db.tx() as conn:
            conn.execute('''
                UPDATE cotacao.inbound_events SET status = %s, error_code = %s, processed_at = now(),
                    lease_until = NULL, message = NULL WHERE tenant_id = %s AND event_id = %s''',
                (status, error_code, self.tenant, event_id))

    def recover_inbound(self) -> None:
        """Processamento interrompido não é repetido: o bot pode já ter respondido ou cotado."""
        with self.db.tx() as conn:
            conn.execute('''
                UPDATE cotacao.inbound_events SET status = 'failed', error_code = 'WORKER_INTERRUPTED',
                    processed_at = now(), lease_until = NULL, message = NULL
                WHERE tenant_id = %s AND status = 'processing' AND lease_until < now()''', (self.tenant,))
            conn.execute('''
                DELETE FROM cotacao.inbound_events WHERE event_id IN (
                    SELECT event_id FROM cotacao.inbound_events WHERE tenant_id = %s AND status IN ('done', 'failed')
                      AND processed_at < now() - interval '7 days' LIMIT 1000)''', (self.tenant,))

    # --- Relatórios do portal ---------------------------------------------------------------------

    def reporting_rows(self, start, end) -> dict[str, Any]:
        params = {'tenant': self.tenant, 'start': start, 'end': end}
        with self.db.tx(timeout_ms=15000) as conn:
            messages = conn.execute('''
                SELECT phone, count(*) AS message_count, max(created_at) AS last_ts,
                       bool_or(sender = 'bot') AS has_bot, bool_or(sender IN ('agent', 'human')) AS has_human,
                       max(created_at) FILTER (WHERE sender IN ('agent', 'human')) AS last_human,
                       bool_or(created_at >= %(start)s AND created_at < %(end)s) AS today
                FROM cotacao.messages WHERE tenant_id = %(tenant)s GROUP BY phone''', params).fetchall()
            last_messages = conn.execute('''
                SELECT DISTINCT ON (phone) phone, message FROM cotacao.messages WHERE tenant_id = %(tenant)s
                ORDER BY phone, created_at DESC, id DESC''', params).fetchall()
            events = conn.execute('''
                SELECT phone, max(created_at) AS last_ts, bool_or(message_type = 'bot') AS has_bot,
                       bool_or(message_type = 'human') AS has_human,
                       max(created_at) FILTER (WHERE message_type = 'human') AS last_human,
                       max(created_at) FILTER (WHERE needs_human) AS last_pending,
                       bool_or(created_at >= %(start)s AND created_at < %(end)s) AS today
                FROM cotacao.handoff_events WHERE tenant_id = %(tenant)s GROUP BY phone''', params).fetchall()
            last_events = conn.execute('''
                SELECT DISTINCT ON (phone) phone, created_at, coalesce(nullif(response, ''), message) AS text
                FROM cotacao.handoff_events WHERE tenant_id = %(tenant)s
                ORDER BY phone, created_at DESC, id DESC''', params).fetchall()
            # Nome do solicitante: dados da sessão do bot e, na falta deles, os da última cotação.
            names = conn.execute('''
                SELECT phone, state #>> '{data,nome_solicitante}' AS name, 1 AS priority FROM cotacao.bot_sessions
                WHERE tenant_id = %(tenant)s
                UNION ALL
                (SELECT DISTINCT ON (phone) phone, client_data ->> 'nome_solicitante', 2 FROM cotacao.quotations
                 WHERE tenant_id = %(tenant)s ORDER BY phone, created_at DESC)''', params).fetchall()
            quotes = conn.execute('''
                SELECT phone, lower(status) AS status, lower(coalesce(completed_by, '')) AS completed_by
                FROM cotacao.quotations WHERE tenant_id = %(tenant)s''', params).fetchall()
            modes = conn.execute('''
                SELECT phone, mode, updated_at, source FROM cotacao.attendance_modes WHERE tenant_id = %(tenant)s''',
                params).fetchall()
        return {'messages': messages, 'last_messages': last_messages, 'events': events, 'last_events': last_events,
                'names': names, 'quotes': quotes, 'modes': modes}


store: Store | None = None


def configure(database: Database) -> Store:
    global store
    store = Store(database)
    return store


def current() -> Store:
    if store is None:
        raise RuntimeError('Store não configurado.')
    return store
