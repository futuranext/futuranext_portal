"""Cliente do WhatsApp FuturaNext (serviço whatsapp/), usado como qualquer bot de cliente.

O bot recebe mensagens pelo webhook assinado (`message.received`) e envia pela API com a chave
`wp_...` da própria empresa. Etiquetas do WhatsApp Business vêm de /api/v1/labels.
"""
import base64
import logging
import threading
import time
import uuid

import httpx

logger = logging.getLogger(__name__)
MAX_TEXT = 4096
SENT_STATES = ('sent', 'delivered', 'read')
FAILED_STATES = ('failed', 'cancelled', 'unknown')
LOOKUP_BATCH = 200


class WhatsAppError(Exception):
    def __init__(self, code: str, status: int | None = None):
        self.code, self.status = code, status
        super().__init__(code)


def split_text(message: str, limit: int = MAX_TEXT) -> list[str]:
    """Divide mensagens longas em parágrafos, respeitando o limite do serviço."""
    text = str(message or '').strip()
    parts = []
    while len(text) > limit:
        cut = max(text.rfind('\n\n', 0, limit), text.rfind('\n', 0, limit), text.rfind(' ', 0, limit))
        cut = cut if cut > limit // 2 else limit
        parts.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    return [*parts, text] if text else parts


class WhatsAppClient:
    def __init__(self, base_url: str, api_key: str, *, transport: httpx.BaseTransport | None = None):
        self.configured = bool(api_key)
        self.http = httpx.Client(base_url=base_url, timeout=20, follow_redirects=False, trust_env=False,
                                 headers={'Authorization': f'Bearer {api_key}'}, transport=transport)
        self._lock = threading.Lock()
        self._instance: str | None = None
        self._labels: tuple[float, list[dict]] = (0.0, [])
        self._lookup: dict[str, tuple[float, list[str]]] = {}

    def close(self) -> None:
        self.http.close()

    def _call(self, method: str, path: str, body: dict | None = None) -> dict:
        if not self.configured:
            raise WhatsAppError('WHATSAPP_NOT_CONFIGURED')
        try:
            response = self.http.request(method, path, json=body)
        except httpx.HTTPError:
            raise WhatsAppError('WHATSAPP_UNAVAILABLE') from None
        if response.status_code >= 400:
            try:
                code = response.json()['error']['code']
            except (ValueError, KeyError, TypeError):
                code = f'HTTP_{response.status_code}'
            raise WhatsAppError(str(code)[:80], response.status_code)
        try:
            return response.json()
        except ValueError:
            raise WhatsAppError('WHATSAPP_INVALID_RESPONSE') from None

    def instance_id(self) -> str:
        """Instância liberada para a chave (o portal emite uma chave por número)."""
        with self._lock:
            if not self._instance:
                items = self._call('GET', '/api/v1/instances').get('items') or []
                if not items:
                    raise WhatsAppError('INSTANCE_REQUIRED')
                self._instance = str(items[0]['id'])
            return self._instance

    def send_text(self, phone: str, message: str, *, key: str | None = None) -> list[str]:
        ids = []
        for index, part in enumerate(split_text(message)):
            data = self._call('POST', '/api/v1/messages/send', {
                'instance_id': self.instance_id(), 'phone': phone, 'message': part,
                'idempotency_key': f'{key}:{index}' if key else uuid.uuid4().hex})
            ids.append(str(data.get('id')))
        return ids

    def send_document(self, phone: str, file_name: str, content: bytes, caption: str = '', *,
                      key: str | None = None) -> str:
        data = self._call('POST', '/api/v1/messages/send-document', {
            'instance_id': self.instance_id(), 'phone': phone, 'file_name': file_name,
            'mimetype': 'application/pdf', 'base64': base64.b64encode(content).decode('ascii'),
            'caption': caption[:1024], 'idempotency_key': key or uuid.uuid4().hex})
        return str(data.get('id'))

    def wait_sent(self, message_id: str, timeout: float = 120.0, interval: float = 2.0) -> bool | None:
        """Espera a fila do serviço enviar a mensagem ao WhatsApp, para manter a ordem das mensagens.

        True: enviada; False: falhou; None: sem confirmação (tempo esgotado ou consulta recusada).
        """
        deadline = time.monotonic() + timeout
        while True:
            try:
                status = self._call('GET', f'/api/v1/messages/{message_id}').get('status')
            except WhatsAppError as error:
                logger.warning('Situação do envio indisponível (%s); aguardando sem confirmação', error.code)
                time.sleep(max(0.0, min(15.0, deadline - time.monotonic())))
                return None
            if status in SENT_STATES:
                return True
            if status in FAILED_STATES:
                return False
            if time.monotonic() >= deadline:
                return None
            time.sleep(interval)

    def labels(self, max_age: float = 60) -> list[dict]:
        cached_at, items = self._labels
        if time.monotonic() - cached_at < max_age:
            return items
        items = self._call('GET', '/api/v1/labels', None).get('items') or []
        items = [{'id': item['id'], 'name': item['name'], 'color': item.get('color', 0)} for item in items]
        self._labels = (time.monotonic(), items)
        return items

    def phone_labels(self, phones: list[str], max_age: float = 30) -> dict[str, list[str]]:
        now, result, missing = time.monotonic(), {}, []
        for phone in dict.fromkeys(phones):
            cached = self._lookup.get(phone)
            if cached and now - cached[0] < max_age:
                result[phone] = cached[1]
            else:
                missing.append(phone)
        for start in range(0, len(missing), LOOKUP_BATCH):
            chunk = missing[start:start + LOOKUP_BATCH]
            items = self._call('POST', '/api/v1/labels/lookup',
                               {'instance_id': self.instance_id(), 'phones': chunk}).get('items') or {}
            for phone in chunk:
                result[phone] = list(items.get(phone) or [])
                self._lookup[phone] = (now, result[phone])
        return result


class GuardedSender:
    """Envio feito pelo bot: só envia se a conversa continua com o bot e registra o que foi enviado.

    O portal usa o WhatsAppClient diretamente para as mensagens dos agentes.
    """

    def __init__(self, store, client: WhatsAppClient):
        self.store, self.client = store, client

    def _allowed(self, phone: str) -> bool:
        try:
            if self.store.get_mode(phone) == 'human':
                logger.info('Envio automático bloqueado (modo humano)')
                return False
            return True
        except Exception:
            logger.exception('Envio automático bloqueado: modo de atendimento indisponível')
            return False

    def send_message(self, phone: str, message: str):
        if not message or not self._allowed(phone):
            return False
        try:
            self.client.send_text(phone, message)
        except WhatsAppError as error:
            logger.warning('Mensagem do bot não aceita pelo WhatsApp: %s', error.code)
            return False
        self.store.add_message(phone, 'bot', message)
        return {'sent': True}

    def send_document(self, phone: str, file_path: str, caption: str = ''):
        if not self._allowed(phone):
            return False
        try:
            with open(file_path, 'rb') as handle:
                content = handle.read()
            name = file_path.replace('\\', '/').rsplit('/', 1)[-1]
            message_id = self.client.send_document(phone, name, content, caption)
        except (OSError, WhatsAppError) as error:
            logger.warning('PDF não aceito pelo WhatsApp: %s', getattr(error, 'code', type(error).__name__))
            return False
        self.store.add_message(phone, 'bot', caption or name, message_type='document')
        return {'sent': True, 'messageId': message_id}

    def wait_sent(self, message_id: str, timeout: float = 120.0) -> bool | None:
        try:
            return self.client.wait_sent(message_id, timeout)
        except Exception:
            logger.exception('Falha ao consultar a situação do envio')
            return None
