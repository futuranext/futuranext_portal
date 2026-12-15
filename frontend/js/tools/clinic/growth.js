// Clinic Manager: clube de assinatura, vale-presente, cashback, campanhas, cadastros repetidos,
// nota fiscal por comanda e os relatórios de retorno, horários e origem.
import {api, ApiError, resource} from '../../client.js';
import {actionForm, button, checkField, element, field, inputField, panel, runAction, select, statusMessage, UserMessage} from '../../ui.js';
import {certificatePanel} from '../fiscal.js';
import {counterForm, download, settingsForm} from '../nfse.js';
import {activeOnly, badge, centsInput, dateLabel, formatPhone, hour, money, options, percent, shiftMonth, table, toCents, today} from './common.js';

const isoDay = (value) => (value ? dateLabel(`${value}T12:00:00Z`) : '—');
const monthLabel = (value) => (value ? `${value.slice(5, 7)}/${value.slice(0, 4)}` : '—');
const months = ['Janeiro', 'Fevereiro', 'Março', 'Abril', 'Maio', 'Junho', 'Julho', 'Agosto', 'Setembro', 'Outubro', 'Novembro', 'Dezembro'];
const shortDays = ['Seg', 'Ter', 'Qua', 'Qui', 'Sex', 'Sáb', 'Dom'];

async function attempt(action, messages) {
  try {
    return await action();
  } catch (error) {
    if (error instanceof ApiError && messages[error.status]) throw new UserMessage(messages[error.status]);
    throw error;
  }
}

// Busca de cliente por nome, celular ou CPF, com a lista de resultados num <select>.
export function clientPicker(base, signal, label = 'Cliente') {
  const search = element('input', {type: 'search', placeholder: 'Nome, celular ou CPF', 'aria-label': `Buscar ${label.toLowerCase()}`});
  const pick = select([['', 'Busque o cliente']], {'aria-label': label});
  search.addEventListener('change', async () => {
    const found = search.value.trim().length >= 2 ? await api(`${base}/clients?${new URLSearchParams({search: search.value.trim()})}`, {signal}) : [];
    pick.replaceChildren(...[['', found.length ? 'Selecione o cliente' : 'Nenhum cliente encontrado'],
      ...found.map((item) => [item.id, `${item.full_name}${item.phone ? ` · ${formatPhone(item.phone)}` : ''}`])]
      .map(([value, text]) => element('option', {value}, text)));
  });
  return {search, pick};
}

// --- Clube de assinatura ------------------------------------------------------------------------

const subscriptionStatus = {active: ['Ativa', 'ok'], paused: ['Pausada', 'warn'], cancelled: ['Cancelada', 'off']};

function planForm(model, plan, onSave) {
  const procedures = activeOnly(model.procedures);
  const rows = element('div', {class: 'stack compact'});
  const addRow = (item = {}) => {
    const remove = button('Remover', true);
    const row = element('div', {class: 'form-actions'},
      select([['', 'Procedimento'], ...options(procedures)], {'aria-label': 'Procedimento do plano', 'data-role': 'procedure'}, item.procedure_id ?? ''),
      element('input', {type: 'number', min: 1, max: 60, value: item.sessions ?? 1, 'aria-label': 'Sessões por mês', class: 'clinic-qty', 'data-role': 'sessions'}),
      element('span', {class: 'muted'}, 'sessão(ões) por mês'), remove);
    remove.addEventListener('click', () => row.remove());
    rows.append(row);
  };
  (plan?.items?.length ? plan.items : [{}]).forEach(addRow);
  const more = button('Adicionar procedimento', true);
  more.addEventListener('click', () => addRow());
  return actionForm([
    inputField('Nome do plano', 'name', {required: true, minlength: 2, maxlength: 100, value: plan?.name ?? '', placeholder: 'Ex.: Clube Pele Perfeita'}),
    inputField('Mensalidade (R$)', 'price', {inputmode: 'decimal', required: true, value: centsInput(plan?.price_cents)}),
    inputField('Descrição', 'description', {maxlength: 500, value: plan?.description ?? ''}),
    field('Sessões incluídas a cada mês pago', element('div', {class: 'stack compact'}, rows, more)),
    checkField('Plano ativo (aceita novas assinaturas)', 'active', plan?.active ?? true),
  ], plan ? 'Salvar plano' : 'Criar plano', async (data) => {
    const items = [...rows.children].map((row) => ({procedure_id: row.querySelector('[data-role=procedure]').value,
      sessions: Number(row.querySelector('[data-role=sessions]').value)})).filter((item) => item.procedure_id);
    if (!items.length) throw new UserMessage('Inclua ao menos um procedimento no plano.');
    return onSave({name: String(data.get('name')).trim(), price_cents: toCents(data.get('price')),
      description: String(data.get('description')).trim(), active: data.get('active') === 'on', items});
  });
}

