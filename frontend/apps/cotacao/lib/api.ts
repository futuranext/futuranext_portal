// Chamadas do portal de cotações à API da FuturaNext.
//
// As telas vieram do portal Equinos, que usava fetch('/api/...') com cookie de sessão. portalFetch
// mantém o mesmo contrato (devolve um Response), mas envia o token da sessão FuturaNext (MFA) para
// /api/v1/tenants/{empresa}/tools/cotacao-seguros/... e expõe a mensagem de erro da API em
// `error`/`message`, campos que as telas já exibem.
import { session } from '../../../js/client.js'

declare const __FUTURANEXT_PUBLIC_CONFIG__: { apiBase: string; supabaseUrl: string; supabaseKey: string }

const config = __FUTURANEXT_PUBLIC_CONFIG__
let tenantId = ''

export function setTenant(id: string): void {
  tenantId = id
}

export function toolPath(path: string): string {
  const suffix = path.replace(/^\/api(?=\/|$)/, '')
  return `${config.apiBase}/api/v1/tenants/${encodeURIComponent(tenantId)}/tools/cotacao-seguros${suffix}`
}

const statusMessages: Record<number, string> = {
  401: 'Sua sessão expirou. Entre novamente para continuar.',
  403: 'Seu perfil não tem permissão para esta operação.',
  404: 'O registro não foi encontrado ou está fora do seu acesso.',
  413: 'O conteúdo enviado ultrapassa o tamanho permitido.',
  422: 'Confira os dados informados.',
  429: 'Muitas solicitações em pouco tempo. Aguarde alguns instantes.',
}

export async function portalFetch(path: string, init: RequestInit = {}): Promise<Response> {
  const current = await session()
  if (!current) {
    location.replace('/login')
    throw new Error(statusMessages[401])
  }
  const headers = new Headers(init.headers)
  headers.set('Authorization', `Bearer ${current.access_token}`)
  if (!headers.has('Accept')) headers.set('Accept', 'application/json')
  let response: Response
  try {
    response = await fetch(toolPath(path), {
      ...init, headers, credentials: 'omit', cache: 'no-store', redirect: 'error', referrerPolicy: 'no-referrer',
    })
  } catch {
    throw new Error('Não foi possível conectar ao serviço. Confira sua conexão e tente novamente.')
  }
  if (response.ok) return response
  let detail = statusMessages[response.status] ?? 'O serviço está indisponível. Tente novamente em instantes.'
  try {
    const body = await response.clone().json()
    if (typeof body?.detail === 'string' && body.detail.length <= 300) detail = body.detail
  } catch { /* corpo sem JSON */ }
  return new Response(JSON.stringify({ success: false, error: detail, message: detail, detail }), {
    status: response.status, headers: { 'Content-Type': 'application/json' },
  })
}

export async function apiJson<T>(path: string, init: RequestInit = {}): Promise<T> {
  const response = await portalFetch(path, init)
  const body = await response.json()
  if (!response.ok) throw new Error(body.error)
  return body as T
}

// Abre um PDF protegido: a aba é aberta no clique (sem bloqueio de pop-up) e recebe o arquivo depois.
export async function openProtectedFile(path: string, filename: string): Promise<void> {
  const target = window.open('', '_blank')
  try {
    const response = await portalFetch(path, { headers: { Accept: 'application/pdf' } })
    if (!response.ok) throw new Error((await response.json()).error)
    const url = URL.createObjectURL(await response.blob())
    if (target) {
      target.location.href = url
    } else {
      const link = document.createElement('a')
      link.href = url
      link.download = filename
      link.click()
    }
    setTimeout(() => URL.revokeObjectURL(url), 60_000)
  } catch (error) {
    target?.close()
    throw error
  }
}

// Navegação interna: as rotas ficam no fragmento (#/conversations) e os filtros na query da página.
export function goTo(route: string, params: Record<string, string> = {}): void {
  const url = new URL(location.href)
  for (const [key, value] of Object.entries(params)) url.searchParams.set(key, value)
  url.hash = route
  location.assign(url.pathname + url.search + url.hash)
}
