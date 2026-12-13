// Administração: consumo de IA do Clinic Manager (atendente do WhatsApp e assistente do portal).
// O custo é estimado pela tabela de preços editável abaixo; nenhum preço fica fixo no código.
import {api} from './client.js';
import {actionForm, button, element, field, inputField, notice, panel, runAction, select, statusMessage, UserMessage} from './ui.js';
import {badge, table} from './tools/clinic/common.js';

const base = '/admin/clinic-ai';
const assistants = {whatsapp: 'Atendente do WhatsApp', portal: 'Assistente do portal'};
const statuses = {ok: ['Respondida', 'ok'], error: ['Falhou', 'warn'], limit: ['Limite atingido', 'off']};
const number = (value) => Number(value || 0).toLocaleString('pt-BR');
const cost = (value, currency) => value == null ? 'Sem preço'
  : Number(value).toLocaleString('pt-BR', {style: 'currency', currency, minimumFractionDigits: 4, maximumFractionDigits: 4});

function monthStart() {
  const today = new Date();
  return `${today.getFullYear()}-${String(today.getMonth() + 1).padStart(2, '0')}-01`;
}

function nextMonth(start) {
  const [year, month] = start.split('-').map(Number);
  return month === 12 ? `${year + 1}-01-01` : `${year}-${String(month + 1).padStart(2, '0')}-01`;
}

function tile(label, value) {
  return element('div', {class: 'clinic-tile'}, element('span', {}, label), element('strong', {}, value));
}

function pricesPanel(prices, models, canEdit, reload) {
  const known = [...new Set([...prices.map((item) => item.model), ...models])].sort();
  const rows = known.map((model) => prices.find((item) => item.model === model)
    ?? {model, input_per_million: '', cached_input_per_million: '', output_per_million: '', currency: 'USD'});
  const help = element('p', {class: 'muted'}, 'Preço por 1 milhão de tokens, como na tabela do fornecedor. '
    + 'Tokens de entrada em cache usam o preço de cache. Deixe em branco para retirar o modelo da tabela.');
  if (!canEdit) {
    return panel('Tabela de preços', help, table(['Modelo', 'Entrada', 'Entrada em cache', 'Saída', 'Moeda'],
      prices.map((item) => [item.model, item.input_per_million, item.cached_input_per_million, item.output_per_million, item.currency]),
      'Nenhum preço cadastrado.'));
  }
  const lines = element('div', {class: 'stack'});
  const line = (item) => element('div', {class: 'form-grid ai-price-line'},
    inputField('Modelo', 'model', {value: item.model, required: true, maxlength: 64, pattern: '[a-z0-9][a-z0-9.:\\-]{1,63}'}),
    inputField('Entrada (por milhão)', 'input', {type: 'number', min: 0, step: '0.0001', value: item.input_per_million}),
    inputField('Entrada em cache', 'cached', {type: 'number', min: 0, step: '0.0001', value: item.cached_input_per_million}),
    inputField('Saída (por milhão)', 'output', {type: 'number', min: 0, step: '0.0001', value: item.output_per_million}),
    field('Moeda', select([['USD', 'Dólar (USD)'], ['BRL', 'Real (BRL)']], {name: 'currency'}, item.currency || 'USD')));
  lines.append(...rows.map(line));
  const add = button('Adicionar modelo', true);
  add.addEventListener('click', () => lines.append(line({model: '', currency: 'USD'})));
  const form = actionForm([lines, element('div', {class: 'form-actions'}, add)], 'Salvar preços', async (_data, target) => {
    const body = [];
    for (const row of target.querySelectorAll('.ai-price-line')) {
      const value = (name) => row.querySelector(`[name="${name}"]`).value.trim();
      if (!value('input') && !value('output')) continue;
      if (!value('input') || !value('output')) throw new UserMessage(`Informe entrada e saída de ${value('model')}.`);
      body.push({model: value('model'), input_per_million: value('input'), cached_input_per_million: value('cached') || '0',
        output_per_million: value('output'), currency: value('currency')});
    }
    if (new Set(body.map((item) => item.model)).size !== body.length) throw new UserMessage('Há modelos repetidos.');
    await api(`${base}/prices`, {method: 'PUT', body});
    await reload();
    return 'Preços salvos.';
  });
  return panel('Tabela de preços', help, form);
}