export async function clubView(base, model, canEdit, signal) {
  const holder = element('div', {class: 'stack'});
  const refresh = async () => {
    const [plans, subscriptions] = await Promise.all([api(`${base}/plans`, {signal}), api(`${base}/subscriptions`, {signal})]);
    if (signal?.aborted) return;
    const status = statusMessage();
    const planRows = plans.map((plan) => [element('strong', {}, plan.name), money(plan.price_cents),
      plan.items.map((item) => `${item.sessions}× ${item.procedure}`).join(', '), plan.active ? badge('Ativo', 'ok') : badge('Inativo', 'off'),
      canEdit ? element('details', {class: 'clinic-disclosure'}, element('summary', {}, 'Editar'), planForm(model, plan, async (body) => {
        await api(`${base}/plans/${resource(plan.id)}`, {method: 'PUT', signal, body});
        await refresh();
        return 'Plano salvo.';
      })) : '']);
    const subscriptionRows = subscriptions.map((item) => {
      const [label, tone] = subscriptionStatus[item.status];
      const actions = element('span', {class: 'clinic-inline'});
      for (const [next, text] of item.status === 'active' ? [['paused', 'Pausar'], ['cancelled', 'Cancelar']]
        : item.status === 'paused' ? [['active', 'Reativar'], ['cancelled', 'Cancelar']] : []) {
        const control = button(text, true);
        control.addEventListener('click', runAction(control, status, async () => {
          if (next === 'cancelled' && !window.confirm(`Cancelar a assinatura de ${item.client_name}? As sessões já pagas continuam valendo.`)) return null;
          await api(`${base}/subscriptions/${resource(item.id)}`, {method: 'PATCH', signal, body: {status: next}});
          await refresh();
          return 'Assinatura atualizada.';
        }));
        actions.append(control);
      }
      const month = item.status !== 'active' ? '—' : item.paid_this_month ? badge('Paga', 'ok') : badge('Em aberto', 'warn');
      return [element('strong', {}, item.client_name), item.plan, money(item.price_cents), badge(label, tone), month,
        monthLabel(item.last_paid_cycle), actions];
    });
    const {search, pick} = clientPicker(base, signal);
    const plan = select([['', 'Plano'], ...plans.filter((item) => item.active).map((item) => [item.id, `${item.name} · ${money(item.price_cents)}`])], {'aria-label': 'Plano'});
    const subscribe = button('Assinar');
    subscribe.addEventListener('click', runAction(subscribe, status, () => attempt(async () => {
      if (!pick.value || !plan.value) throw new UserMessage('Escolha o cliente e o plano.');
      await api(`${base}/subscriptions`, {method: 'POST', signal, body: {client_id: pick.value, plan_id: plan.value}});
      await refresh();
      return 'Assinatura criada. Cobre a mensalidade numa comanda ("Mensalidade do clube").';
    }, {409: 'Este cliente já tem esta assinatura ativa ou o plano está inativo.'})));
    const open = subscriptions.filter((item) => item.status === 'active' && !item.paid_this_month).length;
    holder.replaceChildren(
      panel('Assinantes',
        element('p', {class: 'muted'}, `A mensalidade é cobrada na comanda ("Mensalidade do clube"). Ao fechar a comanda, as sessões do mês entram no crédito do cliente e valem até o fim do mês. ${open ? `${open} mensalidade(s) deste mês em aberto.` : ''}`),
        table(['Cliente', 'Plano', 'Mensalidade', 'Situação', 'Este mês', 'Último mês pago', ''], subscriptionRows, 'Nenhuma assinatura.'),
        element('details', {class: 'clinic-disclosure'}, element('summary', {}, 'Nova assinatura'),
          element('div', {class: 'form-actions'}, search, pick, plan, subscribe)), status),
      panel('Planos do clube',
        table(['Plano', 'Mensalidade', 'Inclui por mês', 'Situação', ''], planRows, 'Nenhum plano cadastrado.'),
        canEdit ? element('details', {class: 'clinic-disclosure'}, element('summary', {}, 'Criar plano'), planForm(model, null, async (body) => {
          await api(`${base}/plans`, {method: 'POST', signal, body});
          await refresh();
          return 'Plano criado.';
        })) : null));
  };
  await refresh();
  return holder;
}

