"""Portal de cotações da Equinos Seguros (ferramenta cotacao-seguros) dentro da FuturaNext.

O bot e os dados ficam no serviço interno cotacao/ (schema privado `cotacao` do mesmo PostgreSQL).
Esta API autentica o usuário (MFA obrigatório), confere a licença e o perfil na empresa e só então
chama o serviço com um token exclusivo, informando quem é o usuário para a auditoria.

Perfis: qualquer usuário com a ferramenta atende conversas (agente); configurar FAQ, horário do
bot e regras SwissRe exige `cliente_admin` (o antigo perfil admin do portal Equinos).
"""

from functools import partial
from typing import Annotated, Any
from urllib.parse import quote
from uuid import UUID

import httpx
from fastapi import APIRouter, Body, HTTPException, Path, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response
from pydantic import BaseModel

from app.dependencies import CurrentUser, Data, tenant_repository

from .access import require_tool

SLUG = "cotacao-seguros"
UNAVAILABLE = "O portal de cotações está indisponível. Tente novamente em instantes."
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
TEMPLATE_LIMIT = 10 * 1024 * 1024
router = APIRouter(prefix=f"/api/v1/tenants/{{tenant_id}}/tools/{SLUG}", tags=["Cotação de Seguros"])

Phone = Annotated[str, Path(pattern=r"^[0-9]{10,15}$")]
QuoteId = Annotated[str, Path(pattern=r"^[A-Za-z0-9_-]{1,80}$")]
TopicId = Annotated[int, Path(ge=1, le=100000)]
JsonBody = Annotated[dict[str, Any], Body()]


class CotacaoService:
    def __init__(self, client: httpx.Client, base_url: str, token: str) -> None:
        self._client = client
        self._base = base_url.rstrip("/")
        self._token = token

    def request(
        self, method: str, tenant_id: UUID, path: str, *, identity, admin: bool,
        body: dict[str, Any] | None = None, timeout: float = 20, binary: bool = False,
        content: bytes | None = None, extra_headers: dict[str, str] | None = None,
    ) -> Any:
        headers = {
            **(extra_headers or {}),
            "Authorization": f"Bearer {self._token}",
            "X-Actor-Id": str(identity.user_id),
            "X-Actor-Role": "admin" if admin else "agent",
        }
        if identity.email:
            headers["X-Actor-Email"] = identity.email
        try:
            response = self._client.request(
                method, f"{self._base}/service/v1/tenants/{tenant_id}/cotacao{path}",
                json=body, content=content, headers=headers, timeout=timeout, follow_redirects=False,
            )
        except httpx.RequestError:
            raise HTTPException(503, UNAVAILABLE) from None
        if response.status_code in {403, 404, 409, 413, 422}:
            raise HTTPException(response.status_code, _message(response))
        if not response.is_success:
            raise HTTPException(503, UNAVAILABLE)
        if binary:
            return response.content
        try:
            return response.json()
        except ValueError:
            raise HTTPException(503, UNAVAILABLE) from None


def _message(response: httpx.Response) -> str:
    try:
        message = response.json()["detail"]
    except (ValueError, KeyError, TypeError):
        message = None
    if isinstance(message, str) and 0 < len(message) <= 300:
        return message
    return "Não foi possível concluir a ação no portal de cotações."


def service(request: Request) -> CotacaoService:
    client = getattr(request.app.state, "cotacao", None)
    if client is None:
        raise HTTPException(503, "O portal de cotações ainda não foi configurado pela FuturaNext.")
    return client


def authorize(database, identity, tenant_id: UUID, *, write: bool = False) -> bool:
    """Confere licença e perfil. Devolve se o usuário administra a ferramenta na empresa."""
    with tenant_repository(database, identity, tenant_id) as repo:
        require_tool(repo, tenant_id, SLUG, write=write)
        return repo.can_use_tool(tenant_id, SLUG, write=True)


def forward(
    request: Request, tenant_id: UUID, identity, database, method: str, path: str, *,
    write: bool = False, body: dict[str, Any] | None = None, timeout: float = 20,
) -> Any:
    admin = authorize(database, identity, tenant_id, write=write)
    return service(request).request(
        method, tenant_id, path, identity=identity, admin=admin, body=body, timeout=timeout,
    )


class Access(BaseModel):
    configured: bool
    can_manage: bool


@router.get("", response_model=Access)
def access(tenant_id: UUID, request: Request, identity: CurrentUser, database: Data) -> Access:
    can_manage = authorize(database, identity, tenant_id)
    return Access(
        configured=getattr(request.app.state, "cotacao", None) is not None, can_manage=can_manage,
    )


@router.get("/stats")
def stats(tenant_id: UUID, request: Request, identity: CurrentUser, database: Data):
    return forward(request, tenant_id, identity, database, "GET", "/stats")


@router.get("/conversations")
def conversations(tenant_id: UUID, request: Request, identity: CurrentUser, database: Data):
    return forward(request, tenant_id, identity, database, "GET", "/conversations", timeout=30)


@router.get("/labels")
def labels(tenant_id: UUID, request: Request, identity: CurrentUser, database: Data):
    return forward(request, tenant_id, identity, database, "GET", "/labels")


@router.get("/conversations/{phone}")
def conversation(
    tenant_id: UUID, phone: Phone, request: Request, identity: CurrentUser, database: Data,
):
    return forward(request, tenant_id, identity, database, "GET", f"/conversations/{phone}")


@router.get("/conversations/{phone}/mode")
def conversation_mode(
    tenant_id: UUID, phone: Phone, request: Request, identity: CurrentUser, database: Data,
):
    return forward(request, tenant_id, identity, database, "GET", f"/conversations/{phone}/mode")


