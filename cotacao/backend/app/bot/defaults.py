"""Valores iniciais das configurações editáveis no portal (antes semeados no MongoDB)."""
import copy
import os

DEFAULT_SCHEDULE = {
    "enabled": True,
    "timezone": "America/Sao_Paulo",
    "sendAutoMessageWhenInactive": False,
    "inactiveMessage": (
        "No momento, seu atendimento será realizado por um analista humano. "
        "Aguarde um instante, por favor."
    ),
    "slots": [
        {
            "id": "noite",
            "descricao": "Atuação noturna",
            "active": True,
            "days": [0, 1, 2, 3, 4, 5, 6],
            "start": "18:00",
            "end": "09:00"
        },
        {
            "id": "almoco",
            "descricao": "Atuação horário de almoço",
            "active": True,
            "days": [0, 1, 2, 3, 4, 5, 6],
            "start": "12:00",
            "end": "14:00"
        }
    ]
}


def default_swissre_rules() -> dict:
    return copy.deepcopy({
        "general": {
            "cpf": os.getenv("CPF"),
            "brokerId": os.getenv("SUCCPD", "635544270"),
            "productVersionId": "2026_01",
            "codAfinidade": "26",
            "codPlanoPadrao": os.getenv("cod_plano_Padrao", "99999"),
            "codPlanoSimplificado": os.getenv("cod_plano_Simplificado", "00107")
        },
        "limitesPorUtilizacao": {
            "47": {
                "descricao": "Lazer",
                "valorMaximoBasica": float(os.getenv("valor_maximo_lazer", "15000")),
                "aplicarEm": ["basica"]
            }
        },
        "franquiasPorUtilizacaoCobertura": {
            "54|00061": {"descricao": "Vaquejada - Básica Vida", "pctFranchise": 10},
            "54|00450": {"descricao": "Vaquejada - Veterinária", "pctFranchise": 10}
        },
        "products": {
            "64014": {
                "descricao": "Equinos",
                "planos": {
                    "99999": {
                        "descricao": "Padrão",
                        "coverages": [
                            {"id": "00061", "descricao": "Básica - Vida", "tipo": "basica",
                             "valorOrigem": "valor_animal"},
                            {"id": "00085", "descricao": "Reembolso de Necropsia", "tipo": "fixa", "valorFixo": 2000},
                            {"id": "11008", "descricao": "Despesas de Salvamento", "tipo": "fixa", "valorFixo": 3000},
                            {"id": "00450", "descricao": "Reembolso de Despesas Veterinárias", "tipo": "veterinaria",
                             "valorMaximo": 30000}
                        ]
                    }
                }
            },
            "64017": {
                "descricao": "Asininos e Muares",
                "planos": {
                    "99999": {
                        "descricao": "Padrão",
                        "coverages": [
                            {"id": "00003", "descricao": "Básica - Vida", "tipo": "basica",
                             "valorOrigem": "valor_animal"},
                            {"id": "00085", "descricao": "Reembolso de Necropsia", "tipo": "fixa", "valorFixo": 2000},
                            {"id": "11006", "descricao": "Despesas de Salvamento", "tipo": "fixa", "valorFixo": 3000},
                            {"id": "00450", "descricao": "Reembolso de Despesas Veterinárias", "tipo": "veterinaria",
                             "valorMaximo": 30000}
                        ]
                    }
                }
            }
        }
    })