// Aba "Clube" na ficha do cliente.
export async function clientClubPanel(base, client, signal) {
  const items = await api(`${base}/clients/${resource(client.id)}/subscriptions`, {signal}).catch(() => []);
  return table(['Plano', 'Mensalidade', 'Situação', 'Este mês'], items.map((item) => [item.plan, money(item.price_cents),
    badge(...subscriptionStatus[item.status]), item.status !== 'active' ? '—' : item.paid_this_month ? badge('Paga', 'ok') : badge('Em aberto', 'warn')]),
  'Sem assinatura do clube. Assine em Marketing › Clube de assinatura.');
}

// --- Vale-presente ------------------------------------------------------------------------------

function giftState(card) {
  if (card.status === 'cancelled') return badge('Cancelado', 'off');
  if (card.expired) return badge('Vencido', 'off');
  if (card.balance_cents <= 0) return badge('Usado', 'off');
  return badge('Ativo', 'ok');
}

export async function giftCardsView(base, canEdit, signal) {
  const holder = element('div', {class: 'stack'});
  const refresh = async (code = '') => {
    const cards = await api(`${base}/gift-cards${code ? `?${new URLSearchParams({code})}` : ''}`, {signal});
    if (signal?.aborted) return;
    const status = statusMessage();
    const lookup = element('input', {type: 'search', maxlength: 8, value: code, placeholder: 'Código do vale', 'aria-label': 'Código do vale-presente', class: 'clinic-code'});
    const find = button('Consultar', true);
    find.addEventListener('click', () => void refresh(lookup.value.trim().toUpperCase()));
    const rows = cards.map((card) => {
      const cancel = button('Cancelar', true);
      cancel.addEventListener('click', runAction(cancel, status, () => attempt(async () => {
        if (!window.confirm(`Cancelar o vale ${card.code}? O saldo restante deixa de valer.`)) return null;
        await api(`${base}/gift-cards/${resource(card.id)}/cancel`, {method: 'POST', signal});
        await refresh(code);
        return 'Vale cancelado.';
      }, {409: 'Este vale já foi cancelado.'})));
      return [element('strong', {class: 'clinic-code'}, card.code), card.recipient_name || '—', card.buyer_name || '—', money(card.amount_cents),
        money(card.balance_cents), isoDay(card.expires_on), giftState(card),
        canEdit && card.status === 'active' && card.balance_cents > 0 ? cancel : ''];
    });
    holder.replaceChildren(panel('Vale-presente',
      element('p', {class: 'muted'}, 'O vale é vendido na comanda (item "Vale-presente") e passa a valer quando a comanda fecha. Para usar, escolha a forma de pagamento "Vale-presente" e informe o código: o valor é abatido do saldo.'),
      element('div', {class: 'form-actions'}, lookup, find),
      table(['Código', 'Presenteado', 'Comprado por', 'Valor', 'Saldo', 'Validade', 'Situação', ''], rows,
        code ? 'Nenhum vale com este código.' : 'Nenhum vale vendido ainda.'), status));
  };
  await refresh();
  return holder;
}

// --- Fidelidade (cashback) ----------------------------------------------------------------------

