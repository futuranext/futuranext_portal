"""Contrato de provedor e adapter Evolution 2.3.7; sem credenciais nas respostas."""
import json
from abc import ABC, abstractmethod
from urllib.parse import quote

import httpx
from redis.exceptions import RedisError


class ProviderError(Exception):
    def __init__(self, code: str, uncertain: bool = False, retryable: bool = False):
        self.code, self.uncertain, self.retryable = code, uncertain, retryable
        super().__init__(code)


# Eventos assinados no webhook de cada instância. Ao mudar a lista, aumente WEBHOOK_EVENTS_VERSION:
# o worker reaplica a configuração nas instâncias já criadas.
WEBHOOK_EVENTS = ['QRCODE_UPDATED', 'CONNECTION_UPDATE', 'MESSAGES_UPSERT', 'MESSAGES_UPDATE',
                  'LABELS_EDIT', 'LABELS_ASSOCIATION']
WEBHOOK_EVENTS_VERSION = '2'


def webhook_config(url: str, secret: str) -> dict:
    return {'enabled': True, 'url': url, 'byEvents': False, 'base64': False,
            'headers': {'x-webhook-secret': secret}, 'events': list(WEBHOOK_EVENTS)}


class WhatsAppProvider(ABC):
    capabilities = {'qr', 'text', 'document', 'labels'}

    @abstractmethod
    async def create(self, reference: str, webhook_url: str, webhook_secret: str): ...
    @abstractmethod
    async def connect(self, reference: str): ...
    @abstractmethod
    async def connection(self, reference: str): ...
    @abstractmethod
    async def disconnect(self, reference: str): ...
    @abstractmethod
    async def delete(self, reference: str): ...
    @abstractmethod
    async def send_text(self, reference: str, phone: str, message: str): ...
    @abstractmethod
    async def send_document(self, reference: str, phone: str, document: dict, caption: str): ...
    @abstractmethod
    async def labels(self, reference: str) -> list[dict]: ...
    @abstractmethod
    async def configure_webhook(self, reference: str, webhook_url: str, webhook_secret: str): ...

    async def pn_for_lid(self, reference: str, lid: str) -> str | None:
        """Telefone de um LID, quando o gateway já conhece o vínculo."""
        return None


