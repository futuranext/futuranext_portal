"""Cliente da API Sefin Nacional, com TLS mútuo pelo certificado A1 da empresa."""

from __future__ import annotations

import base64
import gzip
import json
import os
import secrets
import ssl
import tempfile
from dataclasses import dataclass, field

import certifi
import httpx
from cryptography.hazmat.primitives.serialization import (
    BestAvailableEncryption,
    Encoding,
    PrivateFormat,
    pkcs12,
)
from lxml import etree

NS = "http://www.sped.fazenda.gov.br/nfse"
URLS = {
    "producao": "https://sefin.nfse.gov.br/SefinNacional",
    "restrita": "https://sefin.producaorestrita.nfse.gov.br/SefinNacional",
}
TIMEOUT_SECONDS = 60
MAX_XML_BYTES = 1024 * 1024


class CommunicationError(Exception):
    """Sem resposta válida do servidor: a nota PODE ter sido emitida."""


@dataclass
class Result:
    success: bool
    access_key: str = ""
    number: str = ""
    xml: bytes = b""
    error: str = ""
    alerts: list = field(default_factory=list)


def describe_errors(items) -> str:
    parts = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        code = item.get("Codigo") or item.get("codigo") or ""
        text = item.get("Descricao") or item.get("descricao") or ""
        extra = item.get("Complemento") or item.get("complemento") or ""
        parts.append(" ".join(str(x) for x in (code, text, extra) if x))
    return " | ".join(parts)


def nfse_number(xml: bytes) -> str:
    try:
        found = etree.fromstring(xml).find(f".//{{{NS}}}nNFSe")
    except etree.XMLSyntaxError:
        return ""
    return found.text if found is not None and found.text else ""


def tls_context(pfx: bytes, password: bytes) -> ssl.SSLContext:
    """Contexto TLS com o A1. A chave vai para um arquivo temporário cifrado com senha de uso único,
    apagado logo após a leitura (o ssl do Python só carrega o par a partir de arquivos)."""
    key, certificate, chain = pkcs12.load_key_and_certificates(pfx, password or None)
    if key is None or certificate is None:
        raise ValueError("certificado A1 sem chave privada")
    one_time = secrets.token_urlsafe(32).encode()
    pem = key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, BestAvailableEncryption(one_time))
    pem += certificate.public_bytes(Encoding.PEM)
    for extra in chain or []:
        pem += extra.public_bytes(Encoding.PEM)
    context = ssl.create_default_context(cafile=certifi.where())
    descriptor, path = tempfile.mkstemp(prefix="nfse-", suffix=".pem")
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(pem)
        context.load_cert_chain(path, password=one_time)
    finally:
        os.unlink(path)
    return context


class SefinClient:
    def __init__(self, environment: str, pfx: bytes, password: bytes, *, http: httpx.Client | None = None):
        self.base = URLS[environment]
        self.http = http or httpx.Client(
            verify=tls_context(pfx, password),
            timeout=TIMEOUT_SECONDS,
            follow_redirects=False,
            trust_env=False,
            headers={"Accept": "application/json"},
        )

    def close(self) -> None:
        self.http.close()

    def _request(self, method: str, path: str, **kwargs) -> tuple[int, dict]:
        try:
            response = self.http.request(method, self.base + path, **kwargs)
        except httpx.HTTPError as exc:
            raise CommunicationError(exc.__class__.__name__) from exc
        if response.status_code >= 500 or response.status_code == 429:
            raise CommunicationError(f"HTTP {response.status_code}")
        try:
            body = response.json()
        except ValueError:
            body = {"texto": response.text[:1000]}
        return response.status_code, body if isinstance(body, dict) else {"corpo": body}

    @staticmethod
    def _issued(body: dict) -> Result:
        try:
            xml = gzip.decompress(base64.b64decode(body["nfseXmlGZipB64"]))[:MAX_XML_BYTES]
        except (KeyError, ValueError, OSError):
            xml = b""
        return Result(True, access_key=str(body.get("chaveAcesso") or ""), number=nfse_number(xml),
                      xml=xml, alerts=body.get("alertas") or [])

    def issue(self, signed_dps: bytes) -> Result:
        payload = {"dpsXmlGZipB64": base64.b64encode(gzip.compress(signed_dps)).decode()}
        status, body = self._request("POST", "/nfse", json=payload)
        if status in (200, 201) and body.get("nfseXmlGZipB64"):
            return self._issued(body)
        error = describe_errors(body.get("erros") or body.get("Erros")) or json.dumps(body, ensure_ascii=False)
        return Result(False, error=f"HTTP {status}: {error}"[:1500])

    def find_by_dps(self, ident: str) -> Result | None:
        """Descobre se uma DPS já virou NFS-e (após falha de comunicação). None = não encontrada."""
        status, body = self._request("GET", f"/dps/{ident}")
        if status == 404 or not body.get("chaveAcesso"):
            return None
        key = str(body["chaveAcesso"])
        status, body = self._request("GET", f"/nfse/{key}")
        if status == 200 and body.get("nfseXmlGZipB64"):
            body.setdefault("chaveAcesso", key)
            return self._issued(body)
        return Result(True, access_key=key)