export async function loyaltyView(base, signal) {
  const loyalty = await api(`${base}/loyalty`, {signal});
  return panel('Programa de fidelidade (cashback)',
    element('p', {class: 'muted'}, 'Ao fechar a comanda, o cliente ganha um percentual do que pagou como crédito no saldo dele, para usar em qualquer atendimento ("Saldo do cliente" na comanda). Não conta o que foi pago com saldo ou vale-presente. Use 0% para desligar.'),
    actionForm([
      inputField('Cashback (%)', 'percent', {inputmode: 'decimal', required: true, value: String(loyalty.cashback_bp / 100).replace('.', ',')}, 'De 0 a 50%. Ex.: 5.'),
      inputField('Valor mínimo da comanda (R$)', 'minimum', {inputmode: 'decimal', value: centsInput(loyalty.cashback_min_cents)}, 'Abaixo disso a comanda não gera cashback.'),
    ], 'Salvar', async (data) => attempt(async () => {
      await api(`${base}/loyalty`, {method: 'PUT', signal, body: {cashback_bp: toCents(data.get('percent')), cashback_min_cents: toCents(data.get('minimum'))}});
      return 'Programa de fidelidade salvo.';
    }, {422: 'Use um percentual entre 0 e 50.'})));
}

// --- Campanhas ----------------------------------------------------------------------------------

const campaignStatus = {sending: ['Enviando', ''], done: ['Concluída', 'ok'], cancelled: ['Cancelada', 'off']};

