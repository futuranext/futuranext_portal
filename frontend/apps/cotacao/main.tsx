// Portal de cotações da Equinos Seguros dentro da FuturaNext (/portal/cotacao-seguros).
//
// Antes de montar as telas: sessão da aba, troca de senha inicial e MFA (aal2) resolvidos no portal,
// empresa escolhida com a ferramenta cotacao-seguros liberada para o usuário.
import React from 'react'
import ReactDOM from 'react-dom/client'
import { auth, session } from '../../js/client.js'
import App from './App'
import { setTenant, toolPath } from './lib/api'
import type { Workspace } from './contexts/AuthContext'

declare const __FUTURANEXT_PUBLIC_CONFIG__: { apiBase: string; supabaseUrl: string; supabaseKey: string }

const RETURN_KEY = 'futuranext-return'
const root = document.getElementById('root')!

function message(text: string, link?: [string, string]) {
  const box = document.createElement('div')
  box.className = 'min-h-screen flex flex-col gap-4 items-center justify-center bg-slate-50 text-slate-700 p-8 text-center'
  const paragraph = document.createElement('p')
  paragraph.textContent = text
  box.append(paragraph)
  if (link) {
    const anchor = document.createElement('a')
    anchor.href = link[0]
    anchor.textContent = link[1]
    anchor.className = 'px-4 py-2 rounded-lg bg-primary-600 text-white font-medium'
    box.append(anchor)
  }
  root.replaceChildren(box)
}

async function call(path: string, token: string) {
  const config = __FUTURANEXT_PUBLIC_CONFIG__
  return fetch(path.startsWith('http') ? path : `${config.apiBase}/api/v1${path}`, {
    headers: { Accept: 'application/json', Authorization: `Bearer ${token}` },
    credentials: 'omit', cache: 'no-store', redirect: 'error', referrerPolicy: 'no-referrer',
  })
}

async function start() {
  if (!auth) {
    message('O acesso à conta está aguardando configuração pela equipe da FuturaNext.')
    return
  }
  const current = await session()
  if (!current) {
    try {
      sessionStorage.setItem(RETURN_KEY, location.pathname + location.search + location.hash)
    } catch { /* sem armazenamento: volta para o portal depois do login */ }
    location.replace('/login')
    return
  }
  auth.onAuthStateChange((event: string, value: unknown) => {
    if (event === 'SIGNED_OUT' || (event === 'TOKEN_REFRESHED' && !value)) location.replace('/login')
  })

  const contextResponse = await call('/auth/context', current.access_token)
  const context = contextResponse.ok ? await contextResponse.json() : null
  if (!context || context.aal !== 'aal2') {
    // Troca de senha inicial e verificação em duas etapas são feitas nas telas do portal.
    message('Conclua o acesso ao portal (senha e verificação em duas etapas) para abrir as cotações.',
      ['/portal', 'Ir para o portal'])
    return
  }

  const organizations: { id: string; name: string }[] = context.organizations ?? []
  const requested = new URL(location.href).searchParams.get('empresa')
  let saved: string | null = null
  try {
    saved = sessionStorage.getItem(`futuranext-organization:${context.user_id}`)
  } catch { /* sem armazenamento */ }
  const order = [requested, saved, ...organizations.map((org) => org.id)]
    .filter((id, index, list): id is string => !!id && list.indexOf(id) === index)
    .filter((id) => organizations.some((org) => org.id === id))

  for (const id of order) {
    setTenant(id)
    const access = await call(toolPath(''), current.access_token)
    if (!access.ok) continue
    const { can_manage: canManage, configured } = await access.json()
    if (!configured) {
      message('O portal de cotações ainda está sendo configurado pela FuturaNext.', ['/portal', 'Voltar ao portal'])
      return
    }
    try {
      sessionStorage.setItem(`futuranext-organization:${context.user_id}`, id)
    } catch { /* sem armazenamento */ }
    const metadata = current.user?.user_metadata ?? {}
    const name = typeof metadata.full_name === 'string' && metadata.full_name.trim()
      ? metadata.full_name.trim() : (current.user?.email ?? 'Agente')
    const workspace: Workspace = {
      tenantId: id,
      tenantName: organizations.find((org) => org.id === id)?.name ?? '',
      user: { email: current.user?.email ?? '', name, role: canManage ? 'admin' : 'agent' },
    }
    document.title = 'Portal de cotações · FuturaNext'
    ReactDOM.createRoot(root).render(
      <React.StrictMode>
        <App workspace={workspace} />
      </React.StrictMode>,
    )
    return
  }
  message('O portal de cotações não está liberado para o seu perfil nesta empresa.', ['/portal/produtos', 'Ver ferramentas'])
}

start().catch(() => message('Não foi possível carregar o portal de cotações. Tente novamente.', ['/portal', 'Voltar ao portal']))
