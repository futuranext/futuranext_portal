import React from 'react'
import { Plus, Trash2 } from 'lucide-react'

// Campanhas de desconto da SwissRe (swissre_rules.campanhas). O bot aplica a campanha quando a
// data da cotação (horário de Brasília) está no período e a cotação atende produto, aptidão, UF e LMI.

type Rules = Record<string, any>
export type Campaign = {
  id: string
  nome: string
  ativo: boolean
  dataInicio: string
  dataFim: string
  desconto: number | ''
  descontoMaximo: number | ''
  codAfinidade: string
  produtos: string[]
  utilizacoes: string[]
  ufs: string[]
  lmiMaximo: number | ''
  lmiSubscricao: number | ''
  aplicaEm: string[]
  observacoes: string
}

const UFS = ['AC', 'AL', 'AP', 'AM', 'BA', 'CE', 'DF', 'ES', 'GO', 'MA', 'MT', 'MS', 'MG', 'PA', 'PB', 'PR', 'PE', 'PI', 'RJ', 'RN', 'RS', 'RO', 'RR', 'SC', 'SP', 'SE', 'TO']
const REGIOES: { nome: string; ufs: string[] }[] = [
  { nome: 'Região 1', ufs: ['MG', 'RS', 'GO', 'MS', 'MT'] },
  { nome: 'Região 2', ufs: ['SP', 'PR', 'SC'] },
]

function newCampaign(): Campaign {
  return {
    id: crypto.randomUUID(), nome: 'Nova campanha', ativo: true, dataInicio: '', dataFim: '',
    desconto: '', descontoMaximo: '', codAfinidade: '', produtos: ['64014'], utilizacoes: [], ufs: [],
    lmiMaximo: '', lmiSubscricao: '', aplicaEm: ['novos', 'renovacoes'], observacoes: '',
  }
}

function today(): string {
  return new Date().toLocaleDateString('sv-SE', { timeZone: 'America/Sao_Paulo' })
}

function situation(c: Campaign): { label: string; className: string } {
  const now = today()
  if (!c.ativo) return { label: 'Desativada', className: 'bg-slate-100 text-slate-600' }
  if (!c.dataInicio || !c.dataFim) return { label: 'Sem período', className: 'bg-amber-50 text-amber-700' }
  if (now < c.dataInicio) return { label: 'Agendada', className: 'bg-sky-50 text-sky-700' }
  if (now > c.dataFim) return { label: 'Encerrada', className: 'bg-slate-100 text-slate-600' }
  return { label: 'Vigente', className: 'bg-green-50 text-green-700' }
}

export function campaignProblems(c: Campaign): string[] {
  const problems: string[] = []
  if (!c.dataInicio || !c.dataFim) problems.push('informe a data de início e a data fim')
  else if (c.dataFim < c.dataInicio) problems.push('a data fim é anterior à data de início')
  if (c.desconto === '' || Number(c.desconto) <= 0) problems.push('informe o desconto da campanha')
  if (!c.utilizacoes?.length) problems.push('selecione ao menos uma aptidão')
  if (!c.ufs?.length) problems.push('selecione ao menos uma UF')
  if (c.lmiMaximo !== '' && c.lmiSubscricao !== '' && Number(c.lmiSubscricao) < Number(c.lmiMaximo)) {
    problems.push('o LMI de subscrição deve ser maior que o LMI automático')
  }
  return problems
}

function brl(value: number | ''): string {
  return value === '' ? '—' : Number(value).toLocaleString('pt-BR', { style: 'currency', currency: 'BRL' })
}

function brDate(value: string): string {
  return value ? value.split('-').reverse().join('/') : '—'
}

