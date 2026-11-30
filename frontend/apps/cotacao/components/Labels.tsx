import React from 'react'
import { Tag } from 'lucide-react'

export interface WhatsAppLabel {
  id: string
  name: string
  color: number
}

// Paleta das etiquetas do WhatsApp Business (o número da cor vem do próprio WhatsApp).
const PALETTE = [
  '#ff9485', '#64c4ff', '#ffd429', '#dfaef0', '#99b6c1', '#55ccb3', '#ff9dff', '#d3a91d', '#6d7cce', '#d7e752',
  '#00d0e2', '#ffc5c7', '#93ceac', '#f74848', '#00a0f2', '#83e422', '#ffaf04', '#b5ebff', '#9ba6ff', '#9368cf',
]

export function labelColor(color: number): string {
  return PALETTE[((Number(color) % PALETTE.length) + PALETTE.length) % PALETTE.length]
}

export function LabelChip({ label }: { label: WhatsAppLabel }) {
  return (
    <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-xs font-medium bg-white border border-slate-200 text-slate-700">
      <Tag size={11} color={labelColor(label.color)} fill={labelColor(label.color)} aria-hidden="true" />
      {label.name}
    </span>
  )
}

export function LabelList({ labels }: { labels?: WhatsAppLabel[] }) {
  if (!labels || labels.length === 0) return null
  return (
    <span className="inline-flex flex-wrap gap-1" aria-label="Etiquetas do WhatsApp">
      {labels.map((label) => <LabelChip key={label.id} label={label} />)}
    </span>
  )
}