@router.put("/conversations/{phone}/mode")
def set_conversation_mode(
    tenant_id: UUID, phone: Phone, body: JsonBody, request: Request, identity: CurrentUser,
    database: Data,
):
    return forward(
        request, tenant_id, identity, database, "PUT", f"/conversations/{phone}/mode", body=body,
    )


@router.post("/conversations/{phone}/send")
def send_message(
    tenant_id: UUID, phone: Phone, body: JsonBody, request: Request, identity: CurrentUser,
    database: Data,
):
    return forward(
        request, tenant_id, identity, database, "POST", f"/conversations/{phone}/send", body=body,
    )


@router.post("/conversations/{phone}/complete")
def complete_quotation(
    tenant_id: UUID, phone: Phone, request: Request, identity: CurrentUser, database: Data,
):
    return forward(request, tenant_id, identity, database, "POST", f"/conversations/{phone}/complete")


@router.get("/quotations")
def quotations(tenant_id: UUID, request: Request, identity: CurrentUser, database: Data):
    return forward(request, tenant_id, identity, database, "GET", "/quotations", timeout=30)


@router.get("/quotations/{cotacao_id}/pdf", response_class=Response)
def quotation_pdf(
    tenant_id: UUID, cotacao_id: QuoteId, request: Request, identity: CurrentUser, database: Data,
) -> Response:
    admin = authorize(database, identity, tenant_id)
    content = service(request).request(
        "GET", tenant_id, f"/quotations/{cotacao_id}/pdf", identity=identity, admin=admin,
        binary=True,
    )
    return Response(
        content, media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="Cotacao_{cotacao_id}.pdf"'},
    )


@router.get("/faq/topics")
def faq_topics(tenant_id: UUID, request: Request, identity: CurrentUser, database: Data):
    return forward(request, tenant_id, identity, database, "GET", "/faq/topics")


@router.post("/faq/topics")
def create_faq_topic(
    tenant_id: UUID, body: JsonBody, request: Request, identity: CurrentUser, database: Data,
):
    return forward(
        request, tenant_id, identity, database, "POST", "/faq/topics", write=True, body=body,
    )


@router.put("/faq/topics/{topic_id}")
def update_faq_topic(
    tenant_id: UUID, topic_id: TopicId, body: JsonBody, request: Request, identity: CurrentUser,
    database: Data,
):
    return forward(
        request, tenant_id, identity, database, "PUT", f"/faq/topics/{topic_id}", write=True,
        body=body,
    )


@router.delete("/faq/topics/{topic_id}")
def delete_faq_topic(
    tenant_id: UUID, topic_id: TopicId, request: Request, identity: CurrentUser, database: Data,
):
    return forward(
        request, tenant_id, identity, database, "DELETE", f"/faq/topics/{topic_id}", write=True,
    )


@router.get("/bot/schedule")
def bot_schedule(tenant_id: UUID, request: Request, identity: CurrentUser, database: Data):
    return forward(request, tenant_id, identity, database, "GET", "/bot/schedule")


@router.put("/bot/schedule")
def save_bot_schedule(
    tenant_id: UUID, body: JsonBody, request: Request, identity: CurrentUser, database: Data,
):
    return forward(
        request, tenant_id, identity, database, "PUT", "/bot/schedule", write=True, body=body,
    )


@router.get("/swissre/rules")
def swissre_rules(tenant_id: UUID, request: Request, identity: CurrentUser, database: Data):
    return forward(request, tenant_id, identity, database, "GET", "/swissre/rules")


@router.put("/swissre/rules")
def save_swissre_rules(
    tenant_id: UUID, body: JsonBody, request: Request, identity: CurrentUser, database: Data,
):
    return forward(
        request, tenant_id, identity, database, "PUT", "/swissre/rules", write=True, body=body,
    )


@router.get("/delivery")
def delivery(tenant_id: UUID, request: Request, identity: CurrentUser, database: Data):
    return forward(request, tenant_id, identity, database, "GET", "/delivery")


@router.put("/delivery")
def save_delivery(
    tenant_id: UUID, body: JsonBody, request: Request, identity: CurrentUser, database: Data,
):
    return forward(request, tenant_id, identity, database, "PUT", "/delivery", write=True, body=body)


@router.get("/delivery/template", response_class=Response)
def delivery_template(
    tenant_id: UUID, request: Request, identity: CurrentUser, database: Data,
) -> Response:
    admin = authorize(database, identity, tenant_id)
    content = service(request).request(
        "GET", tenant_id, "/delivery/template", identity=identity, admin=admin, binary=True,
        timeout=30,
    )
    return Response(
        content, media_type=DOCX,
        headers={"Content-Disposition": 'attachment; filename="modelo-cotacao.docx"'},
    )


@router.put("/delivery/template")
async def save_delivery_template(
    tenant_id: UUID, request: Request, identity: CurrentUser, database: Data,
):
    """Template Word enviado como o próprio arquivo (corpo binário), com o nome em ?filename=.

    O nome vai na URL e não num cabeçalho próprio: o CORS da API só libera os cabeçalhos padrão.
    """
    content = await request.body()
    if not content:
        raise HTTPException(422, "Envie um arquivo Word (.docx).")
    if len(content) > TEMPLATE_LIMIT:
        raise HTTPException(413, "Envie um arquivo Word (.docx) de até 10 MB.")
    filename = request.query_params.get("filename", "")[:300]
    admin = await run_in_threadpool(authorize, database, identity, tenant_id, write=True)
    return await run_in_threadpool(
        partial(
            service(request).request, "PUT", tenant_id, "/delivery/template", identity=identity,
            admin=admin, content=content, timeout=60,
            extra_headers={"Content-Type": DOCX, "X-Filename": quote(filename)},
        )
    )