// Aptidões: códigos de utilização da SwissRe, com os nomes já cadastrados nas abas Utilizações,
// Limites e Idades para facilitar a escolha.
function aptitudeOptions(rules: Rules): { code: string; label: string }[] {
  const names = new Map<string, Set<string>>()
  const add = (code: any, name: any) => {
    const key = String(code ?? '').trim()
    if (!/^\d+$/.test(key)) return // só códigos de utilização (a aba Idades tem chaves como minMeses)
    if (!names.has(key)) names.set(key, new Set())
    if (name) names.get(key)!.add(String(name).trim())
  }
  for (const [word, value] of Object.entries(rules.utilizacoesEquinos || {})) {
    const code = typeof value === 'object' && value ? (value as any).codigo ?? (value as any).valor : value
    add(code, word)
  }
  for (const section of ['limitesPorUtilizacao', 'idadePorUtilizacao']) {
    for (const [code, value] of Object.entries(rules[section] || {})) add(code, (value as any)?.descricao)
  }
  return [...names.entries()]
    .map(([code, set]) => ({ code, label: [...set].slice(0, 4).join(', ') }))
    .sort((a, b) => Number(a.code) - Number(b.code) || a.code.localeCompare(b.code))
}

type Props = {
  rules: Rules
  editing: boolean
  setRules: React.Dispatch<React.SetStateAction<Rules | null>>
}

