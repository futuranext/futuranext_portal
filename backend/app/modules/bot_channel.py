"""Segredos do canal automático do bot (webhook e chave wp_), cifrados com a chave mestra do runtime.

AES-GCM com dados associados que amarram o valor à empresa, à ferramenta e ao campo: um valor
copiado para outra empresa ou outro campo não abre.
"""

import hashlib
import hmac
import secrets
from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .fiscal_crypto import master_key

VERSION = b"\x01"


def channel_key(settings) -> bytes | None:
    secret = settings.fiscal_master_key
    return master_key(secret.get_secret_value() if secret else None)


def aad(tenant_id: UUID, tool_slug: str, purpose: str) -> bytes:
    return b"futuranext:bot-channel:v1:" + tenant_id.bytes + f":{tool_slug}:{purpose}".encode("ascii")


def seal(key: bytes, value: bytes, tenant_id: UUID, tool_slug: str, purpose: str) -> bytes:
    nonce = secrets.token_bytes(12)
    return VERSION + nonce + AESGCM(key).encrypt(nonce, value, aad(tenant_id, tool_slug, purpose))


def unseal(key: bytes, sealed: bytes, tenant_id: UUID, tool_slug: str, purpose: str) -> bytes | None:
    if len(sealed) < 29 or sealed[:1] != VERSION:
        return None
    try:
        return AESGCM(key).decrypt(sealed[1:13], sealed[13:], aad(tenant_id, tool_slug, purpose))
    except InvalidTag:
        return None


def contact_key(key: bytes, tenant_id: UUID, phone: str) -> str:
    """Identificador estável do cliente na fila, sem guardar o telefone em claro."""
    message = b"futuranext:bot-contact:v1:" + tenant_id.bytes + phone.encode("ascii")
    return hmac.new(key, message, hashlib.sha256).hexdigest()[:40]
