from app.bot.dados_estados import DADOS_ESTADOS, NOMES_ESTADOS, normalizar_uf


def test_accepts_abbreviation_and_state_name():
    assert normalizar_uf("rj") == "RJ"
    assert normalizar_uf(" PR ") == "PR"
    assert normalizar_uf("rio de janeiro") == "RJ"
    assert normalizar_uf("São Paulo") == "SP"
    assert normalizar_uf("ESPÍRITO SANTO") == "ES"
    assert normalizar_uf("Mato Grosso do Sul") == "MS"
    assert normalizar_uf("mato grosso") == "MT"
    assert normalizar_uf("Estado do Paraná") == "PR"
    assert normalizar_uf("R.J.") == "RJ"


def test_unknown_state_is_none():
    for texto in ("", None, "rio", "XX", "Buenos Aires"):
        assert normalizar_uf(texto) is None


def test_editing_the_state_in_the_chat_stores_the_abbreviation():
    from app.bot.conversation_flow import ConversationFlow, ConversationState

    flow, phone = ConversationFlow(None), '5511999990000'
    flow.set_conversation_state(phone, ConversationState.COTACAO_EDITANDO)
    flow.conversations[phone]['data'] = {'nome_animal': 'Madona', 'uf': 'PR'}

    assert flow._process_cotacao_editando(phone, '8')[0] == ConversationState.COTACAO_EDITANDO
    state, reply = flow._process_cotacao_editando(phone, 'Rio Grande')
    assert state == ConversationState.COTACAO_EDITANDO and 'Não reconheci' in reply
    assert flow.conversations[phone]['data']['uf'] == 'PR'

    state, reply = flow._process_cotacao_editando(phone, 'rio de janeiro')
    assert state == ConversationState.COTACAO_VALIDANDO and 'UF: RJ' in reply
    assert flow.conversations[phone]['data']['uf'] == 'RJ'


def test_every_state_name_has_an_address():
    assert set(NOMES_ESTADOS.values()) <= set(DADOS_ESTADOS)
    assert len(NOMES_ESTADOS) == 27
