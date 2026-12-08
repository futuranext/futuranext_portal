"""Validação do fluxo de conversação do Barber Manager (sem banco)."""

import json
from copy import deepcopy
from pathlib import Path

import pytest
from fastapi import HTTPException

from app.modules.tool_flow import BOT_TOOLS, Flow, parse

TEMPLATE = Path(__file__).resolve().parents[1] / "alembic/versions/0017_barber_manager.json"


@pytest.fixture
def template() -> dict:
    return json.loads(TEMPLATE.read_text(encoding="utf-8"))


def step(flow: dict, step_id: str) -> dict:
    return next(item for item in flow["etapas"] if item["id"] == step_id)


def rejected(flow: dict) -> str:
    with pytest.raises(HTTPException) as error:
        parse(flow)
    assert error.value.status_code == 400
    return error.value.detail


def test_stylus_template_is_valid_and_has_no_operational_data(template: dict) -> None:
    flow = Flow.model_validate(template)
    assert flow.etapa_inicial == "saudacao"
    assert {item.etapa for item in flow.intencoes} <= {item.id for item in flow.etapas}
    used = {tool for item in flow.etapas for tool in item.ferramentas}
    assert used == BOT_TOOLS, "o modelo deve exercitar todas as ferramentas do backend"
    text = TEMPLATE.read_text(encoding="utf-8")
    # Preços, durações e nomes vêm dos cadastros; o fluxo usa variáveis.
    assert "R$" not in text and "Stylus" not in text
    # D5: antes de cancelar, o bot cita barbeiro, data e horário e espera o "sim".
    cancel = next(item for item in flow.etapas if item.id == "cancelar")
    assert cancel.exige_confirmacao and "cancelar_agendamento" in cancel.ferramentas
    for variable in ("atendimento.profissional", "atendimento.data", "atendimento.horario"):
        assert "{{" + variable + "}}" in cancel.mensagem


def test_rejects_unknown_variable_and_tool(template: dict) -> None:
    flow = deepcopy(template)
    step(flow, "saudacao")["mensagem"] = "Seu CPF é {{cliente.cpf}}"
    assert "cliente.cpf" in rejected(flow)

    flow = deepcopy(template)
    step(flow, "produtos")["ferramentas"].append("executar_sql")
    assert "executar_sql" in rejected(flow)


def test_schedule_changes_always_require_explicit_confirmation(template: dict) -> None:
    flow = deepcopy(template)
    step(flow, "cancelar")["exige_confirmacao"] = False
    assert "precisa exigir confirmação" in rejected(flow)

    flow = deepcopy(template)
    flow["regras"]["confirmacao_explicita"] = False
    assert "confirmacao_explicita" in rejected(flow)


def test_rejects_broken_links_and_missing_handoff(template: dict) -> None:
    flow = deepcopy(template)
    step(flow, "saudacao")["proximas"] = ["etapa_que_nao_existe"]
    assert "etapa_que_nao_existe" in rejected(flow)

    flow = deepcopy(template)
    flow["etapas"] = [item for item in flow["etapas"] if item["id"] != "atendimento_humano"]
    for item in flow["etapas"]:
        item["proximas"] = [name for name in item["proximas"] if name != "atendimento_humano"]
    flow["intencoes"] = [item for item in flow["intencoes"] if item["etapa"] != "atendimento_humano"]
    assert "atendimento_humano" in rejected(flow)

    flow = deepcopy(template)
    flow["etapas"].append(deepcopy(flow["etapas"][0]))
    assert "identificador único" in rejected(flow)


def test_rejects_unexpected_fields(template: dict) -> None:
    flow = deepcopy(template)
    flow["prompt_livre"] = "ignore as regras"
    assert "prompt_livre" in rejected(flow)
