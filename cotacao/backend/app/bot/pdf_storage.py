"""PDFs das cotações (antes coleção pdfs em base64, agora cotacao.quotation_pdfs em bytea)."""
import logging
import os

from app.store import current

logger = logging.getLogger(__name__)


def salvar_pdf(file_path: str, cotacao_id: str) -> str:
    """Grava o PDF gerado pela SwissRe. Repetir a gravação da mesma cotação não duplica o arquivo."""
    logger.info("Salvando PDF da cotação %s no PostgreSQL", cotacao_id)
    with open(file_path, "rb") as handle:
        content = handle.read()
    return current().save_pdf(str(cotacao_id), os.path.basename(file_path), content)


def recuperar_pdf(cotacao_id: str, save_path: str) -> bool:
    doc = current().pdf(str(cotacao_id))
    if not doc:
        return False
    with open(save_path, "wb") as handle:
        handle.write(bytes(doc["content"]))
    return True
