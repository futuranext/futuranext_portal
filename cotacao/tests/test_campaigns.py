from datetime import date

from app.bot.campaigns import avaliar_campanha

CAMPANHA = {
    "id": "c1", "nome": "Campanha Equinos 2026", "ativo": True,
    "dataInicio": "2026-11-09", "dataFim": "2027-01-10",
    "desconto": 10, "descontoMaximo": 15, "codAfinidade": "31", "produtos": ["64014"],
    "utilizacoes": ["50", "51", "52", "53"],
    "ufs": ["MG", "RS", "GO", "MS", "MT", "SP", "PR", "SC"],
    "lmiMaximo": 500000, "lmiSubscricao": 600000,
}
RULES = {"campanhas": [CAMPANHA]}


def decide(**changes):
    args = {"product_id": 64014, "codigo_utilizacao": "52", "uf": "sp", "valor_lmi": 80000.0,
            "hoje": date(2026, 12, 14)}
    args.update(changes)
    return avaliar_campanha(RULES, **args)


def test_applies_inside_period_with_matching_conditions():
    result = decide()
    assert result["acao"] == "desconto" and result["codAfinidade"] == "31" and result["desconto"] == 10
    assert decide(hoje=date(2026, 11, 9)) and decide(hoje=date(2027, 1, 10))


def test_does_not_apply_outside_conditions():
    assert decide(hoje=date(2026, 11, 8)) is None
    assert decide(hoje=date(2027, 1, 11)) is None
    assert decide(uf="BA") is None
    assert decide(codigo_utilizacao="47") is None
    assert decide(product_id="64017") is None
    assert avaliar_campanha({"campanhas": [{**CAMPANHA, "ativo": False}]}, product_id="64014",
                            codigo_utilizacao="52", uf="SP", valor_lmi=1, hoje=date(2026, 12, 14)) is None
    assert avaliar_campanha({}, product_id="64014", codigo_utilizacao="52", uf="SP", valor_lmi=1) is None


def test_lmi_limits_and_subscription():
    assert decide(valor_lmi=500000.0)["acao"] == "desconto"
    sub = decide(valor_lmi=550000.0)
    assert sub["acao"] == "subscricao" and "R$ 550.000,00" in sub["mensagem"] and "R$ 500.000,00" in sub["mensagem"]
    assert decide(valor_lmi=600000.01) is None


def test_incomplete_campaign_is_ignored():
    rules = {"campanhas": [{**CAMPANHA, "desconto": ""}]}
    assert avaliar_campanha(rules, product_id="64014", codigo_utilizacao="52", uf="SP", valor_lmi=1,
                            hoje=date(2026, 12, 14)) is None


def test_campaign_without_affinity_code_is_ignored():
    # A SwissRe recusa o desconto da campanha no código de afinidade padrão (HTTP 400).
    for afinidade in ("", "  ", None):
        rules = {"campanhas": [{**CAMPANHA, "codAfinidade": afinidade}]}
        assert avaliar_campanha(rules, product_id="64014", codigo_utilizacao="52", uf="SP", valor_lmi=1,
                                hoje=date(2026, 12, 14)) is None
        assert avaliar_campanha(rules, product_id="64014", codigo_utilizacao="52", uf="SP",
                                valor_lmi=550000.0, hoje=date(2026, 12, 14)) is None


def test_affinity_code_equal_to_the_default_is_accepted_when_filled_in():
    rules = {"campanhas": [{**CAMPANHA, "codAfinidade": "26"}]}
    result = avaliar_campanha(rules, product_id="64014", codigo_utilizacao="52", uf="SP", valor_lmi=1,
                              hoje=date(2026, 12, 14))
    assert result["acao"] == "desconto" and result["codAfinidade"] == "26"


def test_campaign_discount_adds_to_broker_contract_up_to_the_cap():
    assert decide(desconto_base=5)["desconto"] == 15
    assert decide(desconto_base=8)["desconto"] == 15
    assert decide(desconto_base=0)["desconto"] == 10