export default function CampaignsTab({ rules, editing, setRules }: Props) {
  const campaigns: Campaign[] = Array.isArray(rules.campanhas) ? rules.campanhas : []
  const aptitudes = aptitudeOptions(rules)
  const products = Object.entries(rules.products || {}).map(([code, p]: [string, any]) => ({ code, label: p?.descricao || code }))

  function update(id: string, field: keyof Campaign, value: any) {
    setRules((prev) => prev && ({
      ...prev,
      campanhas: (prev.campanhas || []).map((c: Campaign) => (c.id === id ? { ...c, [field]: value } : c)),
    }))
  }

  function toggle(c: Campaign, field: 'utilizacoes' | 'ufs' | 'produtos' | 'aplicaEm', item: string) {
    const list = c[field] || []
    update(c.id, field, list.includes(item) ? list.filter((x) => x !== item) : [...list, item])
  }

  function addCampaign() {
    setRules((prev) => prev && ({ ...prev, campanhas: [...(prev.campanhas || []), newCampaign()] }))
  }

  function removeCampaign(c: Campaign) {
    if (!window.confirm(`Remover a campanha "${c.nome}"?`)) return
    setRules((prev) => prev && ({ ...prev, campanhas: (prev.campanhas || []).filter((x: Campaign) => x.id !== c.id) }))
  }

  const number = (v: string) => (v === '' ? '' : Number(v))

  return (
    <div className="bg-white rounded-xl shadow-sm border border-slate-200 p-6 space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <h2 className="text-lg font-semibold text-slate-900">Campanhas de desconto</h2>
          <p className="text-sm text-slate-500 mt-1 max-w-3xl">
            Durante o período da campanha, o bot usa o código de afinidade da campanha (ou o padrão da aba Geral) e soma o desconto da campanha
            ao Desconto/Agravo da aba Geral (contrato da corretora), até o desconto máximo total. Vale só para cotações
            que atendem o produto, a aptidão, a UF e o LMI cadastrados. Fora do período, nada muda.
          </p>
        </div>
        {editing && (
          <button type="button" onClick={addCampaign}
            className="flex items-center gap-2 px-4 py-2 rounded-lg bg-primary-600 text-white text-sm hover:bg-primary-700">
            <Plus size={16} /> Nova campanha
          </button>
        )}
      </div>

      {!campaigns.length && (
        <p className="text-sm text-slate-500 border border-dashed border-slate-300 rounded-lg p-6 text-center">
          Nenhuma campanha cadastrada. {editing ? 'Clique em "Nova campanha".' : 'Clique em "Editar" para cadastrar.'}
        </p>
      )}

      {campaigns.map((c) => {
        const status = situation(c)
        const problems = campaignProblems(c)
        return (
          <div key={c.id} className="border border-slate-200 rounded-xl p-5 space-y-5">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="flex items-center gap-3 min-w-0">
                {editing ? (
                  <input value={c.nome} onChange={(e) => update(c.id, 'nome', e.target.value)} aria-label="Nome da campanha"
                    className="px-3 py-2 border border-slate-300 rounded-lg text-base font-semibold min-w-[16rem]" />
                ) : (
                  <h3 className="text-base font-semibold text-slate-900 truncate">{c.nome}</h3>
                )}
                <span className={`px-2.5 py-1 rounded-full text-xs font-semibold ${status.className}`}>{status.label}</span>
              </div>
              {editing && (
                <div className="flex items-center gap-3">
                  <label className="flex items-center gap-2 text-sm text-slate-700">
                    <input type="checkbox" checked={c.ativo} onChange={(e) => update(c.id, 'ativo', e.target.checked)} />
                    Ativa
                  </label>
                  <button type="button" onClick={() => removeCampaign(c)}
                    className="flex items-center gap-1 px-3 py-2 rounded-lg bg-red-50 text-red-700 text-sm hover:bg-red-100">
                    <Trash2 size={14} /> Remover
                  </button>
                </div>
              )}
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-4">
              <Field label="Data de início" editing={editing} display={brDate(c.dataInicio)}>
                <input type="date" value={c.dataInicio} onChange={(e) => update(c.id, 'dataInicio', e.target.value)} className={inputClass} />
              </Field>
              <Field label="Data fim" editing={editing} display={brDate(c.dataFim)}>
                <input type="date" value={c.dataFim} onChange={(e) => update(c.id, 'dataFim', e.target.value)} className={inputClass} />
              </Field>
              <Field label="Desconto da campanha (%)" editing={editing} display={c.desconto === '' ? '—' : `${c.desconto}%`}>
                <input type="number" min="0" max="100" step="0.01" value={c.desconto} onChange={(e) => update(c.id, 'desconto', number(e.target.value))} className={inputClass} />
              </Field>
              <Field label="Desconto máximo total (%)" hint="Campanha + contrato da corretora" editing={editing} display={c.descontoMaximo === '' ? 'Sem limite' : `${c.descontoMaximo}%`}>
                <input type="number" min="0" max="100" step="0.01" value={c.descontoMaximo} onChange={(e) => update(c.id, 'descontoMaximo', number(e.target.value))} className={inputClass} />
              </Field>
              <Field label="Código de afinidade da campanha" hint="Obrigatório: sem ele a campanha não é aplicada (a SwissRe limita o desconto pelo código)" editing={editing} display={c.codAfinidade || 'Não informado: campanha não aplicada'}>
                <input value={c.codAfinidade} onChange={(e) => update(c.id, 'codAfinidade', e.target.value.trim())} className={inputClass} />
              </Field>
              <Field label="LMI até (na ponta)" hint="Acima disso, não aplica automaticamente" editing={editing} display={brl(c.lmiMaximo)}>
                <input type="number" min="0" step="1000" value={c.lmiMaximo} onChange={(e) => update(c.id, 'lmiMaximo', number(e.target.value))} className={inputClass} />
              </Field>
              <Field label="LMI até (com subscrição)" hint="Entre os dois limites, vai para o atendente" editing={editing} display={brl(c.lmiSubscricao)}>
                <input type="number" min="0" step="1000" value={c.lmiSubscricao} onChange={(e) => update(c.id, 'lmiSubscricao', number(e.target.value))} className={inputClass} />
              </Field>
              <div>
                <span className="block text-sm font-medium text-slate-700 mb-1">Válido em</span>
                <div className="flex flex-wrap gap-2">
                  {[['novos', 'Seguros novos'], ['renovacoes', 'Renovações']].map(([key, label]) => (
                    <Chip key={key} label={label} active={(c.aplicaEm || []).includes(key)} editing={editing} onClick={() => toggle(c, 'aplicaEm', key)} />
                  ))}
                </div>
              </div>
            </div>

            {products.length > 1 && (
              <Group title="Produtos">
                {products.map((p) => (
                  <Chip key={p.code} label={`${p.label} (${p.code})`} active={(c.produtos || []).includes(p.code)} editing={editing} onClick={() => toggle(c, 'produtos', p.code)} />
                ))}
              </Group>
            )}

            <Group title="Aptidões" hint="Códigos de utilização da SwissRe. Os nomes vêm das abas Utilizações, Limites e Idades.">
              {aptitudes.length === 0 && <span className="text-sm text-slate-500">Cadastre as utilizações na aba Utilizações.</span>}
              {aptitudes.map((a) => (
                <Chip key={a.code} label={`${a.code}${a.label ? ` · ${a.label}` : ''}`} active={(c.utilizacoes || []).includes(a.code)} editing={editing} onClick={() => toggle(c, 'utilizacoes', a.code)} />
              ))}
            </Group>

            <Group title="Regiões (UF do animal)">
              {editing && (
                <div className="w-full flex flex-wrap gap-2 mb-1">
                  {REGIOES.map((r) => (
                    <button key={r.nome} type="button"
                      onClick={() => update(c.id, 'ufs', [...new Set([...(c.ufs || []), ...r.ufs])])}
                      className="px-3 py-1 rounded-lg border border-primary-300 text-primary-700 text-xs font-semibold hover:bg-primary-50">
                      + {r.nome} ({r.ufs.join(', ')})
                    </button>
                  ))}
                  <button type="button" onClick={() => update(c.id, 'ufs', [])}
                    className="px-3 py-1 rounded-lg border border-slate-300 text-slate-600 text-xs hover:bg-slate-50">Limpar UFs</button>
                </div>
              )}
              {(editing ? UFS : UFS.filter((uf) => (c.ufs || []).includes(uf))).map((uf) => (
                <Chip key={uf} label={uf} active={(c.ufs || []).includes(uf)} editing={editing} onClick={() => toggle(c, 'ufs', uf)} />
              ))}
              {!editing && !(c.ufs || []).length && <span className="text-sm text-slate-500">Nenhuma UF</span>}
            </Group>

            <Field label="Observações" editing={editing} display={c.observacoes || '—'}>
              <textarea rows={2} value={c.observacoes} onChange={(e) => update(c.id, 'observacoes', e.target.value)} className={inputClass}
                placeholder="Ex.: desconto garantido para propostas efetivadas até a data fim." />
            </Field>

            {problems.length > 0 && c.ativo && (
              <p className="text-sm text-amber-800 bg-amber-50 border border-amber-200 rounded-lg px-3 py-2">
                O bot ignora esta campanha enquanto faltar: {problems.join('; ')}.
              </p>
            )}
          </div>
        )
      })}
    </div>
  )
}

