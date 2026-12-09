"""API interna da Cotação de Seguros e webhook do WhatsApp.

* /service/v1/tenants/{tenant}/cotacao/...: usada somente pela API do portal FuturaNext, que já
  autenticou o usuário (MFA), conferiu a licença `cotacao-seguros` e o perfil na empresa. O portal
  envia o token de serviço e a identidade do usuário (X-Actor-*). Não é publicada pelo proxy.
* /webhooks/whatsapp: eventos assinados (HMAC) do WhatsApp FuturaNext. Publicada pelo Caddy em
  /cotacao/webhooks/whatsapp. Só grava a mensagem na caixa de entrada; o worker responde.
"""
import hashlib
import hmac
import json
import logging
import re
import time
from contextlib import asynccontextmanager
from typing import Annotated, Any, Literal
from urllib.parse import unquote
from uuid import UUID

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from . import store as store_module
from .database import Database
from .reporting import build_portal_reporting, display_phone, iso_sp
from .settings import Settings
from .whatsapp import WhatsAppClient, WhatsAppError

logger = logging.getLogger('cotacao.service')
PHONE = re.compile(r'[0-9]{10,15}')
QUOTE_ID = re.compile(r'[A-Za-z0-9_-]{1,80}')
COMPLETED = re.compile(r'\bCota(?:ç|c)(?:ã|a)o\s*#\s*(\d{5,30})\s+conclu(?:í|i)da\s+com\s+sucesso\b', re.IGNORECASE)
SIGNATURE_TOLERANCE = 300
MODEL_SUFFIX = '_modelo'
TEMPLATE_UPLOAD_LIMIT = 10 * 1024 * 1024
COMPLETION_MESSAGE = """*Cotação finalizada por nosso especialista!*

Sua proposta personalizada foi processada e será enviada em breve.

Obrigado por escolher a Equinos Seguros! 🐴"""


class Actor(BaseModel):
    id: str
    email: str | None
    admin: bool


class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)


class ModeInput(Strict):
    mode: Literal['bot', 'human']


class SendInput(Strict):
    message: str = Field(min_length=1, max_length=4000)


class DeliveryInput(Strict):
    send_swissre_pdf: bool
    send_template: bool
    iof_percent: float = Field(ge=0, le=100)
    installments: int = Field(ge=1, le=24)


class TopicInput(BaseModel):
    model_config = ConfigDict(extra='ignore', str_strip_whitespace=True)
    titulo: str = Field(min_length=1, max_length=200)
    resumo: str = Field(default='', max_length=10000)
    palavras_chave: list[Annotated[str, Field(max_length=200)]] = Field(default_factory=list, max_length=200)
    ativo: bool = True
    ordem: int | None = Field(default=None, ge=0, le=100000)


def settings_of(request: Request) -> Settings:
    return request.app.state.settings


def get_store(request: Request) -> store_module.Store:
    return request.app.state.store


def actor(request: Request, tenant_id: UUID) -> Actor:
    settings = settings_of(request)
    supplied = request.headers.get('authorization', '')
    expected = f'Bearer {settings.service_token.get_secret_value()}'
    if not hmac.compare_digest(supplied.encode(), expected.encode()):
        raise HTTPException(401, 'Serviço não autorizado.')
    if tenant_id != settings.tenant_id:
        raise HTTPException(404, 'Ferramenta indisponível para esta empresa.')
    email = request.headers.get('x-actor-email', '').strip()[:320] or None
    return Actor(id=request.headers.get('x-actor-id', '')[:64] or 'portal', email=email,
                 admin=request.headers.get('x-actor-role') == 'admin')


Agent = Annotated[Actor, Depends(actor)]


def admin(user: Agent) -> Actor:
    if not user.admin:
        raise HTTPException(403, 'Somente administradores da empresa podem alterar esta configuração.')
    return user


Admin = Annotated[Actor, Depends(admin)]


def valid_phone(phone: str) -> str:
    if not PHONE.fullmatch(phone):
        raise HTTPException(422, 'Telefone deve conter de 10 a 15 dígitos.')
    return phone


router = APIRouter(prefix='/service/v1/tenants/{tenant_id}/cotacao', include_in_schema=False)