export async function campaignsView(base, model, signal) {
  const holder = element('div', {class: 'stack'});
  const procedures = options(activeOnly(model.procedures));
  const multi = (label) => select(procedures, {multiple: true, size: Math.min(6, Math.max(3, procedures.length)), 'aria-label': label});
  const did = multi('Fez algum destes procedimentos');
  const never = multi('Nunca fez estes procedimentos');
  const number = (label, max) => element('input', {type: 'number', min: 0, max, 'aria-label': label, class: 'clinic-qty'});
  const minDays = number('Último atendimento há pelo menos (dias)', 3650);
  const maxDays = number('Último atendimento há no máximo (dias)', 3650);
  const visits = number('Mínimo de atendimentos', 1000);
  const birthday = select([['', 'Qualquer mês'], ...months.map((name, index) => [String(index + 1), name])], {'aria-label': 'Aniversário no mês'});
  const source = element('input', {maxlength: 80, placeholder: 'Ex.: Instagram', 'aria-label': 'Como conheceu'});
  const pack = select([['', 'Tanto faz'], ['true', 'Com pacote ou sessões pagas'], ['false', 'Sem pacote']], {'aria-label': 'Pacote ativo'});
  const noFuture = element('input', {type: 'checkbox'});
  const filters = () => {
    const pickIds = (control) => [...control.selectedOptions].map((item) => item.value);
    const value = (control) => (control.value === '' ? null : Number(control.value));
    return {did_procedure_ids: pickIds(did), never_procedure_ids: pickIds(never), last_visit_min_days: value(minDays),
      last_visit_max_days: value(maxDays), min_visits: value(visits), birthday_month: value(birthday), referral_source: source.value.trim(),
      has_active_package: pack.value === '' ? null : pack.value === 'true', no_future_appointment: noFuture.checked};
  };
  const result = element('div', {class: 'stack compact'});
  const status = statusMessage();
  const preview = button('Ver quem recebe', true);
  preview.addEventListener('click', runAction(preview, status, async () => {
    const found = await api(`${base}/campaigns/preview`, {method: 'POST', signal, body: {filters: filters()}});
    result.replaceChildren(...[element('p', {}, element('strong', {}, `${found.total} cliente(s) no filtro`),
      `, ${found.reachable} com WhatsApp autorizado (só estes recebem).`),
    table(['Cliente', 'Atendimentos', 'Último', 'Recebe?'], found.sample.map((row) => [row.full_name, String(row.visits),
      row.last_visit ? dateLabel(row.last_visit) : '—', row.reachable ? badge('Sim', 'ok') : badge('Sem autorização', 'off')]), 'Ninguém neste filtro.'),
    found.total > found.sample.length ? element('p', {class: 'muted'}, `Mostrando ${found.sample.length} de ${found.total}.`) : null].filter(Boolean));
    return null;
  }));
  const name = element('input', {maxlength: 100, placeholder: 'Ex.: Volta da limpeza de pele', 'aria-label': 'Nome da campanha'});
  const message = element('textarea', {rows: 4, maxlength: 700, 'aria-label': 'Mensagem'}, 'Oi {nome}! Sentimos sua falta. Que tal agendar sua próxima sessão? Responda esta mensagem que a gente encontra um horário.');
  const send = button('Criar e enviar');
  send.addEventListener('click', runAction(send, status, () => attempt(async () => {
    if (name.value.trim().length < 2 || message.value.trim().length < 5) throw new UserMessage('Dê um nome à campanha e escreva a mensagem.');
    if (!window.confirm('Enviar a mensagem pelo WhatsApp para os clientes do filtro que autorizaram? O envio é gradual e pode ser cancelado.')) return null;
    await api(`${base}/campaigns`, {method: 'POST', signal, body: {name: name.value.trim(), message: message.value.trim(), filters: filters()}});
    await refresh();
    return 'Campanha criada. As mensagens saem aos poucos pelo atendente do WhatsApp.';
  }, {409: 'Nenhum cliente deste filtro autorizou mensagens pelo WhatsApp.'})));
  const list = element('div', {});
  async function refresh() {
    const campaigns = await api(`${base}/campaigns`, {signal});
    if (signal?.aborted) return;
    list.replaceChildren(table(['Criada em', 'Campanha', 'Destinatários', 'Enviadas', 'Na fila', 'Não enviadas', 'Situação', ''], campaigns.map((item) => {
      const stop = button('Cancelar envio', true);
      stop.addEventListener('click', runAction(stop, status, async () => {
        await api(`${base}/campaigns/${resource(item.id)}/cancel`, {method: 'POST', signal});
        await refresh();
        return 'Envio cancelado. As mensagens já enviadas não voltam.';
      }));
      return [`${dateLabel(item.created_at)} ${hour(item.created_at)}`, element('strong', {}, item.name), String(item.total), String(item.sent),
        String(item.pending), String(item.failed), badge(...campaignStatus[item.status]), item.status === 'sending' ? stop : ''];
    }), 'Nenhuma campanha ainda.'));
  }
  await refresh();
  holder.replaceChildren(
    panel('Nova campanha pelo WhatsApp',
      element('p', {class: 'muted'}, 'Escolha quem recebe combinando os filtros (todos precisam valer). Só recebem clientes ativos que autorizaram WhatsApp e não pediram para sair; a mensagem vai com a instrução "SAIR". Exemplo: fez Drenagem e nunca fez Limpeza de pele.'),
      element('div', {class: 'clinic-filters'},
        field('Fez algum destes procedimentos', did, 'Ctrl/Cmd + clique para escolher vários.'), field('Nunca fez estes procedimentos', never),
        field('Último atendimento há pelo menos (dias)', minDays), field('Último atendimento há no máximo (dias)', maxDays),
        field('Mínimo de atendimentos concluídos', visits), field('Aniversário no mês', birthday),
        field('Como conheceu a clínica (contém)', source), field('Pacote ou sessões pagas', pack),
        element('label', {class: 'check'}, noFuture, 'Sem horário marcado daqui para frente')),
      element('div', {class: 'form-actions'}, preview), result,
      field('Nome da campanha (só para a clínica)', name), field('Mensagem', message, 'Use {nome} para o primeiro nome do cliente. Até 700 caracteres.'),
      element('div', {class: 'form-actions'}, send), status),
    panel('Campanhas enviadas', list));
  return holder;
}

// --- Cadastros repetidos ------------------------------------------------------------------------