export async function renderAiUsageAdmin(target, canEdit) {
  const filters = {from: monthStart(), to: nextMonth(monthStart()), tenant: '', assistant: '', model: '', status: ''};
  const results = element('div', {class: 'stack'});
  const status = statusMessage();

  async function load() {
    const query = new URLSearchParams(Object.entries(filters).filter(([, value]) => value));
    const [report, prices] = await Promise.all([api(`${base}/usage?${query}`), api(`${base}/prices`)]);
    const totals = Object.entries(report.cost_by_currency);
    results.replaceChildren(...[
      element('div', {class: 'clinic-tiles'},
        tile('Chamadas', number(report.calls)),
        tile('Tokens de entrada', number(report.input_tokens)),
        tile('Tokens de saída', number(report.output_tokens)),
        ...(totals.length ? totals.map(([currency, value]) => tile(`Custo estimado (${currency})`, cost(value, currency)))
          : [tile('Custo estimado', 'Sem preços')])),
      report.unpriced_models.length
        ? notice(`Sem preço na tabela: ${report.unpriced_models.join(', ')}. O custo desses modelos não entra no total.`, true) : null,
      panel('Consumo por empresa', table(['Empresa', 'Assistente', 'Modelo', 'Situação', 'Chamadas', 'Entrada', 'Em cache', 'Saída',
        'Tempo médio', 'Custo estimado'], report.rows.map((row) => {
        const [label, tone] = statuses[row.status];
        return [row.company, assistants[row.assistant], row.model, badge(label, tone), number(row.calls), number(row.input_tokens),
          number(row.cached_tokens), number(row.output_tokens), `${(row.avg_ms / 1000).toLocaleString('pt-BR', {maximumFractionDigits: 1})} s`,
          cost(row.cost, row.currency || 'USD')];
      }), 'Nenhum uso no período.')),
      pricesPanel(prices, report.models, canEdit, load),
    ].filter(Boolean));
    return report;
  }

  const report = await load();
  const form = element('form', {class: 'form-grid'},
    inputField('De', 'from', {type: 'date', value: filters.from, required: true}),
    inputField('Até (exclusive)', 'to', {type: 'date', value: filters.to, required: true}),
    field('Empresa', select([['', 'Todas'], ...report.companies.map((item) => [item.id, item.name])], {name: 'tenant'}, '')),
    field('Assistente', select([['', 'Todos'], ...Object.entries(assistants)], {name: 'assistant'}, '')),
    field('Modelo', select([['', 'Todos'], ...report.models.map((model) => [model, model])], {name: 'model'}, '')),
    field('Situação', select([['', 'Todas'], ...Object.entries(statuses).map(([key, [label]]) => [key, label])], {name: 'status'}, '')));
  const apply = button('Filtrar');
  apply.addEventListener('click', runAction(apply, status, async () => {
    for (const name of Object.keys(filters)) filters[name] = form.elements[name].value;
    if (!filters.from || !filters.to || filters.to <= filters.from) throw new UserMessage('Escolha um período válido.');
    await load();
    return 'Consumo atualizado.';
  }));
  target.replaceChildren(element('div', {class: 'stack'},
    panel('Consumo de IA do Clinic Manager',
      element('p', {class: 'muted'}, 'Chamadas do atendente do WhatsApp e do assistente do portal. Só tokens, modelo, tempo e situação: '
        + 'nenhuma conversa fica gravada aqui.'),
      form, element('div', {class: 'form-actions'}, apply), status),
    results));
}
