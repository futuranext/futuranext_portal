import React, { useCallback, useEffect, useMemo, useState } from 'react'
import { Link } from 'wouter'
import Layout from '../components/Layout'
import { Search, RefreshCw, MessageSquare, Clock, ChevronRight, X, Tag } from 'lucide-react'
import { LabelList } from '../components/Labels'
import type { WhatsAppLabel } from '../components/Labels'
import { portalFetch } from '../lib/api'

type Filter = 'all' | 'bot' | 'human' | 'waiting' | 'completed' | 'today'

interface Conversation {
  phone: string
  phone_display: string
  name?: string
  last_message: string
  last_timestamp: string | null
  message_count: number
  needs_human: boolean
  has_bot_response?: boolean
  has_human_response: boolean
  quotation_completed?: boolean
  has_message_today?: boolean
  status?: string
  attendance_mode?: 'bot' | 'human'
  labels?: WhatsAppLabel[]
}

const filters: { id: Filter; label: string }[] = [
  { id: 'all', label: 'Todas' },
  { id: 'bot', label: 'Bot' },
  { id: 'human', label: 'Atendimento humano' },
  { id: 'waiting', label: 'Aguardando' },
  { id: 'completed', label: 'Cotações concluídas' },
  { id: 'today', label: 'Hoje' },
]

function initialLabel(): string {
  return new URLSearchParams(window.location.search).get('etiqueta') || ''
}

function initialFilter(): Filter {
  const value = new URLSearchParams(window.location.search).get('filter') || 'all'
  return filters.some((f) => f.id === value) ? value as Filter : 'all'
}

function fmtDate(iso: string | null): string {
  if (!iso) return 'Sem data'
  const d = new Date(iso)
  if (isNaN(d.getTime())) return 'Sem data'
  return d.toLocaleString('pt-BR', {
    timeZone: 'America/Sao_Paulo', day: '2-digit', month: '2-digit',
    year: 'numeric', hour: '2-digit', minute: '2-digit',
  })
}