export async function duplicatesView(base, signal) {
  const holder = element('div', {class: 'stack'});
  const refresh = async () => {
    const groups = await api(`${base}/client-duplicates`, {signal});
    if (signal?.aborted) return;
    const status = statusMessage();
    const blocks = groups.map((group) => {
      const [first, ...others] = group.clients;
      const keep = select(group.clients.map((item) => [item.id, item.full_name]), {'aria-label': 'Cadastro que fica'}, first.id);
      const rows = group.clients.map((item) => [element('strong', {}, item.full_name), formatPhone(item.phone) || '—', item.cpf || '—',
        item.email || '—', String(item.visits), dateLabel(item.created_at)]);
      const merge = button('Juntar no cadastro escolhido');
      merge.addEventListener('click', runAction(merge, status, async () => {
        const kept = group.clients.find((item) => item.id === keep.value);
        const gone = group.clients.filter((item) => item.id !== keep.value);
        if (!window.confirm(`Juntar ${gone.length} cadastro(s) em "${kept.full_name}"? Agenda, prontuário, comandas, pacotes e saldo passam para ele e os outros ficam inativos. Não dá para desfazer.`)) return null;
        for (const item of gone) await api(`${base}/client-merge`, {method: 'POST', signal, body: {keep_id: kept.id, duplicate_id: item.id}});
        await refresh();
        return 'Cadastros juntados.';
      }));
      return element('section', {class: 'clinic-editor-panel'}, element('h3', {}, `${group.reason}: ${first.full_name}${others.length ? ` (+${others.length})` : ''}`),
        table(['Nome', 'Celular', 'CPF', 'E-mail', 'Atendimentos', 'Cadastrado em'], rows),
        element('div', {class: 'form-actions'}, element('span', {}, 'Manter:'), keep, merge));
    });
    holder.replaceChildren(panel('Cadastros repetidos',
      element('p', {class: 'muted'}, 'Clientes ativos com o mesmo celular ou o mesmo nome. Ao juntar, tudo do cadastro repetido passa para o que fica (dados em branco são completados) e o repetido fica inativo.'),
      ...(blocks.length ? blocks : [element('p', {class: 'muted'}, 'Nenhum cadastro repetido encontrado.')]), status));
  };
  await refresh();
  return holder;
}

// --- Nota fiscal --------------------------------------------------------------------------------

const invoiceStatus = {enviando: ['Enviando', ''], emitida: ['Emitida', 'ok'], rejeitada: ['Rejeitada', 'warn'], verificar: ['Sem resposta', 'warn']};

function downloadXml(base, invoice, signal) {
  const control = button('Baixar XML', true);
  const status = statusMessage();
  control.addEventListener('click', runAction(control, status, async () => {
    await download(`${base}/invoices/${resource(invoice.id)}/xml`, `NFSe_${invoice.nfse_number || 'emitida'}.xml`, signal);
    return null;
  }));
  return element('span', {class: 'clinic-inline'}, control, status);
}

function invoiceRows(base, invoices, signal) {
  return invoices.map((item) => [`${dateLabel(item.created_at)} ${hour(item.created_at)}`, item.taker_name, money(item.amount_cents),
    `${item.dps_series}/${item.dps_number}`, item.nfse_number || '—', badge(...invoiceStatus[item.status]),
    item.message || '', item.has_xml ? downloadXml(base, item, signal) : '']);
}

export async function fiscalView(base, tenantId, signal, canEdit) {
  const fiscalBase = `/tenants/${resource(tenantId)}/tools/clinica/fiscal`;
  const holder = element('div', {class: 'stack'});
  const refresh = async () => {
    const [state, invoices] = await Promise.all([api(fiscalBase, {signal}), api(`${base}/invoices`, {signal})]);
    if (signal?.aborted) return;
    const editable = canEdit && state.can_edit;
    holder.replaceChildren(...[
      panel('Nota fiscal de serviço (NFS-e) por comanda',
        element('p', {class: 'muted'}, 'A nota é emitida pelo Emissor Nacional na comanda fechada (botão "Emitir nota fiscal"). Entram só os serviços (procedimentos, pacotes e mensalidades do clube), com o desconto rateado; produtos e vale-presente ficam fora. O tomador é o cliente da comanda (precisa de CPF no cadastro) ou outra pessoa/empresa informada na hora.')),
      certificatePanel(fiscalBase, state, editable, signal),
      editable ? element('section', {class: 'panel'}, element('h2', {}, 'Parâmetros da nota'),
        element('p', {class: 'muted'}, 'Confira cada campo com a contabilidade. Comece em produção restrita para testar.'),
        settingsForm(fiscalBase, state, signal, () => void refresh(), {descriptionHint: 'Use {servicos} para a lista dos serviços da comanda, {tomador} e {valor}. Exemplo: Serviços de estética: {servicos}. Em branco, a nota leva só a lista dos serviços.'})) : null,
      editable && state.settings ? element('section', {class: 'panel'}, element('h2', {}, 'Numeração'),
        element('p', {class: 'muted'}, 'A numeração da clínica é separada da ferramenta Emissor Nacional. Se usar as duas com o mesmo CNPJ, use séries diferentes.'),
        counterForm(fiscalBase, state, signal, `${base}/invoice-counter`)) : null,
      panel('Últimas notas', table(['Data', 'Tomador', 'Valor', 'DPS', 'NFS-e', 'Situação', 'Mensagem', ''], invoiceRows(base, invoices, signal), 'Nenhuma nota emitida ainda.'))].filter(Boolean));
  };
  await refresh();
  return holder;
}

