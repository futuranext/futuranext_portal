import base64
import binascii
import re
import secrets
from dataclasses import dataclass, field
from datetime import UTC, datetime
from uuid import UUID

from cryptography import x509
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat, pkcs12
from cryptography.x509.oid import NameOID

MAX_CERTIFICATE_BYTES = 128 * 1024
MAX_CERTIFICATE_BASE64 = ((MAX_CERTIFICATE_BYTES + 2) // 3) * 4
MAX_PASSWORD_BYTES = 1024
OID_CNPJ_ICP_BRASIL = "2.16.76.1.3.3"
ENVELOPE_VERSION = b"\x01"


class CertificateInputError(ValueError):
    pass


@dataclass(frozen=True)
class SealedCertificate:
    not_before: datetime
    not_after: datetime
    sealed_payload: bytes = field(repr=False)
    holder: str | None = None
    holder_cnpj: str | None = None


@dataclass(frozen=True)
class OpenCertificate:
    """Certificado A1 aberto só na memória do processo, durante uma emissão."""

    pfx: bytes = field(repr=False)
    password: bytes = field(repr=False)
    holder: str | None
    holder_cnpj: str | None
    not_after: datetime


def certificate_holder(certificate: x509.Certificate) -> tuple[str | None, str | None]:
    """Nome do titular (CN sem o sufixo :CNPJ) e CNPJ do e-CNPJ ICP-Brasil, quando presentes."""
    cnpj = None
    try:
        san = certificate.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        for other in san.get_values_for_type(x509.OtherName):
            if other.type_id.dotted_string == OID_CNPJ_ICP_BRASIL:
                found = re.findall(r"\d{14}", other.value.decode("latin-1"))
                if found:
                    cnpj = found[0]
                    break
    except (x509.ExtensionNotFound, ValueError, x509.DuplicateExtension):
        pass
    names = certificate.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
    common = str(names[0].value).strip() if names else ""
    suffix = re.search(r":(\d{14})\s*$", common)
    if suffix:
        cnpj = cnpj or suffix.group(1)
        common = common[: suffix.start()].strip()
    return (common[:300] or None), cnpj


def master_key(value: str | None) -> bytes | None:
    if not value:
        return None
    try:
        decoded = base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
    except (ValueError, binascii.Error):
        return None
    return decoded if len(decoded) == 32 else None


def certificate_aad(tenant_id: UUID, tool_slug: str) -> bytes:
    return b"futuranext:fiscal:a1:v1:" + tenant_id.bytes + b":" + tool_slug.encode("ascii")


def seal_certificate(
    encoded: str,
    password: str,
    key: bytes,
    tenant_id: UUID,
    tool_slug: str,
) -> SealedCertificate:
    if len(encoded) > MAX_CERTIFICATE_BASE64:
        raise CertificateInputError("O certificado excede o limite de 128 KiB.")
    try:
        payload = base64.b64decode(encoded, validate=True)
        password_bytes = password.encode("utf-8")
    except (ValueError, binascii.Error) as exc:
        raise CertificateInputError("Dados do certificado inválidos.") from exc
    if (
        not payload
        or len(payload) > MAX_CERTIFICATE_BYTES
        or len(password_bytes) > MAX_PASSWORD_BYTES
    ):
        raise CertificateInputError("O tamanho do arquivo ou da senha excede o limite.")
    try:
        private_key, certificate, _ = pkcs12.load_key_and_certificates(
            payload, password_bytes or None
        )
    except (ValueError, UnsupportedAlgorithm) as exc:
        raise CertificateInputError(
            "Não foi possível abrir o arquivo A1 com a senha informada."
        ) from exc
    if private_key is None or certificate is None:
        raise CertificateInputError(
            "O arquivo precisa conter o certificado A1 e sua chave privada."
        )
    key_public = private_key.public_key().public_bytes(
        Encoding.DER, PublicFormat.SubjectPublicKeyInfo
    )
    cert_public = certificate.public_key().public_bytes(
        Encoding.DER, PublicFormat.SubjectPublicKeyInfo
    )
    if key_public != cert_public:
        raise CertificateInputError("A chave privada não corresponde ao certificado.")
    try:
        constraints = certificate.extensions.get_extension_for_class(x509.BasicConstraints).value
    except x509.ExtensionNotFound:
        constraints = None
    except (ValueError, x509.DuplicateExtension) as exc:
        raise CertificateInputError("O certificado contém extensões X.509 inválidas.") from exc
    if constraints and constraints.ca:
        raise CertificateInputError(
            "Selecione um certificado de titular, sem função de autoridade."
        )
    now = datetime.now(UTC)
    if certificate.not_valid_before_utc > now:
        raise CertificateInputError("A validade do certificado ainda não começou.")
    if certificate.not_valid_after_utc <= now:
        raise CertificateInputError("O certificado está vencido.")

    nonce = secrets.token_bytes(12)
    plaintext = len(password_bytes).to_bytes(2, "big") + password_bytes + payload
    ciphertext = AESGCM(key).encrypt(nonce, plaintext, certificate_aad(tenant_id, tool_slug))
    holder, holder_cnpj = certificate_holder(certificate)
    return SealedCertificate(
        certificate.not_valid_before_utc,
        certificate.not_valid_after_utc,
        ENVELOPE_VERSION + nonce + ciphertext,
        holder,
        holder_cnpj,
    )


def open_certificate(sealed: bytes, key: bytes, tenant_id: UUID, tool_slug: str) -> OpenCertificate:
    """Decifra o envelope gravado por seal_certificate. Falha se a chave, a empresa ou a ferramenta mudarem."""
    if not sealed or sealed[:1] != ENVELOPE_VERSION or len(sealed) < 30:
        raise CertificateInputError("O certificado guardado está em formato desconhecido.")
    try:
        plaintext = AESGCM(key).decrypt(sealed[1:13], sealed[13:], certificate_aad(tenant_id, tool_slug))
    except Exception as exc:  # InvalidTag: chave do ambiente trocada ou dado adulterado
        raise CertificateInputError(
            "Não foi possível abrir o certificado guardado. Envie o arquivo A1 novamente."
        ) from exc
    size = int.from_bytes(plaintext[:2], "big")
    password, pfx = plaintext[2 : 2 + size], plaintext[2 + size :]
    try:
        _, certificate, _ = pkcs12.load_key_and_certificates(pfx, password or None)
    except (ValueError, UnsupportedAlgorithm) as exc:
        raise CertificateInputError("O certificado guardado não pôde ser lido.") from exc
    if certificate is None:
        raise CertificateInputError("O certificado guardado não pôde ser lido.")
    holder, holder_cnpj = certificate_holder(certificate)
    return OpenCertificate(pfx, password, holder, holder_cnpj, certificate.not_valid_after_utc)