class EvolutionProvider(WhatsAppProvider):
    def __init__(self, http: httpx.AsyncClient, lid_store=None, lid_prefix: str = 'evolution'):
        self.http = http
        # Leitura (usuário ACL só com HGET) do armazenamento de chaves do Baileys no Redis da Evolution,
        # onde fica o mapeamento LID→telefone. A Evolution 2.3.7 não expõe esse mapeamento na API.
        self.lid_store, self.lid_prefix = lid_store, lid_prefix
        self.instance_ids: dict[str, str] = {}

    async def request(self, method: str, path: str, payload=None, sending=False):
        try:
            response = await self.http.request(method, path, json=payload)
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
            raise ProviderError('GATEWAY_UNAVAILABLE', retryable=True) from None
        except httpx.HTTPError:
            raise ProviderError('GATEWAY_TIMEOUT', uncertain=sending) from None
        if response.status_code >= 400:
            raise ProviderError(f'GATEWAY_HTTP_{response.status_code}',
                                uncertain=sending and response.status_code >= 500)
        try:
            return response.json()
        except ValueError:
            raise ProviderError('GATEWAY_INVALID_RESPONSE', uncertain=sending) from None

    @staticmethod
    def ref(reference: str) -> str:
        return quote(reference, safe='')

    async def create(self, reference, webhook_url, webhook_secret):
        return await self.request('POST', '/instance/create', {
            'instanceName': reference, 'integration': 'WHATSAPP-BAILEYS', 'qrcode': False,
            'groupsIgnore': True, 'readMessages': False, 'readStatus': False, 'syncFullHistory': False,
            'webhook': webhook_config(webhook_url, webhook_secret)})

    async def configure_webhook(self, reference, webhook_url, webhook_secret):
        return await self.request('POST', f'/webhook/set/{self.ref(reference)}',
                                  {'webhook': webhook_config(webhook_url, webhook_secret)})

    async def connect(self, reference):
        return await self.request('GET', f'/instance/connect/{self.ref(reference)}')

    async def connection(self, reference):
        data = await self.request('GET', f'/instance/connectionState/{self.ref(reference)}')
        return connection_state(data.get('instance', {}).get('state'))

    async def disconnect(self, reference):
        return await self.request('DELETE', f'/instance/logout/{self.ref(reference)}')

    async def delete(self, reference):
        try:
            return await self.request('DELETE', f'/instance/delete/{self.ref(reference)}')
        except ProviderError as exc:
            if exc.code != 'GATEWAY_HTTP_404':
                raise

    async def send_text(self, reference, phone, message):
        return await self.request('POST', f'/message/sendText/{self.ref(reference)}',
                                  {'number': phone, 'text': message, 'linkPreview': False}, sending=True)

    async def send_document(self, reference, phone, document, caption):
        # `media` em base64 (nunca URL): o gateway não busca endereços informados por clientes.
        return await self.request('POST', f'/message/sendMedia/{self.ref(reference)}', {
            'number': phone, 'mediatype': 'document', 'mimetype': document['mimetype'],
            'fileName': document['file_name'], 'media': document['base64'], 'caption': caption,
        }, sending=True)

    async def instance_uuid(self, reference):
        if reference not in self.instance_ids:
            data = await self.request('GET', f'/instance/fetchInstances?instanceName={self.ref(reference)}')
            for item in data if isinstance(data, list) else []:
                item = item.get('instance', item) if isinstance(item, dict) else {}
                if item.get('name', item.get('instanceName')) == reference and item.get('id'):
                    self.instance_ids[reference] = str(item['id'])
        return self.instance_ids.get(reference)

    async def pn_for_lid(self, reference, lid):
        if self.lid_store is None or not str(lid).isdigit():
            return None
        uuid = await self.instance_uuid(reference)
        if not uuid:
            return None
        try:
            raw = await self.lid_store.hget(f'{self.lid_prefix}:instance:{uuid}', f'lid-mapping-{lid}_reverse')
        except (RedisError, OSError):
            raise ProviderError('LID_STORE_UNAVAILABLE', retryable=True) from None
        # A Evolution grava o valor serializado duas vezes ("\"5511...\""); aceita uma ou duas camadas.
        value = raw
        for _ in range(2):
            if not isinstance(value, str) or not value.startswith('"'):
                break
            try:
                value = json.loads(value)
            except ValueError:
                return None
        phone = str(value or '').split('@')[0].split(':')[0]
        return phone if phone.isdigit() else None

    async def media(self, reference, message):
        """Baixa (em base64) a mídia de uma mensagem recebida, a partir da referência guardada."""
        path = f'/chat/getBase64FromMediaMessage/{self.ref(reference)}'
        try:
            data = await self.request('POST', path, {'message': message, 'convertToMp4': False})
        except ProviderError as exc:
            if exc.retryable or not message.get('key'):
                raise
            # Sem conseguir baixar pela referência, o gateway procura a mensagem guardada pelo id.
            data = await self.request('POST', path, {'message': {'key': message['key']}, 'convertToMp4': False})
        if not isinstance(data, dict) or not isinstance(data.get('base64'), str):
            raise ProviderError('GATEWAY_INVALID_RESPONSE')
        return {'base64': data['base64'], 'mimetype': str(data.get('mimetype') or '')}

    async def labels(self, reference):
        data = await self.request('GET', f'/label/findLabels/{self.ref(reference)}')
        return data if isinstance(data, list) else []


def connection_state(state):
    return {'open': 'connected', 'close': 'disconnected', 'connecting': 'connecting',
            'refused': 'expired'}.get(state, 'disconnected')
