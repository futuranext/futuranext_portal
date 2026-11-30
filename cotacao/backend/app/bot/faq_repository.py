"""Temas do FAQ do bot (antes coleção faq_topics do MongoDB, agora cotacao.faq_topics)."""
import re
import unicodedata

from app.store import current


def normalizar_texto(texto: str) -> str:
    texto = (texto or "").lower().strip()

    texto = unicodedata.normalize("NFD", texto)
    texto = "".join(
        char for char in texto
        if unicodedata.category(char) != "Mn"
    )

    texto = re.sub(r"[^a-z0-9\s]", " ", texto)
    texto = re.sub(r"\s+", " ", texto)

    return texto


def list_faq_topics(include_inactive: bool = False):
    return current().faq_topics(include_inactive=include_inactive)


def get_faq_topics_dict():
    topics = list_faq_topics(include_inactive=False)

    return {
        int(topic["_id"]): {
            "titulo": topic.get("titulo", ""),
            "palavras_chave": topic.get("palavras_chave", []),
            "resumo": topic.get("resumo", "")
        }
        for topic in topics
    }

def get_faq_topic_by_id(topic_id: int) -> dict | None:
    topic = current().faq_topic(int(topic_id))

    if not topic or not topic.get("ativo"):
        return None

    return {
        "titulo": topic.get("titulo", ""),
        "palavras_chave": topic.get("palavras_chave", []),
        "resumo": topic.get("resumo", "")
    }

def get_all_keywords_map():
    keyword_map = {}

    for topic in list_faq_topics(include_inactive=False):
        topic_id = int(topic["_id"])

        for kw in topic.get("palavras_chave", []):
            keyword_map[normalizar_texto(kw)] = topic_id

    return keyword_map


def find_topic_by_message(message: str) -> dict | None:
    """
    Localiza FAQ por palavra-chave usando correspondência segura.

    Evita que mensagens genéricas como "oi" ou "ok" caiam em FAQ.
    Também evita match por substring fraca, exemplo:
    "oi" dentro de "depois".
    """

    message_normalized = normalizar_texto(message)

    if not message_normalized:
        return None

    mensagens_genericas = {
        "oi",
        "ola",
        "olá",
        "bom dia",
        "boa tarde",
        "boa noite",
        "ok",
        "sim",
        "nao",
        "não",
        "obrigado",
        "obrigada",
        "menu",
        "voltar"
    }

    if message_normalized in mensagens_genericas:
        return None

    if len(message_normalized) < 3:
        return None

    stopwords = {
        "de", "do", "da", "dos", "das",
        "e", "em", "no", "na", "nos", "nas",
        "o", "a", "os", "as",
        "um", "uma", "uns", "umas",
        "para", "por", "com", "ao", "aos",
        "que", "qual", "quais",
        "meu", "minha", "meus", "minhas",
        "seu", "sua", "seus", "suas",
        "voce", "voces", "você", "vocês"
    }

    def tokens_relevantes(texto: str) -> set[str]:
        return {
            token
            for token in texto.split()
            if len(token) >= 3 and token not in stopwords
        }

    message_tokens = tokens_relevantes(message_normalized)

    if not message_tokens:
        return None

    best_match = None
    best_score = 0

    for topic in list_faq_topics(include_inactive=False):
        score = 0

        for kw in topic.get("palavras_chave", []):
            kw_normalized = normalizar_texto(kw)

            if not kw_normalized:
                continue

            kw_tokens = tokens_relevantes(kw_normalized)

            if not kw_tokens:
                continue

            # Match exato da frase inteira
            if message_normalized == kw_normalized:
                score += 200

            # Palavra-chave completa dentro da mensagem
            elif kw_normalized in message_normalized:
                score += 100 + len(kw_tokens)

            # Match por tokens relevantes
            intersecao = message_tokens.intersection(kw_tokens)

            if intersecao:
                score += len(intersecao) * 10

                # Se todos os tokens relevantes da mensagem bateram, reforça.
                if message_tokens.issubset(kw_tokens):
                    score += 20

        if score > best_score:
            best_score = score
            best_match = {
                "titulo": topic.get("titulo", ""),
                "palavras_chave": topic.get("palavras_chave", []),
                "resumo": topic.get("resumo", "")
            }

    if best_score >= 10:
        return best_match

    return None

def _topic_input(data: dict, topic_id: int | None = None) -> dict:
    palavras = data.get("palavras_chave", [])
    if not isinstance(palavras, list):
        palavras = []
    return {
        "id": topic_id,
        "titulo": str(data.get("titulo", "")).strip(),
        "palavras_chave": [str(item).strip() for item in palavras if str(item).strip()][:200],
        "resumo": str(data.get("resumo", "")).strip(),
        "ativo": bool(data.get("ativo", True)),
        "ordem": int(data.get("ordem") or topic_id or 0),
    }


def create_faq_topic(data: dict, user_email: str = None):
    topic_id = int(data["_id"]) if data.get("_id") else None
    return current().save_faq_topic(_topic_input(data, topic_id), user_email=user_email, create=True)


def update_faq_topic(topic_id: int, data: dict, user_email: str = None):
    return current().save_faq_topic(_topic_input(data, int(topic_id)), user_email=user_email, create=False)


def deactivate_faq_topic(topic_id: int, user_email: str = None):
    return current().deactivate_faq_topic(int(topic_id), user_email=user_email)
