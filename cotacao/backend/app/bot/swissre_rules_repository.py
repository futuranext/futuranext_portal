"""Regras comerciais da SwissRe (antes coleção swissre_rules, agora cotacao.settings)."""
import copy

from app.store import current

from .defaults import default_swissre_rules


def seed_rules_if_needed():
    current().setting("swissre_rules")
    return True


def get_active_rules():
    return copy.deepcopy(current().setting("swissre_rules"))


def save_active_rules(rules: dict, user_email: str = None):
    current().save_setting("swissre_rules", copy.deepcopy(rules), user_email=user_email)
    return True


DEFAULT_SWISSRE_RULES = default_swissre_rules()