def label_map(request: Request, phones: list[str]) -> tuple[dict[str, list[dict]], bool]:
    """Etiquetas do WhatsApp Business por telefone. Indisponibilidade não impede a listagem."""
    client: WhatsAppClient = request.app.state.whatsapp
    if not client.configured or not phones:
        return {}, client.configured
    try:
        definitions = {item['id']: item for item in client.labels()}
        by_phone = client.phone_labels(phones)
    except WhatsAppError as error:
        logger.warning('Etiquetas indisponíveis: %s', error.code)
        return {}, False
    return {phone: [definitions.get(label, {'id': label, 'name': label, 'color': 0}) for label in labels]
            for phone, labels in by_phone.items()}, True


@router.get('/stats')
def stats(_user: Agent, request: Request):
    return build_portal_reporting(get_store(request))['stats']


@router.get('/conversations')
def conversations(_user: Agent, request: Request):
    items = build_portal_reporting(get_store(request))['conversations']
    labels, _ = label_map(request, [item['phone'] for item in items[:1000]])
    for item in items:
        item['labels'] = labels.get(item['phone'], [])
    return items


@router.get('/labels')
def labels(_user: Agent, request: Request):
    client: WhatsAppClient = request.app.state.whatsapp
    if not client.configured:
        return {'available': False, 'items': []}
    try:
        return {'available': True, 'items': client.labels()}
    except WhatsAppError as error:
        logger.warning('Etiquetas indisponíveis: %s', error.code)
        return {'available': False, 'items': []}


def conversation_files(store, phone: str, messages: list[dict]) -> list[dict]:
    ids = []
    for quote in store.phone_quotations(phone):
        cotacao_id = quote['cotacao_id']
        if not cotacao_id:
            match = re.search(r'Cotacao_([A-Za-z0-9_-]+)\.pdf', str(quote['pdf_path'] or ''))
            cotacao_id = match.group(1) if match else None
        if cotacao_id and cotacao_id not in ids:
            ids.append(cotacao_id)
    # PDFs antigos sem vínculo em quotations: só entram com a mensagem de conclusão enviada pelo bot.
    proven = {found for item in messages if item['sender'] == 'bot' for found in COMPLETED.findall(item['message'])}
    ids += sorted(proven - set(ids))
    # Cotação no modelo da corretora (template preenchido pelo bot) fica logo após o PDF da SwissRe.
    ids = [found for item in ids for found in (item, f'{item}{MODEL_SUFFIX}')]
    names = store.pdf_names(ids)
    return [{'filename': names[item], 'cotacao_id': item, 'mime_type': 'application/pdf',
             'url': f'/quotations/{item}/pdf'} for item in ids if item in names]


@router.get('/conversations/{phone}')
def conversation_detail(phone: str, _user: Agent, request: Request):
    store, phone = get_store(request), valid_phone(phone)
    messages = store.messages(phone)
    labels, available = label_map(request, [phone])
    return {
        'phone': phone,
        'phone_display': display_phone(phone),
        'attendance_mode': store.get_mode(phone),
        'messages': [{'sender': item['sender'], 'message': item['message'], 'timestamp': iso_sp(item['created_at']),
                      'message_type': item['message_type'], 'attachment': None} for item in messages],
        'client_data': store.client_data(phone),
        'files': conversation_files(store, phone, messages),
        'labels': labels.get(phone, []),
        'labels_available': available,
    }


@router.get('/conversations/{phone}/mode')
def get_mode(phone: str, _user: Agent, request: Request):
    phone = valid_phone(phone)
    return {'phone': phone, 'mode': get_store(request).get_mode(phone)}


def sync_flow_state(store, phone: str, mode: str) -> None:
    """Alinha a sessão salva do bot: assumir pausa o fluxo; devolver recomeça pelo menu inicial."""
    from .bot.conversation_flow import ConversationFlow, ConversationState
    flow = ConversationFlow()
    state, _ = store.load_session(phone)
    if state:
        flow.conversations[phone] = state
    if mode == 'human':
        flow.set_conversation_state(phone, ConversationState.ATENDENTE_ATIVO)
    elif phone in flow.conversations:
        flow.reset_conversation(phone)  # histórico e PDFs ficam intactos
    if phone in flow.conversations:
        store.save_session(phone, flow.conversations[phone])


