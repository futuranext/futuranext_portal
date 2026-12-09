import React, { useEffect, useRef, useState } from 'react'
import Layout from '../components/Layout'
import { Download, FileText, RefreshCcw, Save, Upload } from 'lucide-react'
import { portalFetch } from '../lib/api'
import { useAuth } from '../contexts/AuthContext'

type Field = { name: string; description: string }

type TemplateInfo = {
  filename: string
  size: number
  updated_at: string | null
  updated_by: string | null
  tags: string[]
  unknown_tags: string[]
}

type Delivery = {
  send_swissre_pdf: boolean
  send_template: boolean
  iof_percent: number
  installments: number
  template: TemplateInfo | null
  fields: Field[]
}

const DOCX = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
const MAX_BYTES = 10 * 1024 * 1024

function sizeLabel(bytes: number): string {
  return bytes >= 1024 * 1024 ? `${(bytes / 1024 / 1024).toFixed(1).replace('.', ',')} MB` : `${Math.ceil(bytes / 1024)} KB`
}

function dateLabel(value: string | null): string {
  if (!value) return ''
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString('pt-BR', { timeZone: 'America/Sao_Paulo' })
}

export default function QuotationDelivery() {
  const { user } = useAuth()
  const canEdit = user.role === 'admin'
  const [data, setData] = useState<Delivery | null>(null)
  const [form, setForm] = useState({ send_swissre_pdf: true, send_template: false, iof_percent: '7,38', installments: '6' })
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [uploading, setUploading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [success, setSuccess] = useState<string | null>(null)
  const fileInput = useRef<HTMLInputElement>(null)

  function apply(value: Delivery) {
    setData(value)
    setForm({
      send_swissre_pdf: value.send_swissre_pdf,
      send_template: value.send_template,
      iof_percent: String(value.iof_percent).replace('.', ','),
      installments: String(value.installments),
    })
  }

  async function load() {
    setLoading(true)
    setError(null)
    try {
      const response = await portalFetch('/api/delivery')
      const body = await response.json()
      if (!response.ok) throw new Error(body.error)
      apply(body)
    } catch (err: any) {
      setError(err.message || 'Não foi possível carregar as opções de envio.')
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => { load() }, [])

  async function save() {
    setError(null)
    setSuccess(null)
    const iof = Number(form.iof_percent.replace(/\./g, '').replace(',', '.'))
    const installments = Number(form.installments)
    if (!form.send_swissre_pdf && !form.send_template) {
      setError('Escolha ao menos um arquivo para enviar ao cliente.')
      return
    }
    if (!Number.isFinite(iof) || iof < 0 || iof > 100) {
      setError('Informe o IOF entre 0 e 100%.')
      return
    }
    if (!Number.isInteger(installments) || installments < 1 || installments > 24) {
      setError('Informe de 1 a 24 parcelas.')
      return
    }
    setSaving(true)
    try {
      const response = await portalFetch('/api/delivery', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ send_swissre_pdf: form.send_swissre_pdf, send_template: form.send_template, iof_percent: iof, installments }),
      })
      const body = await response.json()
      if (!response.ok) throw new Error(body.error)
      apply(body)
      setSuccess('Opções de envio salvas. O bot usa a nova configuração na próxima cotação.')
    } catch (err: any) {
      setError(err.message || 'Não foi possível salvar.')
    } finally {
      setSaving(false)
    }
  }

  async function upload(file: File | undefined) {
    if (!file) return
    setError(null)
    setSuccess(null)
    if (!file.name.toLowerCase().endsWith('.docx')) {
      setError('Envie o template em Word (.docx).')
      return
    }
    if (file.size > MAX_BYTES) {
      setError('O template pode ter até 10 MB. Reduza as imagens no Word (Arquivo › Compactar imagens).')
      return
    }
    setUploading(true)
    try {
      const response = await portalFetch('/api/delivery/template', {
        method: 'PUT',
        headers: { 'Content-Type': DOCX, 'X-Filename': encodeURIComponent(file.name) },
        body: file,
      })
      const body = await response.json()
      if (!response.ok) throw new Error(body.error)
      apply(body)
      setSuccess('Template atualizado. O bot passa a usá-lo na próxima cotação.')
    } catch (err: any) {
      setError(err.message || 'Não foi possível enviar o template.')
    } finally {
      setUploading(false)
      if (fileInput.current) fileInput.current.value = ''
    }
  }

  async function download() {
    setError(null)
    try {
      const response = await portalFetch('/api/delivery/template', { headers: { Accept: DOCX } })
      if (!response.ok) throw new Error((await response.json()).error)
      const url = URL.createObjectURL(await response.blob())
      const link = document.createElement('a')
      link.href = url
      link.download = data?.template?.filename || 'modelo-cotacao.docx'
      link.click()
      setTimeout(() => URL.revokeObjectURL(url), 60_000)
    } catch (err: any) {
      setError(err.message || 'Não foi possível baixar o template.')
    }
  }

  const template = data?.template
  const used = new Set(template?.tags ?? [])
  const changed = data !== null && (
    form.send_swissre_pdf !== data.send_swissre_pdf || form.send_template !== data.send_template
    || form.iof_percent !== String(data.iof_percent).replace('.', ',') || form.installments !== String(data.installments)
  )

  return (
    <Layout
      title="Envio da cotação"
      subtitle="Escolha quais arquivos o bot envia ao cliente pelo WhatsApp quando a cotação fica pronta."
    >
      <div className="space-y-6">
        <div className="flex justify-end">
          <button
            onClick={load}
            className="flex items-center gap-2 px-4 py-2 rounded-lg border border-slate-300 bg-white text-slate-700 hover:bg-slate-50"
          >
            <RefreshCcw size={16} />
            Recarregar
          </button>
        </div>

        {error && <div role="alert" className="bg-red-50 border border-red-200 text-red-700 px-4 py-3 rounded-lg">{error}</div>}
        {success && <div role="status" className="bg-green-50 border border-green-200 text-green-700 px-4 py-3 rounded-lg">{success}</div>}

        {loading && !data && <div className="bg-white rounded-xl border border-slate-200 p-6 text-slate-600">Carregando...</div>}

        {data && (
          <>
            <section className="bg-white rounded-xl border border-slate-200 p-6 space-y-4">
              <h2 className="text-lg font-semibold text-slate-900">Arquivos enviados ao cliente</h2>
              {!canEdit && <p className="text-sm text-slate-500">Somente o administrador da empresa altera estas opções.</p>}

              <label className="flex items-start gap-3">
                <input
                  type="checkbox"
                  className="mt-1 h-4 w-4"
                  checked={form.send_swissre_pdf}
                  disabled={!canEdit}
                  onChange={(event) => setForm({ ...form, send_swissre_pdf: event.target.checked })}
                />
                <span>
                  <span className="font-medium text-slate-900">PDF da SwissRe</span>
                  <span className="block text-sm text-slate-500">A cotação oficial gerada pela seguradora.</span>
                </span>
              </label>

              <label className="flex items-start gap-3">
                <input
                  type="checkbox"
                  className="mt-1 h-4 w-4"
                  checked={form.send_template}
                  disabled={!canEdit || !template}
                  onChange={(event) => setForm({ ...form, send_template: event.target.checked })}
                />
                <span>
                  <span className="font-medium text-slate-900">Cotação no modelo da corretora</span>
                  <span className="block text-sm text-slate-500">
                    O template abaixo, preenchido com os valores da SwissRe.
                    {!template && ' Envie o template para liberar esta opção.'}
                  </span>
                </span>
              </label>

              <p className="text-sm text-slate-600">
                {form.send_swissre_pdf && form.send_template && 'O cliente recebe 2 arquivos.'}
                {form.send_swissre_pdf !== form.send_template && 'O cliente recebe 1 arquivo.'}
                {!form.send_swissre_pdf && !form.send_template && 'Escolha ao menos um arquivo.'}
                {' '}Se o modelo não puder ser gerado, o bot envia o PDF da SwissRe para o cliente não ficar sem a cotação.
              </p>

              <div className="grid gap-4 sm:grid-cols-2 max-w-xl">
                <label className="block">
                  <span className="text-sm font-medium text-slate-700">IOF da Opção 1 (%)</span>
                  <input
                    inputMode="decimal"
                    className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 disabled:bg-slate-50"
                    value={form.iof_percent}
                    disabled={!canEdit}
                    onChange={(event) => setForm({ ...form, iof_percent: event.target.value })}
                  />
                </label>
                <label className="block">
                  <span className="text-sm font-medium text-slate-700">Número de parcelas</span>
                  <input
                    inputMode="numeric"
                    className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 disabled:bg-slate-50"
                    value={form.installments}
                    disabled={!canEdit}
                    onChange={(event) => setForm({ ...form, installments: event.target.value })}
                  />
                </label>
              </div>

              <ul className="text-sm text-slate-600 list-disc pl-5 space-y-1">
                <li><strong>Opção 1:</strong> prêmio da cobertura Básica (vida) da SwissRe + IOF, dividido pelo número de parcelas.</li>
                <li><strong>Opção 2:</strong> prêmio total da cotação SwissRe, dividido pelo número de parcelas.</li>
              </ul>

              {canEdit && (
                <button
                  onClick={save}
                  disabled={saving || !changed}
                  className="flex items-center gap-2 px-4 py-2 rounded-lg bg-primary-600 text-white hover:bg-primary-700 disabled:opacity-50"
                >
                  <Save size={16} />
                  {saving ? 'Salvando...' : 'Salvar opções'}
                </button>
              )}
            </section>

            <section className="bg-white rounded-xl border border-slate-200 p-6 space-y-4">
              <h2 className="text-lg font-semibold text-slate-900">Template da cotação (Word)</h2>
              {template ? (
                <div className="flex items-start gap-3">
                  <FileText className="text-slate-500 mt-1" size={20} aria-hidden="true" />
                  <div className="text-sm">
                    <p className="font-medium text-slate-900 break-all">{template.filename}</p>
                    <p className="text-slate-500">
                      {sizeLabel(template.size)} · atualizado em {dateLabel(template.updated_at)}
                      {template.updated_by && ` por ${template.updated_by}`}
                    </p>
                  </div>
                </div>
              ) : (
                <p className="text-sm text-slate-600">Nenhum template enviado ainda.</p>
              )}

              {template && template.tags.length === 0 && (
                <div className="bg-amber-50 border border-amber-200 text-amber-800 px-4 py-3 rounded-lg text-sm">
                  O template não tem nenhum marcador. Os valores da cotação não serão preenchidos.
                </div>
              )}
              {template && template.unknown_tags.length > 0 && (
                <div className="bg-amber-50 border border-amber-200 text-amber-800 px-4 py-3 rounded-lg text-sm">
                  Marcadores não reconhecidos, que sairão em branco: {template.unknown_tags.map((tag) => `{{${tag}}}`).join(', ')}
                </div>
              )}

              <div className="flex flex-wrap gap-2">
                {template && (
                  <button
                    onClick={download}
                    className="flex items-center gap-2 px-4 py-2 rounded-lg border border-slate-300 bg-white text-slate-700 hover:bg-slate-50"
                  >
                    <Download size={16} />
                    Baixar template
                  </button>
                )}
                {canEdit && (
                  <>
                    <input
                      ref={fileInput}
                      type="file"
                      accept=".docx,application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                      className="hidden"
                      onChange={(event) => upload(event.target.files?.[0])}
                    />
                    <button
                      onClick={() => fileInput.current?.click()}
                      disabled={uploading}
                      className="flex items-center gap-2 px-4 py-2 rounded-lg bg-primary-600 text-white hover:bg-primary-700 disabled:opacity-50"
                    >
                      <Upload size={16} />
                      {uploading ? 'Enviando...' : template ? 'Enviar nova versão' : 'Enviar template'}
                    </button>
                  </>
                )}
              </div>
              <p className="text-sm text-slate-500">
                Para editar, baixe o template, altere no Word e envie a nova versão (.docx, até 10 MB). Escreva os
                marcadores abaixo exatamente como estão, com as chaves duplas. O PDF gerado precisa ter até 512 KB para o
                WhatsApp: se crescer, use “Compactar imagens” no Word.
              </p>
            </section>

            <section className="bg-white rounded-xl border border-slate-200 p-6">
              <h2 className="text-lg font-semibold text-slate-900 mb-4">Marcadores disponíveis</h2>
              <div className="overflow-x-auto">
                <table className="w-full text-sm">
                  <thead>
                    <tr className="text-left text-slate-500 border-b border-slate-200">
                      <th scope="col" className="py-2 pr-4 font-medium">Marcador</th>
                      <th scope="col" className="py-2 pr-4 font-medium">Valor preenchido</th>
                      <th scope="col" className="py-2 font-medium">No template</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.fields.map((field) => (
                      <tr key={field.name} className="border-b border-slate-100">
                        <td className="py-2 pr-4 font-mono text-slate-900 whitespace-nowrap">{`{{${field.name}}}`}</td>
                        <td className="py-2 pr-4 text-slate-700">{field.description}</td>
                        <td className="py-2 text-slate-700">{used.has(field.name) ? 'Sim' : '—'}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          </>
        )}
      </div>
    </Layout>
  )
}
