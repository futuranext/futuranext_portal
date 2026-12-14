# Esquemas XSD oficiais da DPS (SE/CGNFS-e — gov.br/nfse, documentação técnica)

| Pasta | Pacote | Ambiente |
|---|---|---|
| `20260209/` | nfse-esquemas_xsd-v1-01-20260209 | Produção |
| `20261020/` | esquemas_prod_restrita_20261020 (NT 009) | Produção Restrita, desde 31/10/2026 |

O bot escolhe a pasta pelo ambiente (`LEIAUTE_POR_AMBIENTE` no config.py) e valida
cada DPS antes do envio. Quando a NT 009 entrar em produção, baixe o pacote novo
no gov.br/nfse, coloque-o numa pasta com a data do pacote e atualize o config.py.

Ajuste local em `20260209/tiposSimples_v1.01.xsd`: o padrão de `TSSerieDPS` traz `^` e `$`,
que em XSD não são âncoras e fazem o libxml2 (lxml) recusar qualquer série; foram
removidos, como já está no pacote da NT 009. Nada mais foi alterado.
