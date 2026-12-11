"""Envio pelo WhatsApp da empresa com a chave wp_ criada automaticamente na conexão do número."""

import base64
import binascii

import httpx

MAX_TEXT = 4096


class SendFailed(Exception):
    def __init__(self, code: str, retry: bool):
        self.code, self.retry = code, retry
        super().__init__(code)


def split_text(message: str, limit: int = MAX_TEXT) -> list[str]:
    text = str(message or "").strip()
    parts = []
    while len(text) > limit:
        cut = max(text.rfind("\n\n", 0, limit), text.rfind("\n", 0, limit), text.rfind(" ", 0, limit))
        cut = cut if cut > limit // 2 else limit
        parts.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    return [*parts, text] if text else parts


def send_text(client: httpx.Client, base_url: str, api_key: str, instance_id: str, phone: str,
              message: str, key: str) -> None:
    """Envia o texto em partes. `key` torna o envio idempotente: repetir não duplica a mensagem."""
    for index, part in enumerate(split_text(message)):
        try:
            response = client.post(
                f"{base_url.rstrip('/')}/api/v1/messages/send", timeout=15, follow_redirects=False,
                headers={"Authorization": f"Bearer {api_key}"},
                json={"instance_id": instance_id, "phone": phone, "message": part,
                      "idempotency_key": f"{key}:{index}"[:128]},
            )
        except httpx.HTTPError:
            raise SendFailed("WHATSAPP_UNAVAILABLE", True) from None
        if response.is_success:
            continue
        try:
            code = str(response.json()["error"]["code"])[:60]
        except (ValueError, KeyError, TypeError):
            code = f"HTTP_{response.status_code}"
        if code == "IDEMPOTENCY_CONFLICT":
            # A mesma chave já foi usada: esta parte foi enviada numa tentativa anterior.
            continue
        retry = response.status_code >= 500 or response.status_code == 429 or code == "NOT_CONNECTED"
        raise SendFailed(code, retry)


class MediaUnavailable(Exception):
    def __init__(self, code: str, retry: bool):
        self.code, self.retry = code, retry
        super().__init__(code)


MAX_AUDIO_BYTES = 16 * 1024 * 1024


def fetch_audio(client: httpx.Client, base_url: str, api_key: str, instance_id: str,
                message_id: str) -> tuple[bytes, str]:
    """Baixa, pelo serviço WhatsApp, o áudio de uma mensagem recebida."""
    try:
        response = client.get(
            f"{base_url.rstrip('/')}/api/v1/inbound-media", timeout=45, follow_redirects=False,
            headers={"Authorization": f"Bearer {api_key}"},
            params={"instance_id": instance_id, "message_id": message_id},
        )
    except httpx.HTTPError:
        raise MediaUnavailable("WHATSAPP_UNAVAILABLE", True) from None
    if not response.is_success:
        retry = response.status_code >= 500 or response.status_code == 429
        raise MediaUnavailable(f"HTTP_{response.status_code}", retry)
    try:
        body = response.json()
        audio = base64.b64decode(body["base64"], validate=True)
        mimetype = str(body.get("mimetype") or "audio/ogg")[:100]
    except (ValueError, KeyError, TypeError, binascii.Error):
        raise MediaUnavailable("INVALID_MEDIA", False) from None
    if not audio or len(audio) > MAX_AUDIO_BYTES:
        raise MediaUnavailable("INVALID_MEDIA", False)
    return audio, mimetype
