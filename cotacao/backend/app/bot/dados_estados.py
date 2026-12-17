# -*- coding: utf-8 -*-
"""
Dados de Endereços por Estado (Capital)
"""

from __future__ import annotations

import unicodedata

DADOS_ESTADOS = {
    # Região Norte
    "AC": {
        "rua": "Rua Rui Barbosa",
        "numero": "285",
        "bairro": "Centro",
        "cidade": "Rio Branco",
        "cep": "69900-727"
    },
    "AP": {
        "rua": "Rua Leopoldo Machado",
        "numero": "640",
        "bairro": "Central",
        "cidade": "Macapá",
        "cep": "68900-067"
    },
    "AM": {
        "rua": "Avenida Brasil",
        "numero": "2971",
        "bairro": "Compensa",
        "cidade": "Manaus",
        "cep": "69036-110"
    },
    "PA": {
        "rua": "Avenida Nazaré",
        "numero": "163",
        "bairro": "Nazaré",
        "cidade": "Belém",
        "cep": "66035-170"
    },
    "RO": {
        "rua": "Av. Sete de Setembro",
        "numero": "228",
        "bairro": "Centro",
        "cidade": "Porto Velho",
        "cep": "76801-064"
    },
    "RR": {
        "rua": "Avenida Capitão Júlio Bezerra",
        "numero": "1715",
        "bairro": "São Pedro",
        "cidade": "Boa Vista",
        "cep": "69306-665"
    },
    "TO": {
        "rua": "Praça dos Girassóis",
        "numero": "s/n",
        "bairro": "Plano Diretor Sul",
        "cidade": "Palmas",
        "cep": "77015-900"
    },

    # Região Nordeste
    "AL": {
        "rua": "Rua Dr. Pedro Monteiro",
        "numero": "47",
        "bairro": "Centro",
        "cidade": "Maceió",
        "cep": "57020-325"
    },
    "BA": {
        "rua": "Praça Municipal",
        "numero": "s/n",
        "bairro": "Centro",
        "cidade": "Salvador",
        "cep": "40020-010"
    },
    "CE": {
        "rua": "Rua São José",
        "numero": "01",
        "bairro": "Centro",
        "cidade": "Fortaleza",
        "cep": "60060-170"
    },
    "MA": {
        "rua": "Avenida Jaime Tavares",
        "numero": "s/n",
        "bairro": "Centro",
        "cidade": "São Luís",
        "cep": "65010-120"
    },
    "PB": {
        "rua": "Rua Diógenes Chianca",
        "numero": "1777",
        "bairro": "Água Fria",
        "cidade": "João Pessoa",
        "cep": "58053-900"
    },
    "PE": {
        "rua": "Av. Cais do Apolo",
        "numero": "925",
        "bairro": "Recife",
        "cidade": "Recife",
        "cep": "50030-903"
    },
    "PI": {
        "rua": "Praça Marechal Deodoro da Fonseca",
        "numero": "860",
        "bairro": "Centro",
        "cidade": "Teresina",
        "cep": "64000-160"
    },
    "RN": {
        "rua": "Rua Ulisses Caldas",
        "numero": "81",
        "bairro": "Cidade Alta",
        "cidade": "Natal",
        "cep": "59025-090"
    },
    "SE": {
        "rua": "Rua Frei Luís Canelo de Noronha",
        "numero": "42",
        "bairro": "Siqueira Campos",
        "cidade": "Aracaju",
        "cep": "49075-000"
    },

    # Região Centro-Oeste
    "DF": {
        "rua": "Praça do Buriti",
        "numero": "s/n",
        "bairro": "Zona Cívico-Administrativa",
        "cidade": "Brasília",
        "cep": "70075-900"
    },
    "GO": {
        "rua": "Avenida do Cerrado",
        "numero": "999",
        "bairro": "Park Lozandes",
        "cidade": "Goiânia",
        "cep": "74884-092"
    },
    "MS": {
        "rua": "Avenida Afonso Pena",
        "numero": "3297",
        "bairro": "Centro",
        "cidade": "Campo Grande",
        "cep": "79002-949"
    },
    "MT": {
        "rua": "Palácio Alencastro, Rua Barão de Melgaço",
        "numero": "367",
        "bairro": "Centro",
        "cidade": "Cuiabá",
        "cep": "78005-300"
    },

    # Região Sudeste
    "ES": {
        "rua": "Avenida Marechal Mascarenhas de Moraes",
        "numero": "1927",
        "bairro": "Bento Ferreira",
        "cidade": "Vitória",
        "cep": "29050-625"
    },
    "MG": {
        "rua": "Avenida Afonso Pena",
        "numero": "1212",
        "bairro": "Centro",
        "cidade": "Belo Horizonte",
        "cep": "30130-003"
    },
    "RJ": {
        "rua": "Rua Afonso Cavalcanti",
        "numero": "455",
        "bairro": "Cidade Nova",
        "cidade": "Rio de Janeiro",
        "cep": "20211-110"
    },
    "SP": {
        "rua": "Viaduto do Chá",
        "numero": "15",
        "bairro": "Centro",
        "cidade": "São Paulo",
        "cep": "01002-020"
    },

    # Região Sul
    "PR": {
        "rua": "Avenida Cândido de Abreu",
        "numero": "817",
        "bairro": "Centro Cívico",
        "cidade": "Curitiba",
        "cep": "80530-908"
    },
    "RS": {
        "rua": "Praça Montevidéu",
        "numero": "10",
        "bairro": "Centro Histórico",
        "cidade": "Porto Alegre",
        "cep": "90010-170"
    },
    "SC": {
        "rua": "Rua Conselheiro Mafra",
        "numero": "656",
        "bairro": "Centro",
        "cidade": "Florianópolis",
        "cep": "88010-102"
    }
}

NOMES_ESTADOS = {
    "ACRE": "AC", "ALAGOAS": "AL", "AMAPA": "AP", "AMAZONAS": "AM", "BAHIA": "BA", "CEARA": "CE",
    "DISTRITO FEDERAL": "DF", "ESPIRITO SANTO": "ES", "GOIAS": "GO", "MARANHAO": "MA",
    "MATO GROSSO": "MT", "MATO GROSSO DO SUL": "MS", "MINAS GERAIS": "MG", "PARA": "PA",
    "PARAIBA": "PB", "PARANA": "PR", "PERNAMBUCO": "PE", "PIAUI": "PI", "RIO DE JANEIRO": "RJ",
    "RIO GRANDE DO NORTE": "RN", "RIO GRANDE DO SUL": "RS", "RONDONIA": "RO", "RORAIMA": "RR",
    "SANTA CATARINA": "SC", "SAO PAULO": "SP", "SERGIPE": "SE", "TOCANTINS": "TO",
}


def normalizar_uf(texto) -> str | None:
    """Sigla da UF a partir da sigla ou do nome do estado ("rio de janeiro", "São Paulo", "rj").

    Devolve None quando não reconhece o estado.
    """
    limpo = unicodedata.normalize("NFKD", str(texto or "")).encode("ascii", "ignore").decode()
    limpo = " ".join(limpo.replace("-", " ").replace(".", "").upper().split())
    for prefixo in ("ESTADO DO ", "ESTADO DE ", "ESTADO DA ", "ESTADO "):
        if limpo.startswith(prefixo):
            limpo = limpo.removeprefix(prefixo)
            break
    if limpo in DADOS_ESTADOS:
        return limpo
    return NOMES_ESTADOS.get(limpo)
