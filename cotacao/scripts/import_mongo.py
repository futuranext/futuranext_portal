"""Importa os dados do MongoDB da Equinos (RPA_Cotacao_de_Seguro) para o schema cotacao.

Somente leitura no MongoDB. Pode ser repetido: mensagens, eventos e cotações usam o _id do MongoDB
(legacy_id) e não duplicam; FAQ, configurações e modos de atendimento são atualizados com os
valores do MongoDB (fonte oficial até a virada). A coleção agents não é importada: os agentes
passam a ser usuários da empresa no portal FuturaNext.

Uso (na pasta cotacao/, com as dependências do serviço e pymongo):
    MONGO_URI=... COTACAO_DATABASE_URL=... COTACAO_TENANT_ID=... python scripts/import_mongo.py --dry-run
    ... python scripts/import_mongo.py

Variáveis: MONGO_URI, MONGO_DB (padrão equinos_seguros), MONGO_PDF_COLLECTION (padrão pdfs),
COTACAO_DATABASE_URL (papel cotacao_app ou o dono das migrações) e COTACAO_TENANT_ID.
"""
import argparse
import base64
import binascii
import json
import os
import re
import sys
from collections import Counter
from datetime import datetime, timezone
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

PHONE = re.compile(r'[0-9]{8,15}')
QUOTE_ID = re.compile(r'[A-Za-z0-9_-]{1,80}')
SENDERS = {'user', 'bot', 'agent', 'human'}
HANDOFF_TYPES = {'bot', 'human', 'user'}
SETTINGS = {'bot_work_schedule': 'bot_schedule', 'swissre_rules': 'swissre_rules'}


def postgres_dsn(value: str) -> str:
    for prefix in ('postgresql+psycopg://', 'postgres://'):
        if value.startswith(prefix):
            return 'postgresql://' + value[len(prefix):]
    return value


def phone_of(value) -> str | None:
    phone = re.sub(r'\D', '', str(value or '').split('@')[0])
    return phone if PHONE.fullmatch(phone) else None


def utc(value) -> datetime | None:
    """O projeto antigo gravava datetime.utcnow() (sem fuso): trata horários sem fuso como UTC."""
    if not isinstance(value, datetime):
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def text(value, limit: int = 20000) -> str:
    return str(value or '')[:limit]