@router.put('/conversations/{phone}/mode')
def set_mode(phone: str, body: ModeInput, user: Agent, request: Request):
    store, phone = get_store(request), valid_phone(phone)
    updated = store.set_mode(phone, body.mode, updated_by=user.email or user.id)
    try:
        sync_flow_state(store, phone, body.mode)
    except Exception:
        logger.exception('Não foi possível sincronizar o estado do bot')
    return {'success': True, 'phone': phone, 'mode': body.mode, 'updated_at': updated.isoformat()}


def deliver(request: Request, phone: str, message: str) -> None:
    client: WhatsAppClient = request.app.state.whatsapp
    try:
        client.send_text(phone, message)
    except WhatsAppError as error:
        messages = {
            'WHATSAPP_NOT_CONFIGURED': 'O WhatsApp da cotação ainda não foi configurado pela FuturaNext.',
            'NOT_CONNECTED': 'O WhatsApp da empresa está desconectado. Reconecte em Ferramentas › WhatsApp.',
            'OPTED_OUT': 'Este cliente pediu para não receber mensagens (respondeu SAIR, PARAR ou STOP).',
            'RATE_LIMIT': 'Muitos envios em pouco tempo. Aguarde alguns instantes.',
        }
        raise HTTPException(409 if error.code in messages else 503,
                            messages.get(error.code, 'O WhatsApp não aceitou a mensagem. Tente novamente.')) from None


@router.post('/conversations/{phone}/send')
def send_message(phone: str, body: SendInput, user: Agent, request: Request):
    store, phone = get_store(request), valid_phone(phone)
    deliver(request, phone, body.message)
    store.add_handoff(phone, response=body.message, message_type='human', agent_email=user.email)
    store.add_message(phone, 'agent', body.message, agent_email=user.email)
    return {'success': True, 'message': 'Mensagem enviada com sucesso'}


@router.post('/conversations/{phone}/complete')
def complete_quotation(phone: str, user: Agent, request: Request):
    store, phone = get_store(request), valid_phone(phone)
    data = store.client_data(phone)
    if not data:
        raise HTTPException(404, 'Cliente não encontrado')
    deliver(request, phone, COMPLETION_MESSAGE)
    store.add_quotation(phone, data, pdf_path='', status='completed', completed_by='human', agent_email=user.email)
    store.add_handoff(phone, response=COMPLETION_MESSAGE, message_type='human', agent_email=user.email)
    store.add_message(phone, 'agent', COMPLETION_MESSAGE, agent_email=user.email)
    return {'success': True, 'message': 'Cotação finalizada com sucesso'}


@router.get('/quotations')
def quotations(_user: Agent, request: Request):
    return [{
        'phone': item['phone'], 'phone_display': display_phone(item['phone']), 'cotacao_id': item['cotacao_id'],
        'status': item['status'], 'completed_by': item['completed_by'] or '', 'agent_email': item['agent_email'] or '',
        'created_at': iso_sp(item['created_at']), 'client_data': item['client_data'] or {},
    } for item in get_store(request).quotations()]


@router.get('/quotations/{cotacao_id}/pdf')
def quotation_pdf(cotacao_id: str, _user: Agent, request: Request):
    if not QUOTE_ID.fullmatch(cotacao_id):
        raise HTTPException(422, 'Identificador inválido')
    doc = get_store(request).pdf(cotacao_id)
    if not doc:
        raise HTTPException(404, 'PDF não encontrado')
    filename = re.sub(r'[^A-Za-z0-9_.-]', '_', doc['filename'])[:120] or f'Cotacao_{cotacao_id}.pdf'
    return Response(bytes(doc['content']), media_type='application/pdf',
                    headers={'Content-Disposition': f'inline; filename="{filename}"'})


def topic_public(topic: dict) -> dict:
    return {'_id': topic['id'], 'id': topic['id'], 'titulo': topic['titulo'], 'resumo': topic['resumo'],
            'palavras_chave': list(topic['palavras_chave'] or []), 'ativo': topic['ativo'], 'ordem': topic['ordem'],
            'updated_at': topic['updated_at'].isoformat() if topic.get('updated_at') else None,
            'updated_by': topic.get('updated_by')}


@router.get('/faq')
@router.get('/faq/topics')
def faq_topics(_user: Agent, request: Request):
    return [topic_public(item) for item in get_store(request).faq_topics(include_inactive=True)]