// Bloco da comanda fechada: notas emitidas e botão para emitir.
export async function invoicePanel(base, sale, signal) {
  const box = element('div', {class: 'stack compact'});
  const status = statusMessage();
  const draw = async () => {
    const invoices = await api(`${base}/sales/${resource(sale.id)}/invoices`, {signal}).catch(() => []);
    if (signal?.aborted) return;
    const done = invoices.some((item) => item.status === 'emitida');
    const taker = element('input', {maxlength: 20, placeholder: 'CPF ou CNPJ (opcional)', 'aria-label': 'CPF ou CNPJ do tomador'});
    const name = element('input', {maxlength: 300, placeholder: 'Nome do tomador (opcional)', 'aria-label': 'Nome do tomador'});
    const emit = button(invoices.some((item) => item.status === 'verificar' || item.status === 'enviando') ? 'Consultar e emitir de novo' : 'Emitir nota fiscal');
    emit.addEventListener('click', runAction(emit, status, () => attempt(async () => {
      const result = await api(`${base}/sales/${resource(sale.id)}/invoice`, {method: 'POST', signal, detail: true, timeoutMs: 120000,
        body: {taker_document: taker.value.trim(), taker_name: name.value.trim()}});
      await draw();
      return result.status === 'emitida' ? `NFS-e ${result.nfse_number ?? ''} emitida.` : result.status === 'rejeitada'
        ? 'A nota foi rejeitada. Veja a mensagem abaixo.' : 'Sem resposta do Emissor Nacional. Tente de novo em alguns minutos.';
    }, {503: 'O cofre de certificados não está configurado. Fale com a FuturaNext.'})));
    box.replaceChildren(...[element('h3', {}, 'Nota fiscal'),
      invoices.length ? table(['Data', 'Tomador', 'Valor', 'DPS', 'NFS-e', 'Situação', 'Mensagem', ''], invoiceRows(base, invoices, signal)) : null,
      done ? null : element('div', {class: 'form-actions'}, taker, name, emit),
      done ? null : element('p', {class: 'muted'}, 'Em branco, o tomador é o cliente da comanda (com CPF no cadastro).'), status].filter(Boolean));
  };
  await draw();
  return box;
}

// --- Relatórios extras --------------------------------------------------------------------------

function heatmap(cells) {
  if (!cells.length) return element('p', {class: 'muted'}, 'Nenhum atendimento no período.');
  const hours = cells.map((cell) => cell.hour);
  const first = Math.min(...hours);
  const last = Math.max(...hours);
  const peak = Math.max(...cells.map((cell) => cell.total));
  const at = new Map(cells.map((cell) => [`${cell.weekday}:${cell.hour}`, cell.total]));
  const columns = Array.from({length: last - first + 1}, (_, index) => first + index);
  return element('div', {class: 'clinic-table-wrap'}, element('table', {class: 'clinic-heat'},
    element('caption', {class: 'muted'}, 'Atendimentos por dia da semana e hora de início (quanto mais escuro, mais movimento).'),
    element('thead', {}, element('tr', {}, element('th', {scope: 'col'}, ''), columns.map((value) => element('th', {scope: 'col'}, `${String(value).padStart(2, '0')}h`)))),
    element('tbody', {}, shortDays.map((day, weekday) => element('tr', {}, element('th', {scope: 'row'}, day), columns.map((value) => {
      const total = at.get(`${weekday}:${value}`) ?? 0;
      const level = total ? Math.max(1, Math.ceil((total / peak) * 5)) : 0;
      return element('td', {class: `heat-${level}`, title: `${day} ${value}h: ${total} atendimento(s)`}, total ? String(total) : '');
    }))))));
}

