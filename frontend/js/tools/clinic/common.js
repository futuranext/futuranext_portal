// Utilitários exclusivos do Clinic Manager (não compartilhados com o Barber Manager).
import {api} from '../../client.js';
import {element} from '../../ui.js';

export const timeZone = 'America/Sao_Paulo';
const parts = new Intl.DateTimeFormat('en-CA', {
  timeZone, year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
});
const currency = new Intl.NumberFormat('pt-BR', {style: 'currency', currency: 'BRL'});
export const longDay = new Intl.DateTimeFormat('pt-BR', {timeZone: 'UTC', weekday: 'long', day: '2-digit', month: 'long'});
const shortDate = new Intl.DateTimeFormat('pt-BR', {timeZone, day: '2-digit', month: '2-digit', year: 'numeric'});

export const weekdays = ['Segunda-feira', 'Terça-feira', 'Quarta-feira', 'Quinta-feira', 'Sexta-feira', 'Sábado', 'Domingo'];
export const statusLabel = {
  scheduled: 'Agendado', confirmed: 'Confirmado', checked_in: 'Chegou', completed: 'Concluído',
  cancelled: 'Cancelado', no_show: 'Falta', blocked: 'Bloqueado',
};
export const nextActions = {
  scheduled: [['confirmed', 'Confirmar'], ['checked_in', 'Registrar chegada'], ['no_show', 'Registrar falta']],
  confirmed: [['checked_in', 'Registrar chegada'], ['no_show', 'Registrar falta']],
  checked_in: [['completed', 'Concluir atendimento']],
};

export const money = (cents) => currency.format((cents ?? 0) / 100);
export const toCents = (value) => Math.round(Number(String(value || '0').replace(/\./g, '').replace(',', '.')) * 100);
export const centsInput = (cents) => ((cents ?? 0) / 100).toFixed(2).replace('.', ',');
export const percent = (bp) => `${((bp ?? 0) / 100).toLocaleString('pt-BR', {maximumFractionDigits: 2})}%`;

export function local(value) {
  const map = Object.fromEntries(parts.formatToParts(new Date(value)).map(({type, value: part}) => [type, part]));
  return `${map.year}-${map.month}-${map.day}T${map.hour}:${map.minute}`;
}

export const hour = (value) => local(value).slice(11);
export const dateLabel = (value) => (value ? shortDate.format(new Date(value)) : '—');
export const today = () => local(new Date()).slice(0, 10);

export function shiftDate(day, days) {
  const date = new Date(`${day}T00:00:00Z`);
  date.setUTCDate(date.getUTCDate() + days);
  return date.toISOString().slice(0, 10);
}

// Segunda-feira da semana do dia (AAAA-MM-DD) e primeiro dia do mês.
export const weekdayOf = (day) => (new Date(`${day}T00:00:00Z`).getUTCDay() + 6) % 7;
export const mondayOf = (day) => shiftDate(day, -weekdayOf(day));
export const monthStart = (day) => `${day.slice(0, 8)}01`;
export function shiftMonth(day, months) {
  const date = new Date(`${monthStart(day)}T00:00:00Z`);
  date.setUTCMonth(date.getUTCMonth() + months);
  return date.toISOString().slice(0, 10);
}
// Período carregado para a agenda: o mês inteiro ou duas semanas a partir da segunda-feira.
export const agendaRange = (day, mode) => (mode === 'month' ? {from: monthStart(day), to: shiftMonth(day, 1)}
  : {from: mondayOf(day), to: shiftDate(mondayOf(day), 14)});

export function formatPhone(digits) {
  if (!digits) return '';
  const national = digits.startsWith('55') ? digits.slice(2) : digits;
  if (national.length === 11) return `(${national.slice(0, 2)}) ${national.slice(2, 7)}-${national.slice(7)}`;
  if (national.length === 10) return `(${national.slice(0, 2)}) ${national.slice(2, 6)}-${national.slice(6)}`;
  return digits;
}

