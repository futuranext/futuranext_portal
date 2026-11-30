import React, { useEffect, useMemo, useRef, useState } from 'react'
import { Link } from 'wouter'
import { ArrowLeft, Send, CheckCircle, Search, X, FileText, Paperclip, User, Bot, Clock, Tag } from 'lucide-react'
import { LabelList } from '../components/Labels'
import type { WhatsAppLabel } from '../components/Labels'
import { openProtectedFile, portalFetch } from '../lib/api'

type Attachment = {
  filename: string
  url: string
  mime_type?: string
  cotacao_id?: string
  type?: string
}

type Message = {
  sender: string
  message: string
  timestamp: string | null
  attachment?: Attachment | null
  message_type?: string
}

type ConvData = {
  phone: string
  phone_display: string
  messages: Message[]
  client_data: Record<string, unknown> | null
  files?: Attachment[]
  attendance_mode?: 'bot' | 'human'
  labels?: WhatsAppLabel[]
  labels_available?: boolean
}

type Props = { phone: string }

const quickReplies = [
  'Olá! Como posso ajudar?',
  'Vou verificar isso para você.',
  'Sua cotação está sendo processada.',
  'Por favor, aguarde um momento.',
  'Obrigado pelo contato!',
]

function datetime(iso: string | null, dateOnly = false): string {
  if (!iso) return 'Data não informada'
  const d = new Date(iso)
  if (isNaN(d.getTime())) return 'Data não informada'
  const options: Intl.DateTimeFormatOptions = {
    timeZone: 'America/Sao_Paulo', day: '2-digit', month: '2-digit', year: 'numeric',
    ...(dateOnly ? {} : { hour: '2-digit', minute: '2-digit', second: '2-digit' }),
  }
  return d.toLocaleString('pt-BR', options)
}