@router.post('/faq/topics')
def create_topic(body: TopicInput, user: Admin, request: Request):
    from .bot.faq_repository import create_faq_topic
    topic = create_faq_topic(body.model_dump(), user_email=user.email)
    return {'success': True, 'topic': topic_public(topic)}


@router.put('/faq/topics/{topic_id}')
def update_topic(topic_id: int, body: TopicInput, user: Admin, request: Request):
    from .bot.faq_repository import update_faq_topic
    topic = update_faq_topic(topic_id, body.model_dump(), user_email=user.email)
    if not topic:
        raise HTTPException(404, 'Tópico não encontrado')
    return {'success': True, 'topic': topic_public(topic)}


@router.delete('/faq/topics/{topic_id}')
def delete_topic(topic_id: int, user: Admin, request: Request):
    if not get_store(request).deactivate_faq_topic(topic_id, user_email=user.email):
        raise HTTPException(404, 'Tópico não encontrado')
    return {'success': True, 'message': 'Tópico inativado com sucesso'}


def json_object(value: Any) -> dict:
    if not isinstance(value, dict) or len(json.dumps(value, default=str)) > 900_000:
        raise HTTPException(422, 'Envie um objeto JSON de até 900 KB.')
    return value


@router.get('/bot/schedule')
def get_schedule(_user: Agent, request: Request):
    from .bot.bot_schedule_repository import get_bot_schedule
    return get_bot_schedule()


@router.put('/bot/schedule')
def put_schedule(body: dict, user: Admin, request: Request):
    from .bot.bot_schedule_repository import save_bot_schedule
    save_bot_schedule(json_object(body), user_email=user.email)
    return {'success': True, 'message': 'Horários do bot atualizados com sucesso'}


@router.get('/swissre/rules')
def get_rules(_user: Agent, request: Request):
    from .bot.swissre_rules_repository import get_active_rules
    return get_active_rules()


@router.put('/swissre/rules')
def put_rules(body: dict, user: Admin, request: Request):
    from .bot.swissre_rules_repository import save_active_rules
    save_active_rules(json_object(body), user_email=user.email)
    return {'success': True, 'message': 'Regras SwissRe atualizadas com sucesso'}


def delivery_public(store) -> dict:
    """Opções de envio da cotação, dados do template e marcadores disponíveis."""
    from .bot.quote_template import (
        DEFAULT_DELIVERY,
        FIELDS,
        TemplateError,
        normalize_delivery,
        template_tags,
    )
    try:
        options = normalize_delivery(store.setting('quotation_delivery'))
    except TemplateError:
        options = dict(DEFAULT_DELIVERY)
    template, info = store.template(), None
    if template:
        try:
            tags = template_tags(bytes(template['content']))
        except TemplateError:
            tags = []
        info = {'filename': template['filename'], 'size': template['size'], 'updated_at': iso_sp(template['updated_at']),
                'updated_by': template['updated_by'], 'tags': tags, 'unknown_tags': [tag for tag in tags if tag not in FIELDS]}
    return {**options, 'template': info,
            'fields': [{'name': name, 'description': text} for name, text in FIELDS.items()]}


@router.get('/delivery')
def get_delivery(_user: Agent, request: Request):
    return delivery_public(get_store(request))


@router.put('/delivery')
def put_delivery(body: DeliveryInput, user: Admin, request: Request):
    from .bot.quote_template import TemplateError, normalize_delivery
    store = get_store(request)
    try:
        options = normalize_delivery(body.model_dump())
    except TemplateError as error:
        raise HTTPException(422, str(error)) from None
    if options['send_template'] and not store.template(content=False):
        raise HTTPException(422, 'Envie o template antes de ativar a cotação no modelo da corretora.')
    store.save_setting('quotation_delivery', options, user_email=user.email)
    return delivery_public(store)


@router.get('/delivery/template')
def get_template(_user: Agent, request: Request):
    from .bot.quote_template import DOCX_MIME
    template = get_store(request).template()
    if not template:
        raise HTTPException(404, 'Nenhum template enviado.')
    return Response(bytes(template['content']), media_type=DOCX_MIME,
                    headers={'Content-Disposition': 'attachment; filename="modelo-cotacao.docx"'})