const inputClass = 'w-full px-3 py-2 border border-slate-300 rounded-lg text-sm focus:ring-2 focus:ring-primary-500 focus:border-primary-500 outline-none'

function Field({ label, hint, editing, display, children }: { label: string; hint?: string; editing: boolean; display: string; children: React.ReactNode }) {
  return (
    <label className="block">
      <span className="block text-sm font-medium text-slate-700 mb-1">{label}</span>
      {editing ? children : (
        <div className="w-full px-3 py-2 border border-slate-200 rounded-lg text-sm bg-slate-100 text-slate-700 min-h-[38px]">{display}</div>
      )}
      {hint && <span className="block text-xs text-slate-500 mt-1">{hint}</span>}
    </label>
  )
}

function Group({ title, hint, children }: { title: string; hint?: string; children: React.ReactNode }) {
  return (
    <div>
      <span className="block text-sm font-medium text-slate-700">{title}</span>
      {hint && <span className="block text-xs text-slate-500 mb-2">{hint}</span>}
      <div className="flex flex-wrap gap-2 mt-1">{children}</div>
    </div>
  )
}

function Chip({ label, active, editing, onClick }: { label: string; active: boolean; editing: boolean; onClick: () => void }) {
  if (!editing && !active) return null
  return (
    <button type="button" onClick={onClick} disabled={!editing} aria-pressed={active}
      className={`px-3 py-1 rounded-full text-sm border ${active
        ? 'bg-primary-600 border-primary-600 text-white'
        : 'bg-white border-slate-300 text-slate-600 hover:bg-slate-50'} ${editing ? '' : 'cursor-default'}`}>
      {label}
    </button>
  )
}