def plain(value):
    """Converte tipos BSON (ObjectId, datas) em JSON simples."""
    return json.loads(json.dumps(value, default=lambda item: item.isoformat() if isinstance(item, datetime)
                                 else str(item)))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--dry-run', action='store_true', help='Só lê e conta; não grava no PostgreSQL.')
    args = parser.parse_args()
    import pymongo

    tenant = UUID(os.environ['COTACAO_TENANT_ID'])
    mongo = pymongo.MongoClient(os.environ['MONGO_URI'], serverSelectionTimeoutMS=10000)
    source = mongo[os.environ.get('MONGO_DB') or 'equinos_seguros']
    pdf_collection = os.environ.get('MONGO_PDF_COLLECTION') or 'pdfs'
    counts, skipped = Counter(), Counter()

    rows = {'messages': [], 'handoff_events': [], 'quotations': [], 'quotation_pdfs': [], 'attendance_modes': [],
            'faq_topics': [], 'settings': []}
    for doc in source.messages.find():
        phone, sender = phone_of(doc.get('phone_number')), doc.get('sender')
        if not phone or sender not in SENDERS or not utc(doc.get('timestamp')):
            skipped['messages'] += 1
            continue
        rows['messages'].append((tenant, phone, sender, text(doc.get('message')), text(doc.get('message_type') or 'text', 40),
                                 doc.get('agent_email'), utc(doc['timestamp']), str(doc['_id'])))
    for doc in source.conversations.find():
        phone, kind = phone_of(doc.get('phone')), doc.get('message_type')
        if not phone or kind not in HANDOFF_TYPES or not utc(doc.get('timestamp')):
            skipped['conversations'] += 1  # documentos de cabeçalho antigos, sem evento de atendimento
            continue
        rows['handoff_events'].append((tenant, phone, text(doc.get('message')), text(doc.get('response')), kind,
                                       doc.get('agent_email'), doc.get('needs_human') is True, utc(doc['timestamp']),
                                       str(doc['_id'])))
    for doc in source.quotations.find():
        phone = phone_of(doc.get('phone'))
        number = str(doc.get('quotation_number') or doc.get('cotacao_id') or '') or None
        if not phone or (number and not QUOTE_ID.fullmatch(number)) or not doc.get('status'):
            skipped['quotations'] += 1
            continue
        client_data = doc.get('client_data') if isinstance(doc.get('client_data'), dict) else {}
        rows['quotations'].append((tenant, phone, number, Jsonb(plain(client_data)), text(doc.get('pdf_path'), 500) or None,
                                   text(doc['status'], 40), text(doc.get('completed_by'), 40) or None,
                                   doc.get('agent_email'), utc(doc.get('created_at')) or datetime.now(timezone.utc),
                                   utc(doc.get('completed_at')), str(doc['_id'])))
    for doc in source[pdf_collection].find():
        number = str(doc.get('cotacao_id') or '')
        try:
            content = base64.b64decode(doc.get('pdf_base64') or '', validate=True)
        except (binascii.Error, ValueError):
            content = b''
        if not QUOTE_ID.fullmatch(number) or not content.startswith(b'%PDF') or len(content) > 5 * 1024 * 1024:
            skipped['pdfs'] += 1
            continue
        filename = text(doc.get('filename') or f'Cotacao_{number}.pdf', 200)
        rows['quotation_pdfs'].append((tenant, number, filename, content))
    for doc in source.attendance_modes.find():
        phone, mode = phone_of(doc.get('_id')), doc.get('mode')
        if not phone or mode not in ('bot', 'human'):
            skipped['attendance_modes'] += 1
            continue
        rows['attendance_modes'].append((tenant, phone, mode, utc(doc.get('updated_at')) or datetime.now(timezone.utc),
                                         text(doc.get('updated_by'), 320) or None, text(doc.get('source'), 40) or None,
                                         text(doc.get('reason'), 80) or None))
    for doc in source.faq_topics.find():
        try:
            topic_id = int(doc['_id'])
        except (KeyError, TypeError, ValueError):
            skipped['faq_topics'] += 1
            continue
        keywords = [text(item, 200) for item in (doc.get('palavras_chave') or []) if str(item).strip()][:200]
        rows['faq_topics'].append((tenant, topic_id, text(doc.get('titulo'), 200) or f'Tema {topic_id}',
                                   text(doc.get('resumo'), 10000), keywords, doc.get('ativo', True) is not False,
                                   int(doc.get('ordem') or topic_id), utc(doc.get('updated_at')) or datetime.now(timezone.utc),
                                   text(doc.get('updated_by'), 320) or None))
    for collection, key in SETTINGS.items():
        doc = source[collection].find_one({'_id': 'active'})
        if doc:
            value = {k: v for k, v in doc.items() if k not in ('_id', 'updated_at', 'updated_by', 'created_at')}
            rows['settings'].append((tenant, key, Jsonb(plain(value)), text(doc.get('updated_by'), 320) or None))

    for table, items in rows.items():
        counts[table] = len(items)
    print(json.dumps({'lidos': counts, 'ignorados': skipped}, ensure_ascii=False))
    if args.dry_run:
        return 0

    with psycopg.connect(postgres_dsn(os.environ['COTACAO_DATABASE_URL']), connect_timeout=10) as conn:
        with conn.transaction():
            conn.execute("SELECT set_config('cotacao.tenant_id', %s, true), set_config('statement_timeout', '600000', true)",
                         (str(tenant),))
            with conn.cursor() as cursor:
                cursor.executemany('''
                    INSERT INTO cotacao.messages (tenant_id, phone, sender, message, message_type, agent_email,
                        created_at, legacy_id) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING''',
                    rows['messages'])
                cursor.executemany('''
                    INSERT INTO cotacao.handoff_events (tenant_id, phone, message, response, message_type, agent_email,
                        needs_human, created_at, legacy_id) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT DO NOTHING''', rows['handoff_events'])
                cursor.executemany('''
                    INSERT INTO cotacao.quotations (tenant_id, phone, cotacao_id, client_data, pdf_path, status,
                        completed_by, agent_email, created_at, completed_at, legacy_id)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING''', rows['quotations'])
                cursor.executemany('''
                    INSERT INTO cotacao.quotation_pdfs (tenant_id, cotacao_id, filename, content)
                    VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING''', rows['quotation_pdfs'])
                cursor.executemany('''
                    INSERT INTO cotacao.attendance_modes (tenant_id, phone, mode, updated_at, updated_by, source, reason)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (tenant_id, phone) DO UPDATE SET mode = EXCLUDED.mode, updated_at = EXCLUDED.updated_at,
                        updated_by = EXCLUDED.updated_by, source = EXCLUDED.source, reason = EXCLUDED.reason
                    WHERE cotacao.attendance_modes.updated_at < EXCLUDED.updated_at''', rows['attendance_modes'])
                cursor.executemany('''
                    INSERT INTO cotacao.faq_topics (tenant_id, id, titulo, resumo, palavras_chave, ativo, ordem,
                        updated_at, updated_by) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (tenant_id, id) DO UPDATE SET titulo = EXCLUDED.titulo, resumo = EXCLUDED.resumo,
                        palavras_chave = EXCLUDED.palavras_chave, ativo = EXCLUDED.ativo, ordem = EXCLUDED.ordem,
                        updated_at = EXCLUDED.updated_at, updated_by = EXCLUDED.updated_by''', rows['faq_topics'])
                cursor.executemany('''
                    INSERT INTO cotacao.settings (tenant_id, key, value, updated_by) VALUES (%s, %s, %s, %s)
                    ON CONFLICT (tenant_id, key) DO UPDATE SET value = EXCLUDED.value, updated_at = now(),
                        updated_by = EXCLUDED.updated_by''', rows['settings'])
            totals = conn.execute('''
                SELECT (SELECT count(*) FROM cotacao.messages) AS messages,
                       (SELECT count(*) FROM cotacao.handoff_events) AS handoff_events,
                       (SELECT count(*) FROM cotacao.quotations) AS quotations,
                       (SELECT count(*) FROM cotacao.quotation_pdfs) AS quotation_pdfs,
                       (SELECT count(*) FROM cotacao.attendance_modes) AS attendance_modes,
                       (SELECT count(*) FROM cotacao.faq_topics) AS faq_topics,
                       (SELECT count(*) FROM cotacao.settings) AS settings''').fetchone()
    print(json.dumps({'no_postgresql': dict(zip(rows, totals, strict=True))}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main())