// Clientes › Relacionamento: aniversariantes, sem retorno, taxa de retorno, horários e origem (sem valores).
export async function relationshipView(base, signal) {
  const holder = element('div', {class: 'stack'});
  const period = {from: `${today().slice(0, 8)}01`, to: null};
  const refresh = async () => {
    const to = period.to ?? shiftMonth(period.from, 1);
    const data = await attempt(() => api(`${base}/client-insights?${new URLSearchParams({from: period.from, to})}`, {signal}),
      {422: 'Escolha um período de 1 a 366 dias.'});
    if (signal?.aborted) return;
    const first = element('input', {type: 'date', value: period.from, 'aria-label': 'Início'});
    const last = element('input', {type: 'date', value: to, 'aria-label': 'Fim (exclusivo)'});
    const apply = button('Ver período', true);
    apply.addEventListener('click', () => { period.from = first.value; period.to = last.value; void refresh(); });
    const month = months[Number(period.from.slice(5, 7)) - 1];
    holder.replaceChildren(
      panel(`Aniversariantes de ${month.toLowerCase()}`,
        table(['Cliente', 'Celular', 'Aniversário'], data.birthdays.map((row) => [row.full_name, formatPhone(row.phone) || '—',
          isoDay(row.birth_date).slice(0, 5)]), 'Nenhum aniversariante neste mês.'),
        element('p', {class: 'muted'}, 'Para mandar parabéns a todos de uma vez, use Marketing › Campanhas com o filtro "Aniversário no mês".')),
      panel('Clientes sem retorno há mais de 90 dias',
        table(['Cliente', 'Celular', 'Último atendimento'], data.inactive_clients.map((row) => [row.full_name, formatPhone(row.phone) || '—',
          dateLabel(row.last_visit)]), 'Nenhum cliente sem retorno.')),
      panel('Retorno, horários e origem no período',
        element('div', {class: 'form-actions'}, first, element('span', {}, 'até'), last, apply), reportExtras(data)));
  };
  await refresh();
  return holder;
}

export function reportExtras(report) {
  const back = report.returning ?? {served: 0, came_back: 0, first_timers: 0, rate: 0};
  const origins = report.origins ?? [];
  const total = origins.reduce((sum, row) => sum + row.clients, 0);
  return element('div', {class: 'stack'},
    element('h3', {}, 'Retorno dos clientes'),
    element('div', {class: 'clinic-tiles'},
      element('div', {class: 'clinic-tile'}, element('span', {class: 'muted'}, 'Atendidos no período'), element('strong', {}, String(back.served))),
      element('div', {class: 'clinic-tile'}, element('span', {class: 'muted'}, 'Voltaram ou já marcaram'), element('strong', {}, String(back.came_back))),
      element('div', {class: 'clinic-tile'}, element('span', {class: 'muted'}, 'Taxa de retorno'), element('strong', {}, percent(Math.round(back.rate * 10000)))),
      element('div', {class: 'clinic-tile'}, element('span', {class: 'muted'}, 'Primeira visita'), element('strong', {}, String(back.first_timers)))),
    element('h3', {}, 'Horários mais procurados'), heatmap(report.heatmap ?? []),
    element('h3', {}, 'Como os novos clientes conheceram a clínica'),
    table(['Origem', 'Novos clientes', 'Participação'], origins.map((row) => [row.source, String(row.clients),
      percent(total ? Math.round((row.clients / total) * 10000) : 0)]), 'Nenhum cliente novo no período.'));
}