// O WhatsApp guarda a formatacao original (*negrito*, _italico_, ~riscado~).
// Renderizar com componentes React evita executar HTML enviado pelo contato.
const WHATSAPP_MARKUP = /(```[\s\S]+?```|\*[^*\n]+\*|_[^_\n]+_|~[^~\n]+~|`[^`\n]+`)/g
function renderWhatsAppText(value: string): React.ReactNode[] {
  return String(value || '').split(WHATSAPP_MARKUP).filter(Boolean).map((part, i) => {
    if (part.startsWith('```') && part.endsWith('```')) {
      return <code key={i} className="font-mono text-xs bg-black/10 rounded px-1">{part.slice(3, -3)}</code>
    }
    if (part.startsWith('*') && part.endsWith('*')) return <strong key={i}>{part.slice(1, -1)}</strong>
    if (part.startsWith('_') && part.endsWith('_')) return <em key={i}>{part.slice(1, -1)}</em>
    if (part.startsWith('~') && part.endsWith('~')) return <s key={i}>{part.slice(1, -1)}</s>
    if (part.startsWith('`') && part.endsWith('`')) return <code key={i} className="font-mono bg-black/10 rounded px-1">{part.slice(1, -1)}</code>
    return <React.Fragment key={i}>{part}</React.Fragment>
  })
}

// Arquivos da cotação são servidos pela API da FuturaNext (com o token da sessão), nunca por URL externa.
function safeFileUrl(url?: string): string | null {
  return url && /^\/quotations\/[A-Za-z0-9_-]{1,80}\/pdf$/.test(url) ? url : null
}

function FileButton({ url, filename, className, title, children }: {
  url: string; filename: string; className: string; title?: string; children: React.ReactNode
}) {
  const [error, setError] = useState('')
  return (
    <>
      <button type="button" title={title} className={`${className} w-full text-left`}
        onClick={() => { setError(''); openProtectedFile(url, filename).catch((e) => setError(e instanceof Error ? e.message : 'Não foi possível abrir o PDF')) }}>
        {children}
      </button>
      {error && <span role="alert" className="block text-xs text-red-700 mt-1">{error}</span>}
    </>
  )
}

export default function ConversationDetail({ phone }: Props) {
  const [data, setData] = useState<ConvData | null>(null)
  const [msg, setMsg] = useState('')
  const [search, setSearch] = useState('')
  const [showSearch, setShowSearch] = useState(false)
  const [sending, setSending] = useState(false)
  const [completing, setCompleting] = useState(false)
  const [changingMode, setChangingMode] = useState(false)
  const [alert, setAlert] = useState<{ type: string; text: string } | null>(null)
  const chatEnd = useRef<HTMLDivElement>(null)

  const load = async () => {
    try {
      const r = await portalFetch(`/api/conversations/${encodeURIComponent(phone)}`)
      if (!r.ok) throw new Error(`Erro HTTP ${r.status}`)
      const body: ConvData = await r.json()
      setData(body)
    } catch (e) {
      setAlert({ type: 'err', text: e instanceof Error ? e.message : 'Erro ao carregar a conversa' })
    }
  }

  useEffect(() => {
    setData(null)
    load()
    const timer = setInterval(load, 10000)
    return () => clearInterval(timer)
  }, [phone])

  useEffect(() => {
    if (!search.trim()) chatEnd.current?.scrollIntoView({ behavior: 'smooth' })
  }, [data?.messages.length, search])

  const visibleMessages = useMemo(() => {
    const term = search.trim().toLocaleLowerCase('pt-BR')
    if (!term) return data?.messages || []
    return (data?.messages || []).filter((m) =>
      [m.message, m.sender, m.attachment?.filename || ''].some((s) => String(s || '').toLocaleLowerCase('pt-BR').includes(term))
    )
  }, [data, search])

  const sendMsg = async (text: string) => {
    if (!text.trim() || sending) return
    setSending(true)
    try {
      const res = await portalFetch(`/api/conversations/${encodeURIComponent(phone)}/send`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ message: text }),
      })
      const response = await res.json()
      if (!res.ok || !response.success) throw new Error(response.message || response.error || 'Erro ao enviar')
      setMsg('')
      setAlert({ type: 'ok', text: 'Mensagem enviada' })
      await load()
    } catch (e) {
      setAlert({ type: 'err', text: e instanceof Error ? e.message : 'Erro de conexão' })
    } finally {
      setSending(false)
    }
  }

  const setAttendanceMode = async () => {
    if (!data || changingMode) return
    const next = data.attendance_mode === 'human' ? 'bot' : 'human'
    if (next === 'bot' && !window.confirm('Reativar o bot? A proxima mensagem do cliente iniciara o fluxo automatico pelo menu inicial.')) return
    if (next === 'human' && !window.confirm('Assumir atendimento humano? O bot deixara de responder automaticamente neste numero.')) return
    setChangingMode(true)
    try {
      const res = await portalFetch(`/api/conversations/${encodeURIComponent(phone)}/mode`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ mode: next }),
      })
      const body = await res.json()
      if (!res.ok || !body.success) throw new Error(body.error || 'Nao foi possivel mudar o modo')
      setData((previous) => previous ? { ...previous, attendance_mode: body.mode } : previous)
      setAlert({ type: 'ok', text: next === 'human'
        ? 'Atendimento humano ativo. O bot nao respondera as proximas mensagens.'
        : 'Bot reativado. Proxima mensagem inicia o menu automatico.' })
    } catch (e) {
      setAlert({ type: 'err', text: e instanceof Error ? e.message : 'Falha ao alterar atendimento' })
    } finally {
      setChangingMode(false)
    }
  }

  const complete = async () => {
    if (!window.confirm('Finalizar cotação para este cliente?')) return
    setCompleting(true)
    try {
      const res = await portalFetch(`/api/conversations/${encodeURIComponent(phone)}/complete`, {
        method: 'POST',
      })
      const body = await res.json()
      if (!res.ok || !body.success) throw new Error(body.message || body.error || 'Erro ao finalizar')
      setAlert({ type: 'ok', text: 'Cotação finalizada' })
      await load()
    } catch (e) {
      setAlert({ type: 'err', text: e instanceof Error ? e.message : 'Erro de conexão' })
    } finally {
      setCompleting(false)
    }
  }

  if (!data) {
    return <div className="min-h-screen flex items-center justify-center bg-slate-100 text-slate-600">Carregando conversa...</div>
  }

  let previousDay = ''
  return (
    <div className="h-screen flex bg-[#e9edef] overflow-hidden">
      <main className="flex-1 flex flex-col min-w-0">
        <header className="bg-[#f0f2f5] border-b border-slate-200 p-3 md:px-6 flex items-center gap-3">
          <Link href="/conversations">
            <div className="p-2 hover:bg-slate-200 rounded-full cursor-pointer" aria-label="Voltar"><ArrowLeft size={20} /></div>
          </Link>
          <div className="w-11 h-11 rounded-full bg-green-200 text-green-900 flex items-center justify-center font-semibold">{data.phone_display.slice(-2)}</div>
          <div className="flex-1 min-w-0">
            <h2 className="font-semibold text-slate-800 truncate">{data.phone_display}</h2>
            <p className="text-xs text-slate-500">{data.messages.length} mensagens • fuso São Paulo</p>
            {(data.labels || []).length > 0 && <div className="mt-1"><LabelList labels={data.labels} /></div>}
          </div>
          <div className="flex items-center gap-2 flex-wrap justify-end">
            <span className={`hidden md:inline-flex px-2.5 py-1 rounded-full text-xs font-medium ${data.attendance_mode === 'human' ? 'bg-amber-100 text-amber-900' : 'bg-sky-100 text-sky-800'}`}>
              {data.attendance_mode === 'human' ? 'Humano ativo · Bot pausado' : 'Bot ativo'}
            </span>
            <button type="button" onClick={setAttendanceMode} disabled={changingMode}
              className={`px-3 py-2 rounded-lg text-sm font-semibold text-white disabled:opacity-50 ${data.attendance_mode === 'human' ? 'bg-sky-600 hover:bg-sky-700' : 'bg-amber-600 hover:bg-amber-700'}`}
              title={data.attendance_mode === 'human' ? 'Devolver conversa ao bot' : 'Pausar bot e assumir conversa'}>
              {changingMode ? 'Salvando...' : data.attendance_mode === 'human' ? 'Ativar bot' : 'Assumir atendimento'}
            </button>
          </div>
          <button type="button" onClick={() => { setShowSearch(!showSearch); if (showSearch) setSearch('') }} title="Pesquisar na conversa" className="p-2 hover:bg-slate-200 rounded-full"><Search size={20} /></button>
          <button type="button" onClick={complete} disabled={completing} className="hidden sm:flex items-center gap-2 px-3 py-2 bg-green-600 text-white rounded-lg text-sm hover:bg-green-700 disabled:opacity-50">
            <CheckCircle size={16} /> {completing ? 'Finalizando...' : 'Finalizar cotação'}
          </button>
        </header>

        {showSearch && (
          <div className="p-3 bg-white border-b border-slate-200 flex items-center gap-2">
            <Search size={18} className="text-slate-400" />
            <input autoFocus value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Buscar mensagens ou arquivos neste chat..." className="flex-1 outline-none text-sm" />
            <span className="text-xs text-slate-500">{visibleMessages.length} resultado(s)</span>
            <button type="button" onClick={() => { setSearch(''); setShowSearch(false) }} aria-label="Fechar pesquisa"><X size={18} /></button>
          </div>
        )}

        {alert && <div className={`px-4 py-2 text-sm ${alert.type === 'ok' ? 'bg-green-50 text-green-700' : 'bg-red-50 text-red-700'}`}>{alert.text}</div>}
        {data.attendance_mode === 'human' && (
          <div className="px-4 py-2 text-sm border-b border-amber-200 bg-amber-50 text-amber-900">
            Atendimento humano ativo: as mensagens recebidas continuam no historico, mas o bot nao respondera. Use o campo abaixo para responder.
          </div>
        )}

        <div className="flex-1 overflow-y-auto p-3 md:p-6 space-y-2 bg-[#efeae2]">
          {visibleMessages.length === 0 && <p className="text-center text-slate-500 text-sm py-8">Nenhuma mensagem encontrada.</p>}
          {visibleMessages.map((m, index) => {
            const day = datetime(m.timestamp, true)
            const showDay = day !== previousDay
            previousDay = day
            const outgoing = m.sender === 'bot' || m.sender === 'agent' || m.sender === 'human'
            const bubbleColor = m.sender === 'bot' ? 'bg-[#d7eaff]' : outgoing ? 'bg-[#d9fdd3]' : 'bg-white'
            const fileUrl = safeFileUrl(m.attachment?.url)
            // Vincula o PDF gravado no banco à mensagem real de conclusão.
            const numeroCotacao = m.sender === 'bot'
              ? m.message?.match(/Cota(?:ç|c)(?:ã|a)o\s*#\s*(\d{5,30})\s+conclu(?:í|i)da\s+com\s+sucesso/i)?.[1]
              : undefined
            const pdfDaCotacao = numeroCotacao
              ? (data.files || []).find((f) => String(f.cotacao_id) === numeroCotacao)
              : undefined
            const pdfUrl = safeFileUrl(pdfDaCotacao?.url)
            return (
              <React.Fragment key={`${m.timestamp || 'nd'}-${index}`}>
                {showDay && <div className="flex justify-center py-3"><span className="bg-white/90 shadow-sm rounded-lg px-3 py-1.5 text-xs text-slate-600">{day}</span></div>}
                <div className={`flex ${outgoing ? 'justify-end' : 'justify-start'}`}>
                  <div className={`max-w-[88%] md:max-w-[72%] rounded-xl px-3 py-2 shadow-sm text-slate-800 ${bubbleColor}`}>
                    <div className="text-[11px] font-semibold text-slate-600 mb-1 flex gap-1 items-center">
                      {outgoing ? <Bot size={12} /> : <User size={12} />}
                      {m.sender === 'bot' ? 'Bot' : m.sender === 'agent' || m.sender === 'human' ? 'Atendente' : 'Cliente'}
                    </div>
                    {pdfUrl && (
                      <FileButton url={pdfUrl} filename={pdfDaCotacao?.filename || `Cotacao_${numeroCotacao}.pdf`}
                        className="mb-3 flex items-center gap-3 p-3 rounded-lg bg-white/70 hover:bg-white/90 border border-slate-200 text-blue-800"
                        title="Abrir PDF da cotação">
                        <FileText size={28} className="shrink-0 text-red-600" />
                        <span className="min-w-0 flex-1">
                          <span className="block break-all text-sm font-medium">{pdfDaCotacao?.filename || `Cotacao_${numeroCotacao}.pdf`}</span>
                          <span className="block text-xs text-slate-500">PDF da cotação · Abrir documento</span>
                        </span>
                      </FileButton>
                    )}
                    {m.message && <p className="whitespace-pre-wrap break-words text-sm leading-relaxed">{renderWhatsAppText(m.message)}</p>}
                    {fileUrl && fileUrl !== pdfUrl && <FileButton url={fileUrl} filename={m.attachment?.filename || 'anexo.pdf'} className="mt-2 flex items-center gap-2 bg-white/70 p-3 rounded-lg text-sm text-blue-700 hover:underline"><Paperclip size={17} />{m.attachment?.filename || 'Abrir anexo'}</FileButton>}
                    <div className="text-[10px] text-slate-500 text-right mt-2" title={datetime(m.timestamp)}>{datetime(m.timestamp)}</div>
                  </div>
                </div>
              </React.Fragment>
            )
          })}
          <div ref={chatEnd} />
        </div>

        <div className="bg-[#f0f2f5] border-t border-slate-200 p-3">
          <div className="flex gap-2 overflow-x-auto pb-3">
            {quickReplies.map((qr) => <button key={qr} type="button" onClick={() => sendMsg(qr)} className="flex-shrink-0 bg-white border border-slate-200 rounded-full text-xs px-3 py-1.5 hover:bg-slate-100">{qr}</button>)}
          </div>
          <form onSubmit={(e) => { e.preventDefault(); sendMsg(msg) }} className="flex gap-2 items-center">
            <input type="text" value={msg} onChange={(e) => setMsg(e.target.value)} placeholder="Digite uma mensagem" className="flex-1 bg-white px-4 py-3 rounded-lg outline-none border border-slate-200 focus:border-green-500 text-sm" />
            <button type="submit" disabled={sending || !msg.trim()} className="p-3 rounded-full bg-green-600 text-white hover:bg-green-700 disabled:opacity-50" aria-label="Enviar"><Send size={18} /></button>
          </form>
        </div>
      </main>

      <aside className="w-80 bg-white border-l border-slate-200 p-5 overflow-y-auto hidden lg:block">
        <h3 className="font-semibold text-slate-800 mb-3 flex items-center gap-2"><Tag size={16} /> Etiquetas do WhatsApp</h3>
        <div className="mb-6">
          {(data.labels || []).length > 0 ? <LabelList labels={data.labels} />
            : <p className="text-sm text-slate-500">{data.labels_available === false
              ? 'Etiquetas indisponíveis no momento.'
              : 'Nenhuma etiqueta neste contato.'}</p>}
          <p className="text-xs text-slate-400 mt-2">As etiquetas são as do WhatsApp Business do número da empresa.</p>
        </div>
        <h3 className="font-semibold text-slate-800 mb-3">Dados do cliente</h3>
        {data.client_data && Object.keys(data.client_data).length > 0 ? (
          <div className="space-y-2 mb-6">{Object.entries(data.client_data).map(([k, v]) => (
            <div key={k} className="bg-slate-50 rounded-lg p-3">
              <div className="text-xs text-slate-500">{k.replace(/_/g, ' ')}</div>
              <div className="text-sm font-medium break-words">{String(v)}</div>
            </div>
          ))}</div>
        ) : <p className="text-sm text-slate-500 mb-6">Sem cadastro complementar.</p>}
        <h3 className="font-semibold text-slate-800 mb-3 flex items-center gap-2"><FileText size={16} /> Arquivos da conversa</h3>
        {(data.files || []).length === 0 ? <p className="text-sm text-slate-500">Nenhum arquivo vinculado.</p> : (
          <div className="space-y-2">{(data.files || []).map((file, index) => {
            const url = safeFileUrl(file.url)
            return url ? <FileButton key={`${file.cotacao_id || file.filename}-${index}`} url={url} filename={file.filename} className="flex items-center gap-2 p-3 rounded-lg bg-slate-50 hover:bg-slate-100 text-sm text-blue-700"><FileText size={16} /><span className="break-all">{file.filename}</span></FileButton> : null
          })}</div>
        )}
        <p className="text-xs text-slate-400 mt-4">Os PDFs aparecem aqui somente quando o backend disponibiliza os metadados vinculados à cotação.</p>
      </aside>
    </div>
  )
}
