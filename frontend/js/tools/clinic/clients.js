// Clientes do Clinic Manager: busca, cadastro, consentimento de contato e histórico.
import {api, resource} from '../../client.js';
import {actionForm, button, checkField, definitionList, element, field, inputField, panel, select, UserMessage} from '../../ui.js';
import {badge, dateLabel, formatPhone, hour, humanConversations, humanTag, money, statusLabel, table, toCents} from './common.js';
import {budgetsPanel, clinicalPanel, packagesPanel} from './records.js';
import {clientClubPanel} from './growth.js';

const genders = [['', 'Não informado'], ['feminino', 'Feminino'], ['masculino', 'Masculino'], ['outro', 'Outro'], ['nao_informar', 'Prefere não informar']];
const text = (data, name) => String(data.get(name) ?? '').trim();
const optional = (data, name) => text(data, name) || null;

export function clientBody(data) {
  return {
    full_name: text(data, 'full_name'), social_name: text(data, 'social_name'), phone: optional(data, 'phone'),
    email: optional(data, 'email'), birth_date: optional(data, 'birth_date'), cpf: optional(data, 'cpf'),
    gender: text(data, 'gender'), address: text(data, 'address'), referral_source: text(data, 'referral_source'),
    notes: text(data, 'notes'), whatsapp_opt_in: data.get('whatsapp_opt_in') === 'on',
    email_opt_in: data.get('email_opt_in') === 'on', active: data.get('active') !== null ? data.get('active') === 'on' : true,
  };
}

export function clientFields(item, {compact = false} = {}) {
  const fields = [
    inputField('Nome completo', 'full_name', {required: true, minlength: 2, maxlength: 120, value: item?.full_name ?? ''}),
    inputField('Celular (WhatsApp)', 'phone', {type: 'tel', value: formatPhone(item?.phone), placeholder: '(11) 99999-9999'}),
    inputField('E-mail', 'email', {type: 'email', maxlength: 320, value: item?.email ?? ''}),
  ];
  if (!compact) {
    fields.push(
      inputField('Nome social', 'social_name', {maxlength: 120, value: item?.social_name ?? ''}),
      inputField('Data de nascimento', 'birth_date', {type: 'date', value: item?.birth_date ?? ''}),
      inputField('CPF', 'cpf', {inputmode: 'numeric', value: item?.cpf ?? ''}),
      field('Gênero', select(genders, {name: 'gender'}, item?.gender ?? '')),
      inputField('Endereço', 'address', {maxlength: 300, value: item?.address ?? ''}),
      inputField('Como conheceu a clínica', 'referral_source', {maxlength: 80, value: item?.referral_source ?? ''}),
      field('Observações administrativas', element('textarea', {name: 'notes', maxlength: 2000, rows: 2}, item?.notes ?? ''),
        'Não registre aqui dados de saúde: eles ficam no prontuário.'),
    );
  }
  fields.push(
    checkField('Autoriza mensagens pelo WhatsApp (confirmações e lembretes)', 'whatsapp_opt_in', item?.whatsapp_opt_in ?? false),
    checkField('Autoriza mensagens por e-mail', 'email_opt_in', item?.email_opt_in ?? false),
  );
  if (item) fields.push(checkField('Ativo', 'active', item.active));
  return fields;
}

function history(items) {
  return table(['Data', 'Procedimento', 'Situação', 'Valor'], items.filter((item) => item.kind === 'appointment').map((item) => [
    `${dateLabel(item.starts_at)} ${hour(item.starts_at)}`, item.label, statusLabel[item.status] ?? item.status, money(item.price_cents),
  ]), 'Nenhum atendimento ainda.');
}

const creditKind = {importacao: 'Importação', ajuste: 'Lançamento manual', comanda: 'Comanda', cashback: 'Cashback'};

// Saldo do cliente: crédito (a favor) ou dívida. A recepção consulta; o administrador lança.
async function creditsPanel(base, item, canEdit, signal, again) {
  const path = `${base}/clients/${resource(item.id)}/credits`;
  const data = await api(path, {signal});
  const value = data.balance_cents;
  const summary = value > 0 ? `${money(value)} de crédito a favor do cliente`
    : value < 0 ? `${money(-value)} em dívida` : 'Sem saldo';
  const parts = [
    element('p', {}, element('strong', {}, 'Saldo atual: '), value ? badge(summary, value < 0 ? 'warn' : 'ok') : summary),
    element('p', {class: 'muted'}, 'O crédito pode ser usado como forma de pagamento na comanda ("Saldo do cliente").'),
    table(['Data', 'Origem', 'Motivo', 'Valor'], data.moves.map((move) => [
      `${dateLabel(move.created_at)} ${hour(move.created_at)}`, creditKind[move.kind] ?? move.kind, move.reason,
      element('span', {class: move.amount_cents < 0 ? 'clinic-negative' : ''}, money(move.amount_cents)),
    ]), 'Nenhum lançamento.'),
  ];
  if (canEdit) {
    const kind = select([['credit', 'Crédito (a favor do cliente)'], ['debt', 'Dívida (cliente deve)'], ['settle', 'Quitação de dívida recebida']], {name: 'kind'});
    parts.push(element('details', {class: 'clinic-disclosure'}, element('summary', {}, 'Lançar crédito ou dívida'),
      actionForm([
        field('Tipo', kind, 'Quitação: use depois de receber o valor da dívida (o recebimento não entra no caixa por aqui).'),
        inputField('Valor (R$)', 'amount', {inputmode: 'decimal', required: true, placeholder: '0,00'}),
        inputField('Motivo', 'reason', {required: true, minlength: 2, maxlength: 300}),
      ], 'Lançar', async (form) => {
        const cents = toCents(form.get('amount'));
        if (!(cents > 0)) throw new UserMessage('Informe um valor maior que zero.');
        await api(path, {method: 'POST', signal, body: {amount_cents: form.get('kind') === 'debt' ? -cents : cents,
          reason: String(form.get('reason')).trim()}});
        await again();
      })));
  }
  return element('div', {class: 'stack'}, ...parts);
}