export default function Conversations() {
  const [list, setList] = useState<Conversation[]>([])
  const [search, setSearch] = useState('')
  const [filter, setFilter] = useState<Filter>(initialFilter)
  const [label, setLabel] = useState<string>(initialLabel)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')

  const load = useCallback(async () => {
    try {
      const r = await portalFetch('/api/conversations')
      if (!r.ok) throw new Error(`Erro HTTP ${r.status}`)
      const data = await r.json()
      setList(Array.isArray(data) ? data : [])
      setError('')
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : 'Não foi possível carregar conversas')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    load()
    const interval = setInterval(load, 15000)
    return () => clearInterval(interval)
  }, [load])

  // Etiquetas presentes nas conversas carregadas (as do WhatsApp Business do número da empresa).
  const labels = useMemo(() => {
    const found = new Map<string, WhatsAppLabel>()
    list.forEach((c) => (c.labels || []).forEach((item) => found.set(item.id, item)))
    return [...found.values()].sort((a, b) => a.name.localeCompare(b.name, 'pt-BR'))
  }, [list])

  const selected = useMemo(() => list.filter((c) => {
    if (label && !(c.labels || []).some((item) => item.id === label)) return false
    if (filter === 'bot') return !!c.has_bot_response
    if (filter === 'human') return !!c.has_human_response
    if (filter === 'waiting') return !!c.needs_human
    if (filter === 'completed') return !!c.quotation_completed
    if (filter === 'today') return !!c.has_message_today
    return true
  }), [list, filter, label])

  const filtered = useMemo(() => selected.filter((c) => {
    const needle = search.toLocaleLowerCase('pt-BR').trim()
    return !needle || [c.phone, c.phone_display, c.name || '', c.last_message || '', ...(c.labels || []).map((item) => item.name)]
      .some((v) => v.toLocaleLowerCase('pt-BR').includes(needle))
  }), [selected, search])

  function remember(name: string, value: string) {
    const url = new URL(window.location.href)
    if (value) url.searchParams.set(name, value)
    else url.searchParams.delete(name)
    window.history.replaceState({}, '', url.pathname + url.search + url.hash)
  }

  function changeFilter(next: Filter) {
    setFilter(next)
    remember('filter', next)
  }

  function changeLabel(next: string) {
    setLabel(next)
    remember('etiqueta', next)
  }

  return (
    <Layout title="Conversas" subtitle="Central de atendimento WhatsApp • atualização a cada 15 segundos">
      <section className="bg-white rounded-xl border border-slate-200 shadow-sm overflow-hidden">
        <div className="p-4 border-b border-slate-100 flex flex-col lg:flex-row gap-3 lg:items-center justify-between">
          <div className="relative flex-1 max-w-xl">
            <Search size={18} className="absolute left-3 top-1/2 -translate-y-1/2 text-slate-400" />
            <input
              type="search"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Buscar contato, telefone ou mensagem..."
              className="w-full pl-10 pr-10 py-3 border border-slate-200 rounded-lg text-sm focus:ring-2 focus:ring-primary-500 outline-none"
            />
            {search && <button type="button" onClick={() => setSearch('')} aria-label="Limpar busca" className="absolute right-3 top-1/2 -translate-y-1/2 text-slate-400"><X size={18} /></button>}
          </div>
          <button type="button" onClick={() => { setLoading(true); load() }} className="flex items-center gap-2 px-4 py-2.5 bg-slate-50 border border-slate-200 rounded-lg text-sm hover:bg-slate-100">
            <RefreshCw size={16} className={loading ? 'animate-spin' : ''} /> Atualizar
          </button>
        </div>
        <div className="flex flex-wrap gap-2 p-4 border-b border-slate-100" aria-label="Filtrar conversas">
          {filters.map((f) => (
            <button key={f.id} type="button" onClick={() => changeFilter(f.id)}
              className={`px-3 py-2 rounded-full text-xs font-medium border transition-colors ${filter === f.id ? 'bg-primary-600 border-primary-600 text-white' : 'bg-white border-slate-200 text-slate-600 hover:bg-slate-50'}`}>
              {f.label}
            </button>
          ))}
          {(labels.length > 0 || label) && (
            <label className="flex items-center gap-2 ml-auto text-xs text-slate-600">
              <Tag size={14} aria-hidden="true" />
              <span>Etiqueta do WhatsApp</span>
              <select value={label} onChange={(e) => changeLabel(e.target.value)}
                className="px-2 py-1.5 border border-slate-200 rounded-lg bg-white text-xs focus:ring-2 focus:ring-primary-500 outline-none">
                <option value="">Todas</option>
                {labels.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
                {label && !labels.some((item) => item.id === label) && <option value={label}>Etiqueta removida</option>}
              </select>
            </label>
          )}
        </div>
        <div className="px-4 py-3 bg-slate-50 text-xs text-slate-600">{filtered.length} conversa(s) encontrada(s)</div>
        {error && <p className="p-4 text-red-700 bg-red-50 text-sm">{error}</p>}
        {loading && list.length === 0 ? (
          <div className="py-16 text-center text-slate-500">Carregando conversas...</div>
        ) : filtered.length === 0 ? (
          <div className="py-16 text-center text-slate-500"><MessageSquare className="mx-auto mb-2 opacity-40" size={36} /> Nenhuma conversa encontrada</div>
        ) : (
          <div className="divide-y divide-slate-100 max-h-[70vh] overflow-y-auto">
            {filtered.map((c) => (
              <Link key={c.phone} href={`/conversations/${encodeURIComponent(c.phone)}`}>
                <div className="flex items-center gap-4 p-4 hover:bg-slate-50 cursor-pointer transition-all">
                  <div className="w-12 h-12 rounded-full bg-green-100 text-green-700 font-semibold flex items-center justify-center flex-shrink-0">
                    {(c.name || c.phone_display).slice(0, 2).toLocaleUpperCase('pt-BR')}
                  </div>
                  <div className="flex-1 min-w-0">
                    <div className="flex items-center gap-2 flex-wrap">
                      <span className="font-medium text-slate-900">{c.name || c.phone_display}</span>
                      {c.name && <span className="text-xs text-slate-400">{c.phone_display}</span>}
                      {c.attendance_mode === 'human' && <span className="px-2 py-0.5 bg-amber-100 text-amber-900 rounded-full text-xs font-semibold">Humano ativo · Bot pausado</span>}
                      {c.needs_human && c.attendance_mode !== 'human' && <span className="px-2 py-0.5 bg-amber-100 text-amber-700 rounded-full text-xs">Aguardando humano</span>}
                      {!c.needs_human && c.has_human_response && <span className="px-2 py-0.5 bg-blue-50 text-blue-700 rounded-full text-xs">Atendido</span>}
                      {c.quotation_completed && <span className="px-2 py-0.5 bg-green-50 text-green-700 rounded-full text-xs">Cotação concluída</span>}
                      <LabelList labels={c.labels} />
                    </div>
                    <p className="text-sm text-slate-500 truncate mt-1">{c.last_message || 'Sem mensagens'}</p>
                  </div>
                  <div className="text-right text-xs text-slate-400 flex-shrink-0">
                    <p className="flex items-center justify-end gap-1"><Clock size={12} /> {fmtDate(c.last_timestamp)}</p>
                    <p className="mt-2">{c.message_count} mensagens</p>
                  </div>
                  <ChevronRight size={17} className="text-slate-300 flex-shrink-0" />
                </div>
              </Link>
            ))}
          </div>
        )}
      </section>
      <p className="mt-3 text-xs text-slate-500">Uma conversa pode contar como atendida pelo bot e pelo humano. Os indicadores não são parcelas exclusivas do total.</p>
    </Layout>
  )
}
