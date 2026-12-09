"""Testes do serviço Cotação de Seguros contra PostgreSQL real (o mesmo schema do portal).

Defina COTACAO_TEST_MIGRATION_DATABASE_URL com o papel dono de um banco DESCARTÁVEL local, por exemplo
postgresql://postgres:SENHA@127.0.0.1:55432/futuranext_test. O fixture aplica as migrações Alembic do
portal, ativa o papel cotacao_app com o comando real `app.db_admin setup-cotacao-role` e semeia a
empresa com a licença cotacao-seguros. Sem a variável, só os testes que não usam banco rodam.
"""
import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID, uuid4

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import dict_row

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))
PORTAL_BACKEND = ROOT.parent / 'backend'
APP_PASSWORD = 'cotacao-app-test-password-0123456789'
SERVICE_TOKEN = 'cotacao-service-token-for-tests-only-0123'
WEBHOOK_SECRET = 'whsec_cotacao-webhook-secret-for-tests'
INSTANCE = '11111111-2222-4333-8444-555555555555'
TABLES = ('quotation_template', 'inbound_events', 'bot_sessions', 'settings', 'faq_topics', 'attendance_modes', 'quotation_pdfs',
          'quotations', 'handoff_events', 'messages')

os.environ.setdefault('COTACAO_DOWNLOAD_DIR', str(ROOT / '.pytest_cache' / 'downloads'))
os.environ.pop('OPENAI_API_KEY', None)


def with_credentials(url: str, user: str, password: str) -> str:
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, f'{user}:{password}@{parts.hostname}:{parts.port or 5432}', parts.path, '', ''))


def libpq(url: str) -> str:
    return 'postgresql://' + url.split('://', 1)[1]


@dataclass
class Postgres:
    owner_url: str
    app_url: str
    tenant: UUID
    other: UUID

    def sql(self, query, params=(), *, fetch=True):
        with psycopg.connect(self.owner_url, autocommit=True, row_factory=dict_row) as conn:
            cursor = conn.execute(query, params)
            return cursor.fetchall() if fetch and cursor.description else None


@pytest.fixture(scope='session')
def pg() -> Postgres:
    url = os.environ.get('COTACAO_TEST_MIGRATION_DATABASE_URL')
    if not url:
        pytest.skip('Defina COTACAO_TEST_MIGRATION_DATABASE_URL para o PostgreSQL descartável.')
    owner_url = libpq(url)
    parts = urlsplit(owner_url)
    assert parts.hostname in {'localhost', '127.0.0.1', '::1', 'postgres'}, 'Somente banco local.'
    assert 'test' in parts.path, 'O nome do banco precisa conter "test".'
    with psycopg.connect(owner_url, autocommit=True) as conn:
        # O Supabase real fornece auth.users e os papéis da Data API; aqui são simulados.
        conn.execute('CREATE SCHEMA IF NOT EXISTS auth')
        conn.execute('''CREATE TABLE IF NOT EXISTS auth.users (
            id uuid PRIMARY KEY, email text NOT NULL UNIQUE, email_confirmed_at timestamptz,
            encrypted_password text, invited_at timestamptz, last_sign_in_at timestamptz, raw_app_meta_data jsonb)''')
        conn.execute('''DO $$ BEGIN
            IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'fn_app') THEN
                CREATE ROLE fn_app LOGIN PASSWORD 'fn-app-test-password-0123456789'; END IF;
            IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'anon') THEN CREATE ROLE anon NOLOGIN; END IF;
            IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'authenticated') THEN CREATE ROLE authenticated NOLOGIN; END IF;
            IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'service_role') THEN CREATE ROLE service_role NOLOGIN; END IF;
        END $$''')
    env = {**os.environ, 'FN_MIGRATION_DATABASE_URL': owner_url, 'COTACAO_DB_PASSWORD': APP_PASSWORD}
    subprocess.run([sys.executable, '-m', 'alembic', 'upgrade', 'head'], cwd=PORTAL_BACKEND, env=env, check=True,
                   capture_output=True, timeout=120)
    subprocess.run([sys.executable, '-m', 'app.db_admin', 'setup-cotacao-role'], cwd=PORTAL_BACKEND, env=env,
                   check=True, capture_output=True, timeout=60)
    suffix = uuid4().hex[:10]
    with psycopg.connect(owner_url, autocommit=True, row_factory=dict_row) as conn:
        tenants = [conn.execute('INSERT INTO futuranext.organizations (slug, name) VALUES (%s, %s) RETURNING id',
                                (f'cs-{name}-{suffix}', f'Empresa {name}')).fetchone()['id'] for name in ('a', 'b')]
        product = conn.execute("SELECT id FROM futuranext.products WHERE slug = 'cotacao-seguros'").fetchone()['id']
        conn.execute('INSERT INTO futuranext.tenant_products (tenant_id, product_id) VALUES (%s, %s)',
                     (tenants[0], product))
    return Postgres(owner_url, with_credentials(owner_url, 'cotacao_app', APP_PASSWORD), tenants[0], tenants[1])


