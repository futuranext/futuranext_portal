"""Assinatura XMLDSig enveloped (RSA-SHA256, C14N inclusiva) sobre o infDPS."""

import base64
import hashlib

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.serialization import Encoding, pkcs12
from lxml import etree

DSIG = "http://www.w3.org/2000/09/xmldsig#"
C14N = "http://www.w3.org/TR/2001/REC-xml-c14n-20010315"
NS_NFSE = "http://www.sped.fazenda.gov.br/nfse"
XML_DECLARATION = b'<?xml version="1.0" encoding="UTF-8"?>'


class SigningError(ValueError):
    pass


def _c14n(element) -> bytes:
    # Reserializa como documento isolado: evita xmlns="" espúrios do libxml2 em sub-árvores.
    return etree.tostring(etree.fromstring(etree.tostring(element)), method="c14n")


def sign_dps(dps, ident: str, pfx: bytes, password: bytes) -> bytes:
    key, certificate, _ = pkcs12.load_key_and_certificates(pfx, password or None)
    if not isinstance(key, rsa.RSAPrivateKey) or certificate is None:
        raise SigningError("O Emissor Nacional exige certificado A1 com chave RSA.")

    info = dps.find(f"{{{NS_NFSE}}}infDPS")
    digest = hashlib.sha256(_c14n(info)).digest()

    def ds(parent, tag, text=None, **attributes):
        child = etree.SubElement(parent, f"{{{DSIG}}}{tag}", **attributes)
        if text is not None:
            child.text = text
        return child

    signature = etree.SubElement(dps, f"{{{DSIG}}}Signature", nsmap={None: DSIG})
    signed = ds(signature, "SignedInfo")
    ds(signed, "CanonicalizationMethod", Algorithm=C14N)
    ds(signed, "SignatureMethod", Algorithm="http://www.w3.org/2001/04/xmldsig-more#rsa-sha256")
    reference = ds(signed, "Reference", URI=f"#{ident}")
    transforms = ds(reference, "Transforms")
    ds(transforms, "Transform", Algorithm="http://www.w3.org/2000/09/xmldsig#enveloped-signature")
    ds(transforms, "Transform", Algorithm=C14N)
    ds(reference, "DigestMethod", Algorithm="http://www.w3.org/2001/04/xmlenc#sha256")
    ds(reference, "DigestValue", base64.b64encode(digest).decode())

    value = key.sign(_c14n(signed), padding.PKCS1v15(), hashes.SHA256())
    ds(signature, "SignatureValue", base64.b64encode(value).decode())
    data = ds(ds(signature, "KeyInfo"), "X509Data")
    ds(data, "X509Certificate", base64.b64encode(certificate.public_bytes(Encoding.DER)).decode())

    # A API exige a declaração UTF-8 explícita (erro E1229 sem ela); ela não entra na canonicalização.
    return XML_DECLARATION + etree.tostring(dps, encoding="UTF-8")