def template_filename(value: str) -> str:
    name = re.sub(r'[^\w\- ().,]', ' ', unquote(value or '').replace('\\', '/').rsplit('/', 1)[-1])
    name = ' '.join(name.split())
    if not name.lower().endswith('.docx'):
        raise HTTPException(422, 'Envie um arquivo Word (.docx).')
    return name[-200:]


@router.put('/delivery/template')
async def put_template(user: Admin, request: Request):
    from .bot.quote_template import TemplateError, template_tags
    filename = template_filename(request.headers.get('x-filename', ''))
    content = await request.body()
    if len(content) > TEMPLATE_UPLOAD_LIMIT:
        raise HTTPException(413, 'Envie um arquivo Word (.docx) de até 10 MB.')
    try:
        await run_in_threadpool(template_tags, content)
    except TemplateError as error:
        raise HTTPException(422, str(error)) from None
    store = get_store(request)
    await run_in_threadpool(store.save_template, filename, content, user_email=user.email)
    return await run_in_threadpool(delivery_public, store)


webhooks = APIRouter(include_in_schema=False)


def valid_signature(body: bytes, timestamp: str, signature: str, secret: str, now: int) -> bool:
    if not secret or not timestamp.isdigit() or abs(now - int(timestamp)) > SIGNATURE_TOLERANCE:
        return False
    expected = 'sha256=' + hmac.new(secret.encode(), timestamp.encode() + b'.' + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


@webhooks.post('/webhooks/whatsapp')
async def whatsapp_webhook(request: Request):
    settings: Settings = request.app.state.settings
    body = await request.body()
    if len(body) > 64 * 1024:
        raise HTTPException(413, 'Evento grande demais.')
    if not valid_signature(body, request.headers.get('x-timestamp', ''), request.headers.get('x-signature', ''),
                           settings.whatsapp_webhook_secret.get_secret_value(), int(time.time())):
        raise HTTPException(401, 'Webhook não autorizado.')
    try:
        event = json.loads(body)
        event_id = UUID(str(event['id']))
    except (ValueError, KeyError, TypeError):
        raise HTTPException(422, 'Evento inválido.') from None
    if event.get('type') != 'message.received':
        return {'status': 'ignored'}
    data = event.get('data') or {}
    phone, message = str(data.get('phone') or ''), str(data.get('message') or '').strip()
    if not PHONE.fullmatch(phone) or not message:
        # Sem telefone e texto (webhook cadastrado sem "incluir mensagem"): nada a responder.
        return {'status': 'ignored'}
    accepted = await run_in_threadpool(request.app.state.store.enqueue_inbound, event_id, phone, message,
                                       str(data.get('message_id') or '')[:200] or None)
    return {'status': 'accepted' if accepted else 'duplicate'}


def create_app(settings: Settings | None = None, *, whatsapp: WhatsAppClient | None = None,
               database: Database | None = None) -> FastAPI:
    config = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        db = database or Database(config.database_url.get_secret_value(), config.tenant_id, config.database_pool_size)
        db.open()
        app.state.store = store_module.configure(db)
        app.state.whatsapp = whatsapp or WhatsAppClient(config.whatsapp_api_url,
                                                        config.whatsapp_api_key.get_secret_value())
        try:
            yield
        finally:
            app.state.whatsapp.close()
            db.close()

    app = FastAPI(title='Cotação de Seguros', docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.settings = config

    @app.exception_handler(RequestValidationError)
    async def invalid(_request, _error):
        return JSONResponse({'detail': 'Confira os campos enviados.'}, 422)

    @app.middleware('http')
    async def headers(request: Request, call_next):
        try:
            response = await call_next(request)
        except Exception:
            logger.exception('Falha inesperada')
            response = JSONResponse({'detail': 'Serviço temporariamente indisponível.'}, 503)
        response.headers['Cache-Control'] = 'no-store'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        return response

    @app.get('/health/live')
    def live():
        return {'status': 'ok'}

    @app.get('/health/ready')
    def ready(request: Request):
        ok = request.app.state.store.db.ready()
        return JSONResponse({'status': 'ok' if ok else 'unavailable'}, 200 if ok else 503)

    app.include_router(router)
    app.include_router(webhooks)
    return app


def app_factory() -> FastAPI:
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s %(message)s')
    logging.getLogger('httpx').setLevel(logging.WARNING)
    return create_app()