class FakeWhatsApp:
    """Simula a API do WhatsApp FuturaNext (instâncias, envio, PDF e etiquetas)."""

    def __init__(self):
        self.sent, self.documents = [], []
        self.labels = [{'id': '7', 'name': 'Orçamento enviado', 'color': 2}, {'id': '9', 'name': 'VIP', 'color': 5}]
        self.chat_labels: dict[str, list[str]] = {}
        self.fail_with: str | None = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.headers['authorization'] == 'Bearer wp_test-key'
        body = json.loads(request.content) if request.content else {}
        path = request.url.path
        if self.fail_with and request.method == 'POST' and path.startswith('/api/v1/messages'):
            return httpx.Response(409, json={'error': {'code': self.fail_with, 'message': 'x'}})
        if path == '/api/v1/instances':
            return httpx.Response(200, json={'items': [{'id': INSTANCE}]})
        if path == '/api/v1/messages/send':
            assert body['instance_id'] == INSTANCE and len(body['message']) <= 4096
            self.sent.append((body['phone'], body['message']))
            return httpx.Response(202, json={'id': str(uuid4()), 'status': 'queued'})
        if path == '/api/v1/messages/send-document':
            self.documents.append((body['phone'], body['file_name'], body['caption']))
            return httpx.Response(202, json={'id': str(uuid4()), 'status': 'queued'})
        if path == '/api/v1/labels':
            return httpx.Response(200, json={'items': self.labels})
        if path == '/api/v1/labels/lookup':
            return httpx.Response(200, json={'items': {phone: self.chat_labels.get(phone, []) for phone in body['phones']}})
        return httpx.Response(404, json={'error': {'code': 'NOT_FOUND', 'message': 'x'}})


@pytest.fixture
def settings(pg, monkeypatch):
    monkeypatch.setenv('COTACAO_DATABASE_URL', pg.app_url)
    monkeypatch.setenv('COTACAO_TENANT_ID', str(pg.tenant))
    monkeypatch.setenv('COTACAO_SERVICE_TOKEN', SERVICE_TOKEN)
    monkeypatch.setenv('COTACAO_WHATSAPP_API_KEY', 'wp_test-key')
    monkeypatch.setenv('COTACAO_WHATSAPP_WEBHOOK_SECRET', WEBHOOK_SECRET)
    from app.settings import Settings
    pg.sql('TRUNCATE ' + ', '.join(f'cotacao.{table}' for table in TABLES), fetch=False)
    return Settings()


@pytest.fixture
def whatsapp():
    return FakeWhatsApp()


@pytest.fixture
def client(settings, whatsapp):
    from app.service import create_app
    from app.whatsapp import WhatsAppClient
    app = create_app(settings, whatsapp=WhatsAppClient('http://whatsapp', 'wp_test-key',
                                                       transport=httpx.MockTransport(whatsapp)))
    with TestClient(app) as value:
        value.headers.update({'Authorization': f'Bearer {SERVICE_TOKEN}', 'X-Actor-Id': str(uuid4()),
                              'X-Actor-Email': 'agente@example.test', 'X-Actor-Role': 'agent'})
        value.base = f'/service/v1/tenants/{settings.tenant_id}/cotacao'
        value.store = app.state.store
        yield value


@pytest.fixture
def bot(client, whatsapp):
    from app.whatsapp import WhatsAppClient
    from app.worker import Bot
    instance = Bot(client.store, WhatsAppClient('http://whatsapp', 'wp_test-key', transport=httpx.MockTransport(whatsapp)))
    instance.flow.conversations.clear()
    # O bot atende o dia todo nos testes (o padrão atende só à noite e no almoço).
    client.store.save_setting('bot_schedule', {'enabled': True, 'timezone': 'America/Sao_Paulo', 'slots': [
        {'id': 'dia', 'active': True, 'days': [0, 1, 2, 3, 4, 5, 6], 'start': '00:00', 'end': '23:59'}]},
        user_email='teste')
    return instance