export async function clientsView(base, signal, save, model, canEdit) {
  const results = element('div', {class: 'stack'});
  const detail = element('div', {class: 'stack'});
  const search = element('input', {type: 'search', placeholder: 'Nome, celular ou CPF', 'aria-label': 'Buscar cliente', maxlength: 80});
  let timer;

  // Clientes com a conversa do WhatsApp na mão da equipe ganham a etiqueta "Atendimento humano".
  let human = new Map();
  const humanOf = (item) => human.get(item.id) ?? human.get(item.phone);
  const refreshHuman = async () => {
    const items = await humanConversations(base, signal);
    human = new Map(items.flatMap((row) => [[row.client_id, row], [row.phone, row]]).filter(([key]) => key));
  };

  async function open(id) {
    const item = await api(`${base}/clients/${resource(id)}`, {signal});
    if (signal?.aborted) return;
    const section = element('div', {class: 'stack'});
    const sections = [['history', 'Cadastro e histórico'], ['clinical', 'Prontuário'], ['packages', 'Pacotes'], ['credits', 'Saldo'], ['club', 'Clube'], ['budgets', 'Orçamentos']];
    const nav = element('nav', {class: 'form-actions clinic-tabs', 'aria-label': 'Ficha do cliente'});
    const show = async (key) => {
      for (const control of nav.children) control.setAttribute('aria-current', control.dataset.key === key ? 'page' : 'false');
      const again = () => show(key);
      if (key === 'history') section.replaceChildren(overview);
      else if (key === 'clinical') section.replaceChildren(await clinicalPanel(base, item, canEdit, signal));
      else if (key === 'packages') section.replaceChildren(await packagesPanel(base, item, model, signal, again));
      else if (key === 'credits') section.replaceChildren(await creditsPanel(base, item, canEdit, signal, again));
      else if (key === 'club') section.replaceChildren(await clientClubPanel(base, item, signal));
      else section.replaceChildren(await budgetsPanel(base, model, signal, again, item));
    };
    for (const [key, label] of sections) {
      const control = button(label, true);
      control.dataset.key = key;
      control.addEventListener('click', () => void show(key));
      nav.append(control);
    }
    const overview = element('div', {class: 'stack'},
      definitionList([
        ['Celular', formatPhone(item.phone) || '—'], ['E-mail', item.email || '—'],
        ['Nascimento', item.birth_date ? dateLabel(`${item.birth_date}T12:00:00Z`) : '—'],
        ['Contato autorizado', [item.whatsapp_opt_in && 'WhatsApp', item.email_opt_in && 'E-mail'].filter(Boolean).join(' e ') || 'Nenhum'],
      ]),
      element('h3', {}, 'Histórico'), history(item.history),
      element('details', {class: 'clinic-disclosure'}, element('summary', {}, 'Editar cadastro'),
        actionForm(clientFields(item), 'Salvar cliente', async (data) => {
          await save(`/clients/${resource(item.id)}`, {method: 'PUT', body: clientBody(data)}, 'Cliente salvo.', 'Já existe um cliente com este CPF.', {stay: true});
          await list();
          await open(item.id);
        })));
    const talk = humanOf(item);
    detail.replaceChildren(panel(item.full_name,
      talk ? element('p', {class: 'clinic-human'}, humanTag(talk.mode_reason),
        element('span', {}, ' Conversa do WhatsApp com a equipe (aba WhatsApp › Conversas).')) : null,
      nav, section));
    await show('history');
    detail.querySelector('h2')?.focus?.();
  }

  async function list() {
    const [items] = await Promise.all([api(`${base}/clients?${new URLSearchParams({search: search.value.trim()})}`, {signal}),
      refreshHuman()]);
    if (signal?.aborted) return;
    results.replaceChildren(table(['Cliente', 'Celular', 'Atendimentos', 'Último', 'Próximo', ''], items.map((item) => {
      const view = button('Abrir', true);
      view.addEventListener('click', () => void open(item.id));
      return [
        humanOf(item) ? element('span', {class: 'clinic-human'}, element('strong', {}, item.full_name), humanTag(humanOf(item).mode_reason))
          : element('strong', {}, item.full_name), formatPhone(item.phone) || '—',
        item.no_shows ? element('span', {}, `${item.visits} `, badge(`${item.no_shows} falta(s)`, 'warn')) : String(item.visits),
        item.last_visit ? dateLabel(item.last_visit) : '—', item.next_visit ? `${dateLabel(item.next_visit)} ${hour(item.next_visit)}` : '—', view,
      ];
    }), search.value ? 'Nenhum cliente encontrado.' : 'Nenhum cliente cadastrado ainda.'));
  }

  search.addEventListener('input', () => {
    clearTimeout(timer);
    timer = setTimeout(() => void list(), 300);
  });
  await list();
  return element('div', {class: 'stack'},
    panel('Clientes', field('Buscar', search), results,
      element('details', {class: 'clinic-disclosure'}, element('summary', {}, 'Cadastrar cliente'),
        actionForm(clientFields(null), 'Cadastrar cliente', async (data, form) => {
          const created = await save('/clients', {method: 'POST', body: clientBody(data)}, 'Cliente cadastrado.', 'Já existe um cliente com este CPF.', {stay: true});
          form.reset();
          await list();
          if (created) await open(created.id);
        }))),
    detail);
}