export function requestId() {
  if (crypto.randomUUID) return crypto.randomUUID();
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = [...bytes].map((byte) => byte.toString(16).padStart(2, '0')).join('');
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

export const byId = (items) => new Map((items ?? []).map((item) => [item.id, item]));
export const options = (items, label = (item) => item.name) => (items ?? []).map((item) => [item.id, label(item)]);
export const activeOnly = (items) => (items ?? []).filter((item) => item.active);

export function table(headers, rows, empty = 'Nada cadastrado ainda.') {
  if (!rows.length) return element('p', {class: 'muted'}, empty);
  return element('div', {class: 'clinic-table-wrap'}, element('table', {class: 'clinic-table'},
    element('thead', {}, element('tr', {}, headers.map((name) => element('th', {scope: 'col'}, name)))),
    // data-label: no celular cada linha vira um cartão com o nome da coluna ao lado do valor.
    element('tbody', {}, rows.map((cells) => element('tr', {}, cells.map((cell, index) => element('td', {'data-label': headers[index] ?? ''}, cell))))),
  ));
}

export function badge(text, tone = '') {
  return element('span', {class: `clinic-badge ${tone}`.trim()}, text);
}

// Etiqueta de quem está com a equipe no WhatsApp (o atendente automático passou a conversa ou alguém assumiu).
export function humanTag(reason) {
  const tag = badge('Atendimento humano', 'human');
  if (reason) tag.title = `Motivo: ${reason}`;
  return tag;
}

// Conversas do WhatsApp com a equipe no comando (para as etiquetas); sem WhatsApp ou sem acesso, nenhuma.
export async function humanConversations(base, signal) {
  try {
    const items = await api(`${base}/whatsapp/conversations`, {signal});
    return items.filter((item) => item.mode === 'human' && !item.opted_out);
  } catch {
    return [];
  }
}

// Formulário em <details>: abre para cadastrar ou editar sem sair da lista.
export function disclosure(title, ...content) {
  return element('details', {class: 'clinic-disclosure'}, element('summary', {}, title), ...content);
}

// Botão "Editar" que abre o formulário num espaço próprio acima da tabela (não dentro da célula).
export function editorSlot() {
  const slot = element('div', {class: 'clinic-editor'});
  const open = (title, form) => {
    const close = element('button', {type: 'button', class: 'button secondary'}, 'Fechar');
    close.addEventListener('click', () => slot.replaceChildren());
    slot.replaceChildren(element('section', {class: 'clinic-editor-panel', 'aria-label': title},
      element('div', {class: 'clinic-editor-top'}, element('h3', {}, title), close), form));
    slot.scrollIntoView({behavior: 'smooth', block: 'nearest'});
    slot.querySelector('input, select, textarea')?.focus();
  };
  const editButton = (title, makeForm) => {
    const control = element('button', {type: 'button', class: 'button secondary'}, 'Editar');
    control.addEventListener('click', () => open(title, makeForm()));
    return control;
  };
  return {slot, editButton};
}

// Janela (pop-up) do Clinic Manager na frente da tela: ficha do cliente e comanda aberta pela agenda.
// Fica dentro de .clinic-manager para funcionar também em tela cheia; some ao fechar.
export function clinicDialog(label, onClose) {
  const host = document.querySelector('.clinic-manager') ?? document.body;
  host.querySelector('.clinic-dialog')?.remove();
  const id = `clinic-dialog-${Math.random().toString(36).slice(2)}`;
  const title = element('h2', {id}, label);
  const close = element('button', {type: 'button', class: 'button secondary'}, 'Fechar');
  const body = element('div', {class: 'stack'}, element('p', {class: 'muted'}, 'Carregando…'));
  const dialog = element('dialog', {class: 'clinic-dialog', 'aria-labelledby': id},
    element('div', {class: 'clinic-dialog-card stack'}, element('div', {class: 'clinic-dialog-head'}, title, close), body));
  close.addEventListener('click', () => dialog.close());
  dialog.addEventListener('click', (event) => { if (event.target === dialog) dialog.close(); });
  dialog.addEventListener('close', () => { dialog.remove(); onClose?.(); });
  host.append(dialog);
  dialog.showModal();
  close.focus();
  return {dialog, title, body};
}

// Busca sem acento e sem maiúsculas, para filtrar listas na tela.
export const plain = (text) => String(text ?? '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase().trim();
// Todas as palavras digitadas aparecem no texto, em qualquer ordem ("depilacao laser" acha "Depilação a laser").
export const matches = (text, term) => plain(term).split(/\s+/).filter(Boolean).every((word) => plain(text).includes(word));
// Busca local para o combobox do portal (sem mudar o componente compartilhado): filtra [valor, rótulo] por palavras.
export const localSearch = (list) => async (term) => list().filter(([value, label]) => value && matches(label, term));
export const PAGE_SIZES = [['10', '10'], ['25', '25'], ['50', '50'], ['0', 'Todos']];

// Paginação de lista na tela: devolve a fatia da página e a barra "Anterior · Página 2 de 5 · Próxima".
export function paginate(items, {page, size, noun, go}) {
  const per = Number(size) || items.length || 1;
  const pages = Math.max(1, Math.ceil(items.length / per));
  const current = Math.min(Math.max(page, 0), pages - 1);
  const previous = element('button', {type: 'button', class: 'button secondary', disabled: current === 0}, 'Anterior');
  const next = element('button', {type: 'button', class: 'button secondary', disabled: current >= pages - 1}, 'Próxima');
  previous.addEventListener('click', () => go(current - 1));
  next.addEventListener('click', () => go(current + 1));
  const bar = element('div', {class: 'form-actions clinic-pager'}, previous,
    element('span', {class: 'muted'}, `Página ${current + 1} de ${pages} · ${items.length} ${noun}`), next);
  return {slice: items.slice(current * per, current * per + per), bar, page: current};
}
