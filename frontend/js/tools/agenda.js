import {api, ApiError, resource} from '../client.js';
import {
  actionForm, button, checkField, definitionList, element, field, focusHeading, inputField,
  muted, notice, panel, runAction, select, statusMessage, UserMessage,
} from '../ui.js';
import {formatPhone, normalizePhone} from './clients.js';

const timeZone = 'America/Sao_Paulo';
const localParts = new Intl.DateTimeFormat('en-CA', {
  timeZone, year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
});
const displayDate = new Intl.DateTimeFormat('pt-BR', {timeZone: 'UTC', weekday: 'long', day: '2-digit', month: 'long'});
const currency = new Intl.NumberFormat('pt-BR', {style: 'currency', currency: 'BRL'});
const weekdays = ['Segunda-feira', 'Terça-feira', 'Quarta-feira', 'Quinta-feira', 'Sexta-feira', 'Sábado', 'Domingo'];
const statusLabel = {
  scheduled: 'Agendado', confirmed: 'Confirmado', cancelled: 'Cancelado',
  completed: 'Concluído', no_show: 'Falta', blocked: 'Bloqueado',
};

// Comanda: formas de pagamento (taxa da maquininha descontada antes da comissão).
const paymentMethods = [['dinheiro', 'Dinheiro'], ['pix', 'Pix'], ['debito', 'Cartão de débito'], ['credito', 'Cartão de crédito']];
const methodLabel = Object.fromEntries(paymentMethods);
const money = (cents) => currency.format(cents / 100);
const percent = (bp) => `${(bp / 100).toLocaleString('pt-BR', {maximumFractionDigits: 2})}%`;
const share = (cents, bp) => Math.floor((cents * bp + 5000) / 10000);
const toBasisPoints = (value) => Math.round(Number(String(value).replace(',', '.')) * 100);
const lowStock = (items) => (items ?? []).filter((item) => item.active && item.track_stock && item.stock_quantity <= item.min_stock);

function localInput(value) {
  const parts = Object.fromEntries(localParts.formatToParts(new Date(value)).map(({type, value: part}) => [type, part]));
  return `${parts.year}-${parts.month}-${parts.day}T${parts.hour}:${parts.minute}`;
}

function shiftDate(day, days) {
  const date = new Date(`${day}T00:00:00Z`);
  date.setUTCDate(date.getUTCDate() + days);
  return date.toISOString().slice(0, 10);
}

function describeTime(slot, shownDay) {
  const start = localInput(slot.starts_at);
  const finish = localInput(slot.ends_at);
  const shownTime = (stamp) => {
    const day = stamp.slice(0, 10);
    const hours = stamp.slice(11);
    return day === shownDay ? hours : `${displayDate.format(new Date(`${day}T00:00:00Z`))}, ${hours}`;
  };
  return `${shownTime(start)}–${shownTime(finish)}`;
}

function optionsField(label, name, options, selected = '') {
  return field(label, select([['', 'Selecione'], ...options], {name, required: true}, selected));
}

function datetimeField(label, name, value) {
  return inputField(label, name, {type: 'datetime-local', value, required: true});
}

const pairs = (items) => items.map(({id, name}) => [id, name]);
const dayOptions = weekdays.map((day, index) => [String(index), day]);
const state = (active) => active ? 'Ativo' : 'Inativo';

function disclosure(title, ...content) {
  return element('details', {class: 'edit-disclosure'}, element('summary', {}, title), ...content);
}

function listOrEmpty(items, text) {
  return items.length ? element('div', {class: 'stack compact'}, items) : muted(text);
}

function createIdempotency() {
  let previous;
  let requestId;
  return (payload) => {
    const serialized = JSON.stringify(payload);
    if (previous !== serialized) {
      requestId = crypto.randomUUID();
      previous = serialized;
    }
    return {...payload, request_id: requestId};
  };
}

function appointmentForm(professionals, services, save, blocked = []) {
  const deduplicate = createIdempotency();
  return actionForm([
    element('div', {class: 'form-grid'},
      optionsField('Profissional', 'professional_id', pairs(professionals)),
      optionsField('Serviço', 'service_id', services.map((item) => [item.id, `${item.name} · ${item.duration_minutes} min`])),
      datetimeField('Início', 'starts_at'),
      inputField('Primeiro nome ou apelido', 'client_name', {maxlength: 120, required: true}),
      inputField('Telefone (opcional)', 'client_phone', {type: 'tel', maxlength: 20, autocomplete: 'off'},
        'Com DDD. Serve para contar as faltas do cliente.'),
    ),
  ], 'Registrar atendimento', (data) => {
    const body = Object.fromEntries(data);
    if (body.client_phone) {
      const phone = normalizePhone(body.client_phone);
      if (!phone) throw new UserMessage('Informe o telefone com DDD, por exemplo (11) 98888-7777.');
      if (blocked.includes(phone) && !window.confirm('Este telefone está bloqueado (Clientes). Agendar mesmo assim?')) return null;
      body.client_phone = phone;
    } else {
      delete body.client_phone;
    }
    return save('/appointments', {method: 'POST', body: deduplicate(body)}, 'Atendimento agendado.',
      {409: 'Confira se o atendimento cabe no expediente e se o período está disponível.',
        422: 'Confira os dados do agendamento e o telefone (com DDD).'});
  });
}

function blockForm(professionals, save) {
  const deduplicate = createIdempotency();
  return actionForm([
    element('div', {class: 'form-grid'},
      optionsField('Profissional', 'professional_id', pairs(professionals)),
      datetimeField('Início', 'starts_at'), datetimeField('Término', 'ends_at'),
      inputField('Motivo do bloqueio', 'label', {maxlength: 120, required: true}, 'Use uma descrição curta, como feriado ou folga.'),
    ),
  ], 'Registrar bloqueio', (data) => {
    if (data.get('ends_at') <= data.get('starts_at')) throw new UserMessage('O término precisa ser posterior ao início.');
    return save('/blocks', {method: 'POST', body: deduplicate(Object.fromEntries(data))},
      'Período bloqueado.', 'O bloqueio coincide com um atendimento ou outro bloqueio.');
  });
}

function slotActions(slot, save) {
  if (slot.kind === 'block' && slot.status === 'blocked') {
    const cancel = button('Remover bloqueio', true);
    const status = statusMessage();
    cancel.addEventListener('click', runAction(cancel, status, () => save(
      `/blocks/${resource(slot.id)}/cancel`, {method: 'POST'}, 'Bloqueio removido.',
    )));
    return element('div', {class: 'stack compact'}, cancel, status);
  }
  if (slot.kind !== 'appointment' || !['scheduled', 'confirmed'].includes(slot.status)) return null;

  const path = `/appointments/${resource(slot.id)}`;
  const states = [['cancelled', 'Cancelar']];
  if (slot.status === 'scheduled') states.unshift(['confirmed', 'Confirmar']);
  if (new Date(slot.starts_at) <= new Date()) states.push(['completed', 'Concluir'], ['no_show', 'Registrar falta']);
  return element('div', {class: 'stack'},
    actionForm([optionsField('Mudar estado', 'status', states)], 'Salvar estado', (data) => save(path,
      {method: 'PATCH', body: {status: data.get('status')}}, 'Estado atualizado.',
      'Este atendimento mudou de estado. Atualize a agenda e tente novamente.',
    )),
    actionForm([datetimeField('Novo início', 'starts_at', localInput(slot.starts_at))], 'Remarcar', (data) => save(path,
      {method: 'PATCH', body: {starts_at: data.get('starts_at')}}, 'Atendimento remarcado.',
      'Confira o expediente e outros atendimentos ou bloqueios nesse período.',
    )),
  );
}

// --- Comanda do atendimento --------------------------------------------------------------------

function actionButton(label, secondary, feedback, action) {
  const control = button(label, secondary);
  control.addEventListener('click', runAction(control, feedback, action));
  return control;
}

// Exportada para o painel do dia (barber-queue.js). `barber`: início do atendimento e serviços extras.
export function comandaPanel(model, view, canEdit, save, close, {barber = false} = {}) {
  const slot = model.slots.find((item) => item.id === view.slot && item.kind === 'appointment');
  if (!slot) return null;
  const professional = model.professionals.find((item) => item.id === slot.professional_id);
  const service = model.services.find((item) => item.id === slot.service_id);
  const offerings = new Map((model.offerings ?? []).map((item) => [item.id, item]));
  const path = `/appointments/${resource(slot.id)}`;
  const closed = ['cancelled', 'no_show'].includes(slot.status);
  const started = new Date(slot.starts_at) <= new Date();
  const feedback = statusMessage();

  // Situação: qualquer atendimento pode ser corrigido (o cliente veio afinal, faltou, foi cancelado).
  const statusButtons = element('div', {class: 'form-actions'});
  const change = (status, message) => () => save(path, {method: 'PATCH', body: {status}}, message, {
    409: 'Este atendimento mudou de situação. Atualize a agenda e tente novamente.',
    422: 'O atendimento ainda não começou.',
  });
  const hasCharges = Boolean(slot.payment_method) || slot.items.length > 0;
  const closing = (status, label, message) => actionButton(label, true, feedback, () => {
    const warning = hasCharges ? ' O pagamento registrado será desfeito e os produtos voltam ao estoque.' : '';
    return window.confirm(`${label} para ${slot.label}?${warning}`) ? change(status, message)() : null;
  });
  const active = ['scheduled', 'confirmed'].includes(slot.status);
  if (barber && active && !slot.started_at && localInput(slot.starts_at).slice(0, 10) === todayLocal()) {
    statusButtons.append(actionButton('Iniciar atendimento', false, feedback, () => save(`${path}/start`, {method: 'POST'},
      'Atendimento iniciado.', {409: 'Este atendimento mudou de situação. Atualize e tente novamente.',
        422: 'Só é possível iniciar no dia do atendimento, a partir de 1 hora antes.'})));
  }
  if (slot.status === 'scheduled') statusButtons.append(actionButton('Confirmar', true, feedback, change('confirmed', 'Atendimento confirmado.')));
  if (started && slot.status !== 'completed') {
    statusButtons.append(actionButton(slot.status === 'no_show' || slot.status === 'cancelled'
      ? 'Marcar como concluído' : 'Concluir sem pagamento', true, feedback, change('completed', 'Atendimento concluído.')));
  }
  if (started && slot.status !== 'no_show') statusButtons.append(closing('no_show', 'Registrar falta', 'Falta registrada.'));
  if (slot.status !== 'cancelled') statusButtons.append(closing('cancelled', 'Cancelar atendimento', 'Atendimento cancelado.'));

  const productsCents = slot.items.reduce((total, item) => total + item.quantity * item.unit_price_cents, 0);
  const serviceCents = slot.service_price_cents ?? 0;
  // Serviços extras (Barber Manager): já somados em service_price_cents.
  const extras = slot.extra_services ?? [];
  const serviceNames = new Map(model.services.map((item) => [item.id, item.name]));
  const baseCents = serviceCents - extras.reduce((total, item) => total + item.price_cents, 0);
  let servicesBlock = null;
  if (barber) {
    const rows = [element('div', {class: 'comanda-item'},
      element('span', {}, `${service?.name ?? 'Serviço agendado'} (agendado)`), element('strong', {}, money(baseCents)))];
    for (const extra of extras) {
      const row = element('div', {class: 'comanda-item'},
        element('span', {}, serviceNames.get(extra.service_id) ?? 'Serviço'), element('strong', {}, money(extra.price_cents)));
      if (!closed) {
        row.append(actionButton('Remover', true, feedback, () => save(`${path}/services/${resource(extra.id)}`,
          {method: 'DELETE'}, 'Serviço removido da comanda.')));
      }
      rows.push(row);
    }
    const activeServices = model.services.filter((item) => item.active);
    const extraRequest = createIdempotency();
    const extraForm = !closed && activeServices.length ? actionForm([optionsField('Serviço', 'service_id',
      activeServices.map((item) => [item.id, `${item.name} · ${money(item.price_cents)}`]))],
    'Adicionar serviço', (data) => save(`${path}/services`, {method: 'POST', body: extraRequest({
      service_id: data.get('service_id'),
    })}, 'Serviço lançado na comanda.', {409: 'Atendimento cancelado ou com falta não recebe serviços, ou o serviço está inativo.'})) : null;
    servicesBlock = [element('h3', {}, 'Serviços'), element('div', {class: 'stack compact'}, rows), extraForm];
  }
  const itemRows = slot.items.map((item) => {
    const offering = offerings.get(item.offering_id);
    const row = element('div', {class: 'comanda-item'},
      element('span', {}, `${item.quantity} × ${offering?.name ?? 'Produto'}`),
      element('strong', {}, money(item.quantity * item.unit_price_cents)));
    if (!closed) {
      row.append(actionButton('Remover', true, feedback, () => save(`${path}/items/${resource(item.id)}`,
        {method: 'DELETE'}, 'Produto removido; a quantidade voltou ao estoque.')));
    }
    return row;
  });
  const available = (model.offerings ?? []).filter((item) => item.active);
  const deduplicate = createIdempotency();
  const addForm = !closed && available.length ? actionForm([element('div', {class: 'form-grid'},
    optionsField('Produto', 'offering_id', available.map((item) => [item.id,
      `${item.name} · ${money(item.price_cents)}${item.track_stock ? ` · saldo ${item.stock_quantity}` : ''}`])),
    inputField('Quantidade', 'quantity', {type: 'number', min: 1, max: 999, value: 1, required: true}),
  )], 'Adicionar produto', (data) => save(`${path}/items`, {method: 'POST', body: deduplicate({
    offering_id: data.get('offering_id'), quantity: Number(data.get('quantity')),
  })}, 'Produto lançado e baixado do estoque.', {
    409: 'Estoque insuficiente para este produto ou o atendimento foi cancelado. Peça ao administrador para registrar a entrada em Cadastros.',
  })) : null;

  // Taxa e comissão: gravadas no pagamento; antes disso, estimativa com o cadastro atual.
  const fees = model.payment_fees ?? {};
  const method = slot.payment_method;
  const feeBp = method ? slot.payment_fee_bp : null;
  const commissionBp = method ? slot.commission_bp : professional?.commission_bp ?? 0;
  const productBp = method ? slot.product_commission_bp : professional?.product_commission_bp ?? 0;
  const totals = [[barber ? 'Serviços' : 'Serviço', money(serviceCents)], ['Produtos', money(productsCents)], ['Total a receber', money(serviceCents + productsCents)]];
  if (method) {
    const serviceFee = share(serviceCents, feeBp);
    const productFee = share(productsCents, feeBp);
    totals.push(['Forma de pagamento', `${methodLabel[method]} · taxa ${percent(feeBp)} (${money(serviceFee + productFee)})`],
      ['Comissão do barbeiro', `${money(share(serviceCents - serviceFee, commissionBp) + share(productsCents - productFee, productBp))} (serviço ${percent(commissionBp)}, produtos ${percent(productBp)}, sobre o valor sem a taxa)`]);
  } else if (canEdit) {
    totals.push(['Comissão (sem taxa)', `serviço ${percent(commissionBp)} · produtos ${percent(productBp)}`]);
  }

  let payment = null;
  if (!closed && (started || slot.status === 'completed')) {
    payment = actionForm([optionsField(method ? 'Alterar forma de pagamento' : 'Forma de pagamento', 'payment_method',
      paymentMethods.map(([key, label]) => [key, fees[key] ? `${label} (taxa ${percent(fees[key])})` : label]), method ?? '')],
    method ? 'Salvar forma de pagamento' : 'Registrar pagamento e concluir', (data) => save(`${path}/payment`, {
      method: 'PUT', body: {payment_method: data.get('payment_method')},
    }, 'Pagamento registrado.', {409: 'Atendimento cancelado ou com falta não recebe pagamento.'}));
  } else if (!closed) {
    payment = muted('A forma de pagamento é registrada depois do início do atendimento.');
  }
  const undo = method ? actionButton('Desfazer pagamento', true, feedback, () => (
    window.confirm('Desfazer o registro do pagamento? O atendimento continua concluído.')
      ? save(`${path}/payment`, {method: 'DELETE'}, 'Pagamento desfeito.') : null)) : null;

  const blockedClient = Boolean(slot.client_phone && (model.blocked_phones ?? []).includes(slot.client_phone));
  // Telefone do cliente: o administrador informa ou corrige (é por ele que as faltas são contadas).
  const phoneForm = canEdit ? disclosure(slot.client_phone ? 'Corrigir telefone do cliente' : 'Informar telefone do cliente',
    actionForm([inputField('Telefone', 'client_phone', {type: 'tel', maxlength: 20, autocomplete: 'off',
      value: slot.client_phone ? formatPhone(slot.client_phone) : ''}, 'Com DDD. Deixe vazio para remover.')],
    'Salvar telefone', (data) => {
      const typed = String(data.get('client_phone') ?? '').trim();
      const phone = typed ? normalizePhone(typed) : null;
      if (typed && !phone) throw new UserMessage('Informe o telefone com DDD, por exemplo (11) 98888-7777.');
      return save(`${path}/client`, {method: 'PUT', body: {client_phone: phone}}, phone ? 'Telefone salvo.' : 'Telefone removido.');
    })) : null;
  // Fechar fica no topo e sempre visível; as informações vão em colunas para caber na tela sem rolar.
  const closeButton = button('Fechar', true);
  closeButton.classList.add('comanda-close');
  closeButton.addEventListener('click', close);
  const done = view.message ? element('p', {class: 'status-message success', role: 'status'}, view.message) : null;
  const facts = definitionList([
    ['Horário', describeTime(slot, localInput(slot.starts_at).slice(0, 10))],
    ['Barbeiro', professional?.name ?? '—'], ['Serviço', service?.name ?? '—'],
    ['Telefone', slot.client_phone ? formatPhone(slot.client_phone) : 'Não informado'],
    ['Situação', slot.started_at && active ? `Em atendimento desde ${localInput(slot.started_at).slice(11, 16)}` : statusLabel[slot.status]],
  ]);
  const column = (...content) => element('div', {class: 'comanda-col'}, ...content);
  const section = element('section', {class: 'panel comanda'},
    element('div', {class: 'comanda-head'}, element('h2', {}, `Comanda · ${slot.label}`), closeButton),
    done,
    blockedClient ? notice('Cliente bloqueado (aba Clientes). No WhatsApp ele é atendido pela equipe.', true) : null,
    feedback,
    element('div', {class: 'comanda-columns'},
      column(facts, phoneForm, element('h3', {}, 'Alterar situação'),
        statusButtons.childElementCount ? statusButtons
          : muted('Atendimento cancelado antes do horário. Para atender, crie um novo agendamento.')),
      column(...(servicesBlock ?? []), element('h3', {}, 'Produtos consumidos'),
        itemRows.length ? element('div', {class: 'stack compact'}, itemRows) : muted('Nenhum produto lançado.'),
        addForm),
      column(element('h3', {}, 'Pagamento'), definitionList(totals), payment, undo)));
  return section;
}

// --- Quadro do dia: colunas por barbeiro, linhas de 15 minutos --------------------------------

const ROW_MINUTES = 15;
const boardStatus = {
  scheduled: 'Agendado', confirmed: 'Confirmado', completed: 'Concluído', no_show: 'Falta', blocked: 'Bloqueado',
};
const toMinutes = (clock) => Number(clock.slice(0, 2)) * 60 + Number(clock.slice(3, 5));
const clockLabel = (minutes) => `${String(Math.floor(minutes / 60)).padStart(2, '0')}:${String(minutes % 60).padStart(2, '0')}`;
const weekdayOf = (day) => (new Date(`${day}T12:00:00Z`).getUTCDay() + 6) % 7;
const todayLocal = () => localInput(new Date()).slice(0, 10);

function daySlots(model, day, ids) {
  return model.slots.filter((slot) => slot.status !== 'cancelled' && ids.has(slot.professional_id)
    && localInput(slot.starts_at).slice(0, 10) <= day && localInput(slot.ends_at).slice(0, 10) >= day);
}

function dayBoard(model, view, open) {
  const shown = model.professionals.filter((item) => item.active && (!view.professional || item.id === view.professional));
  if (!shown.length) return muted('Cadastre um barbeiro ativo para ver o quadro.');
  const ids = new Set(shown.map((item) => item.id));
  const weekday = weekdayOf(view.day);
  const hours = model.hours.filter((item) => item.active && item.weekday === weekday && ids.has(item.professional_id));
  const slots = daySlots(model, view.day, ids);
  const span = (slot) => {
    const start = localInput(slot.starts_at);
    const end = localInput(slot.ends_at);
    return [start.slice(0, 10) < view.day ? 0 : toMinutes(start.slice(11)),
      end.slice(0, 10) > view.day ? 1440 : toMinutes(end.slice(11))];
  };
  let first = Math.min(...hours.map((item) => toMinutes(item.opens_at)), ...slots.map((slot) => span(slot)[0]));
  let last = Math.max(...hours.map((item) => toMinutes(item.closes_at)), ...slots.map((slot) => span(slot)[1]));
  if (!Number.isFinite(first)) [first, last] = [8 * 60, 20 * 60];
  first = Math.floor(first / 60) * 60;
  last = Math.min(1440, Math.ceil(last / 60) * 60);
  const rows = (last - first) / ROW_MINUTES;
  const row = (minutes) => Math.round((Math.min(Math.max(minutes, first), last) - first) / ROW_MINUTES) + 2;

  const board = element('div', {class: 'day-board', role: 'table', 'aria-label': `Quadro de ${view.day}`});
  board.style.gridTemplateColumns = `4.6rem repeat(${shown.length}, minmax(13rem, 1fr))`;
  board.style.gridTemplateRows = `auto repeat(${rows}, 2rem)`;
  board.append(element('div', {class: 'board-corner'}));
  shown.forEach((professional, index) => {
    const own = hours.filter((item) => item.professional_id === professional.id);
    const capacity = own.reduce((total, item) => total + toMinutes(item.closes_at) - toMinutes(item.opens_at), 0);
    const appointments = slots.filter((slot) => slot.professional_id === professional.id && slot.kind === 'appointment');
    const busy = appointments.reduce((total, slot) => {
      const [start, end] = span(slot);
      return total + own.reduce((sum, item) => sum + Math.max(0,
        Math.min(end, toMinutes(item.closes_at)) - Math.max(start, toMinutes(item.opens_at))), 0);
    }, 0);
    const occupancy = capacity ? `${Math.round((busy / capacity) * 100)}% ocupado` : 'Sem expediente';
    const head = element('div', {class: 'board-head', role: 'columnheader'},
      element('strong', {}, professional.name),
      element('small', {}, `${appointments.length} atendimento${appointments.length === 1 ? '' : 's'} · ${occupancy}`));
    head.style.gridColumn = String(index + 2);
    board.append(head);
    for (let step = 0; step < rows; step += 1) {
      const minute = first + step * ROW_MINUTES;
      const open = own.some((item) => toMinutes(item.opens_at) <= minute && minute < toMinutes(item.closes_at));
      const cell = element('div', {class: `board-cell ${open ? 'open' : 'closed'}${minute % 60 === 0 ? ' hour' : ''}`});
      cell.style.gridColumn = String(index + 2);
      cell.style.gridRow = String(step + 2);
      board.append(cell);
    }
  });
  for (let minute = first; minute < last; minute += 60) {
    const label = element('div', {class: 'board-time'}, clockLabel(minute));
    label.style.gridRow = `${row(minute)} / span 4`;
    board.append(label);
  }
  const services = new Map(model.services.map((item) => [item.id, item.name]));
  for (const slot of slots) {
    const [start, end] = span(slot);
    const text = slot.kind === 'block' ? slot.label : `${slot.label}${slot.service_id ? ` · ${services.get(slot.service_id) ?? ''}` : ''}`;
    const title = `${clockLabel(start)}–${clockLabel(end)} · ${text} · ${boardStatus[slot.status] ?? ''}`;
    const blockedTag = slot.client_phone && (model.blocked_phones ?? []).includes(slot.client_phone) ? 'Cliente bloqueado' : '';
    const paid = [slot.payment_method ? `Pago · ${methodLabel[slot.payment_method]}` : '', blockedTag].filter(Boolean).join(' · ');
    const appointment = slot.kind === 'appointment';
    const block = element(appointment ? 'button' : 'div', {
      class: `board-slot ${slot.status}${slot.id === view.slot ? ' selected' : ''}`,
      title: appointment ? `${title} · clique para abrir a comanda` : title,
      ...(appointment ? {type: 'button', 'aria-label': `Abrir comanda: ${title}`} : {role: 'cell'}),
    }, element('strong', {}, `${clockLabel(start)}–${clockLabel(end)}`), element('span', {}, text),
    paid ? element('small', {}, paid) : null);
    if (appointment) block.addEventListener('click', () => open(slot.id));
    block.style.gridColumn = String([...ids].indexOf(slot.professional_id) + 2);
    block.style.gridRow = `${row(start)} / ${Math.max(row(end), row(start) + 1)}`;
    board.append(block);
  }
  if (view.day === todayLocal()) {
    const now = toMinutes(localInput(new Date()).slice(11));
    if (now >= first && now < last) {
      const line = element('div', {class: 'board-now', 'aria-hidden': 'true'});
      line.style.gridRow = String(row(now));
      line.style.gridColumn = `2 / ${shown.length + 2}`;
      board.append(line);
    }
  }
  const legend = element('p', {class: 'board-legend muted'},
    ...['scheduled', 'confirmed', 'completed', 'no_show', 'blocked'].map((status) => element('span', {class: `board-key ${status}`}, boardStatus[status])),
    element('span', {class: 'board-key free'}, 'Livre'), element('span', {class: 'board-key closed'}, 'Fora do expediente'));
  return element('div', {class: 'stack compact'}, element('div', {class: 'board-scroll'}, board), legend);
}

function boardPanel(model, view, load, redraw, open) {
  const inRange = (day) => day >= model.range_start && day < model.range_end;
  const go = async (day) => {
    view.day = day;
    if (inRange(day)) {
      redraw();
      return null;
    }
    const monday = shiftDate(day, -weekdayOf(day));
    await load(monday, shiftDate(monday, 7));
    return null;
  };
  const status = statusMessage();
  const actions = element('div', {class: 'form-actions board-toolbar'});
  for (const [label, target, secondary] of [['◀ Dia anterior', () => shiftDate(view.day, -1), true],
    ['Hoje', todayLocal, true], ['Próximo dia ▶', () => shiftDate(view.day, 1), true]]) {
    const control = button(label, secondary);
    control.addEventListener('click', runAction(control, status, () => go(target())));
    actions.append(control);
  }
  const date = element('input', {type: 'date', value: view.day, 'aria-label': 'Dia do quadro'});
  date.addEventListener('change', runAction(date, status, () => (date.value ? go(date.value) : null)));
  const professionals = model.professionals.filter((item) => item.active);
  const filter = select([['', 'Todos os barbeiros'], ...pairs(professionals)], {'aria-label': 'Filtrar por barbeiro'}, view.professional);
  filter.addEventListener('change', () => {
    view.professional = filter.value;
    redraw();
  });
  const refresh = button('Atualizar agenda');
  refresh.addEventListener('click', runAction(refresh, status, async () => {
    await load(model.range_start, model.range_end);
    return 'Agenda atualizada.';
  }));
  actions.append(field('Dia', date), field('Barbeiro', filter), refresh);
  const title = displayDate.format(new Date(`${view.day}T00:00:00Z`));
  return element('div', {class: 'board-panel'}, panel(`Quadro do dia · ${title[0].toUpperCase()}${title.slice(1)}`,
    muted('Clique em um atendimento para abrir a janela da comanda: situação, produtos e forma de pagamento.'),
    actions, status, dayBoard(model, view, open)));
}

function agendaList(model, canEdit, save, open) {
  const professionals = new Map(pairs(model.professionals));
  const services = new Map(pairs(model.services));
  const sections = new Map();
  for (const slot of model.slots) {
    const day = localInput(slot.starts_at).slice(0, 10);
    const firstDay = day < model.range_start ? model.range_start : day;
    if (!sections.has(firstDay)) sections.set(firstDay, []);

    const stateLabel = slot.kind === 'block' && slot.status === 'cancelled' ? 'Bloqueio removido' : statusLabel[slot.status];
    const title = `${describeTime(slot, firstDay)} · ${slot.label} · ${stateLabel}`;
    const metadata = [professionals.get(slot.professional_id)];
    if (slot.service_id) metadata.push(services.get(slot.service_id), currency.format(slot.service_price_cents / 100));
    if (slot.payment_method) metadata.push(`Pago · ${methodLabel[slot.payment_method]}`);
    const actions = canEdit && slotActions(slot, save);
    const opener = slot.kind === 'appointment' ? button('Abrir comanda', true) : null;
    opener?.addEventListener('click', () => open(slot.id));
    sections.get(firstDay).push(actions
      ? disclosure(title, muted(metadata.filter(Boolean).join(' · ')), opener, actions)
      : element('article', {class: 'record'}, element('strong', {}, title), muted(metadata.filter(Boolean).join(' · ')), opener));
  }

  return Array.from(sections, ([day, slots]) => panel(displayDate.format(new Date(`${day}T00:00:00Z`)), ...slots));
}

function scheduleView(model, canEdit, load, save, view, redraw) {
  const open = (id) => {
    view.slot = id;
    view.message = '';
    redraw();
  };
  if (view.day < model.range_start || view.day >= model.range_end) view.day = model.range_start;
  const start = model.range_start;
  const end = shiftDate(model.range_end, -1);
  const from = inputField('De', 'from', {type: 'date', value: start, required: true});
  const to = inputField('Até', 'to', {type: 'date', value: end, required: true});
  const rangeForm = actionForm([element('div', {class: 'form-grid'}, from, to)], 'Aplicar período', (values) => {
    const first = values.get('from');
    const last = values.get('to');
    if (first > last || last >= shiftDate(first, 31)) throw new UserMessage('Escolha um período de 1 a 31 dias.');
    return load(first, shiftDate(last, 1));
  });

  const duration = (Date.parse(model.range_end) - Date.parse(start)) / 86400000;
  const periods = element('div', {class: 'form-actions'});
  for (const [label, days] of [['Período anterior', -duration], ['Próximo período', duration]]) {
    const control = button(label, true);
    const status = statusMessage();
    control.addEventListener('click', runAction(control, status, () => load(shiftDate(start, days), shiftDate(model.range_end, days))));
    periods.append(control, status);
  }

  const attention = model.metrics;
  const metrics = element('div', {class: 'product-grid'}, [
    ['Agendados', attention.scheduled], ['Confirmados', attention.confirmed], ['Concluídos', attention.completed],
    ['Cancelados', attention.cancelled], ['Faltas', attention.no_show], ['Bloqueios', attention.blocked],
    ['Valor dos serviços concluídos', currency.format(attention.completed_amount_cents / 100)],
  ].map(([label, value]) => element('article', {class: 'product-card'}, element('strong', {}, String(value)), muted(label))));

  const professionals = model.professionals.filter(({active}) => active);
  const services = model.services.filter(({active}) => active);
  const create = canEdit ? panel('Novo registro', muted('Os horários usam o fuso de São Paulo.'),
    professionals.length && services.length && model.hours.some((item) => item.active)
      ? disclosure('Agendar atendimento', appointmentForm(professionals, services, save, model.blocked_phones ?? []))
      : muted('Cadastre profissional, serviço e expediente ativos para agendar.'),
    professionals.length ? disclosure('Bloquear horário', blockForm(professionals, save)) : null,
  ) : null;
  const filtered = view.professional
    ? {...model, slots: model.slots.filter((slot) => slot.professional_id === view.professional)} : model;
  const entries = agendaList(filtered, canEdit, save, open);
  return [
    boardPanel(model, view, load, redraw, open),
    panel('Período da agenda', rangeForm, periods),
    panel('Resumo do período (todos os barbeiros)', metrics), create,
    model.truncated ? notice('A lista mostra os primeiros 600 registros. Reduza o período para consultar os demais.') : null,
    ...(entries.length ? entries : [panel('Horários registrados', muted('Não há registros no período selecionado.'))]),
  ];
}

function percentField(label, name, bp, hint) {
  return inputField(label, name, {type: 'number', min: 0, max: 100, step: '.01', value: (bp ?? 0) / 100, required: true}, hint);
}

function professionalForm(item, save) {
  const fields = [element('div', {class: 'form-grid'},
    inputField('Nome', 'name', {value: item?.name, maxlength: 100, minlength: 2, required: true}),
    percentField('Comissão sobre serviços (%)', 'commission', item?.commission_bp, 'Calculada sobre o valor sem a taxa da forma de pagamento.'),
    percentField('Comissão sobre produtos (%)', 'product_commission', item?.product_commission_bp),
  )];
  if (item) fields.push(checkField('Profissional ativo', 'active', item.active));
  return actionForm(fields, item ? 'Salvar profissional' : 'Cadastrar profissional', (data) => save(
    item ? `/professionals/${resource(item.id)}` : '/professionals',
    {method: item ? 'PATCH' : 'POST', body: {
      name: data.get('name').trim(), active: item ? data.has('active') : true,
      commission_bp: toBasisPoints(data.get('commission')), product_commission_bp: toBasisPoints(data.get('product_commission')),
    }},
    'Profissional salvo.',
  ));
}

function feesForm(fees, save) {
  return actionForm([element('div', {class: 'form-grid'}, paymentMethods.map(([key, label]) => (
    percentField(`${label} (%)`, key, fees?.[key])
  )))], 'Salvar taxas', (data) => save('/payment-fees', {method: 'PUT', body: Object.fromEntries(
    paymentMethods.map(([key]) => [key, toBasisPoints(data.get(key))]),
  )}, 'Taxas salvas. Valem para os próximos pagamentos registrados.'));
}

function stockForm(item, save) {
  return actionForm([element('div', {class: 'form-grid'},
    inputField('Quantidade', 'change', {type: 'number', min: -1000000, max: 1000000, step: 1, required: true},
      'Positivo para entrada (compra); negativo para ajuste (perda, uso interno).'),
  )], 'Registrar movimento de estoque', (data) => {
    const change = Number(data.get('change'));
    if (!change) throw new UserMessage('Informe uma quantidade diferente de zero.');
    return save(`/offerings/${resource(item.id)}/stock`, {method: 'POST', body: {change}}, 'Estoque atualizado.',
      'O ajuste deixaria o saldo negativo.');
  });
}

function priceField(item) {
  return inputField('Preço em reais', 'price', {
    type: 'number', min: 0, max: 999999.99, step: '.01', value: item == null ? '' : item.price_cents / 100, required: true,
  });
}

function serviceForm(item, save) {
  const fields = [
    element('div', {class: 'form-grid'},
      inputField('Nome', 'name', {value: item?.name, maxlength: 120, minlength: 2, required: true}),
      inputField('Duração em minutos', 'duration_minutes', {type: 'number', min: 5, max: 480, value: item?.duration_minutes, required: true}),
      priceField(item),
    ),
  ];
  if (item) fields.push(checkField('Serviço ativo', 'active', item.active));
  return actionForm(fields, item ? 'Salvar serviço' : 'Cadastrar serviço', (data) => save(
    item ? `/services/${resource(item.id)}` : '/services',
    {method: item ? 'PATCH' : 'POST', body: {
      name: data.get('name').trim(), duration_minutes: Number(data.get('duration_minutes')),
      price_cents: Math.round(Number(data.get('price')) * 100), active: item ? data.has('active') : true,
    }}, 'Serviço salvo.',
  ));
}

function offeringForm(item, save) {
  const fields = [
    element('div', {class: 'form-grid'},
      inputField('Nome', 'name', {value: item?.name, maxlength: 120, minlength: 2, required: true}),
      priceField(item),
      item ? null : inputField('Saldo inicial', 'stock_quantity', {type: 'number', min: 0, max: 1000000, value: 0, required: true}),
      inputField('Estoque mínimo', 'min_stock', {type: 'number', min: 0, max: 1000000, value: item?.min_stock ?? 0, required: true},
        'Abaixo ou igual a este saldo, o produto aparece em "Produtos para comprar".'),
    ),
    field('Descrição (opcional)', element('textarea', {name: 'description', maxlength: 600, rows: 3}, item?.description ?? '')),
    checkField('Controlar estoque (a comanda baixa o saldo)', 'track_stock', item ? item.track_stock : true),
  ];
  if (item) fields.push(checkField('Produto ativo', 'active', item.active));
  return actionForm(fields, item ? 'Salvar produto' : 'Cadastrar produto', (data) => {
    const body = {
      name: data.get('name').trim(), description: data.get('description').trim(),
      price_cents: Math.round(Number(data.get('price')) * 100), active: item ? data.has('active') : true,
      track_stock: data.has('track_stock'), min_stock: Number(data.get('min_stock')),
    };
    if (!item) body.stock_quantity = Number(data.get('stock_quantity'));
    return save(item ? `/offerings/${resource(item.id)}` : '/offerings', {method: item ? 'PATCH' : 'POST', body}, 'Produto salvo.');
  });
}

// Exclusão definitiva. Item com histórico (serviço já agendado) é recusado: o portal orienta a desativar.
function deleteControl(kind, item, save) {
  const labels = {
    services: ['Excluir serviço', 'Serviço excluído.', 'Este serviço já foi usado em agendamentos e não pode ser excluído. Desmarque "Serviço ativo" para deixar de oferecê-lo e manter o histórico.'],
    offerings: ['Excluir produto', 'Produto excluído.', 'Não foi possível excluir o produto. Desative-o para deixar de oferecê-lo.'],
  };
  const [text, done, conflict] = labels[kind];
  const control = button(text, true);
  control.classList.add('danger');
  const feedback = statusMessage();
  control.addEventListener('click', runAction(control, feedback, async () => {
    if (!window.confirm(`Excluir "${item.name}" definitivamente? Esta ação não pode ser desfeita.`)) return null;
    await save(`/${kind}/${resource(item.id)}`, {method: 'DELETE'}, done, conflict);
    return null;
  }));
  return element('div', {class: 'stack compact'}, element('div', {class: 'form-actions'}, control), feedback);
}

function hoursForm(item, professionals, save) {
  const fields = [element('div', {class: 'form-grid'},
    item ? null : optionsField('Profissional', 'professional_id', pairs(professionals)),
    optionsField('Dia da semana', 'weekday', dayOptions, item ? String(item.weekday) : ''),
    inputField('Abertura', 'opens_at', {type: 'time', value: item?.opens_at.slice(0, 5), required: true}),
    inputField('Fechamento', 'closes_at', {type: 'time', value: item?.closes_at.slice(0, 5), required: true}),
  )];
  if (item) fields.push(checkField('Expediente ativo', 'active', item.active));
  return actionForm(fields, item ? 'Salvar expediente' : 'Cadastrar expediente', (data) => {
    const opens = data.get('opens_at');
    const closes = data.get('closes_at');
    if (opens >= closes) throw new UserMessage('O fechamento deve ser posterior à abertura, no mesmo dia.');
    const body = {weekday: Number(data.get('weekday')), opens_at: opens, closes_at: closes, active: item ? data.has('active') : true};
    if (!item) body.professional_id = data.get('professional_id');
    return save(item ? `/hours/${resource(item.id)}` : '/hours', {method: item ? 'PATCH' : 'POST', body},
      'Expediente salvo.', 'O horário se sobrepõe a outro expediente ou deixaria um atendimento fora do expediente.');
  });
}

function catalogView(model, canEdit, save) {
  const professionals = new Map(pairs(model.professionals));
  const professionalRows = model.professionals.map((item) => {
    const label = `${item.name} · comissão ${percent(item.commission_bp)} serviços, ${percent(item.product_commission_bp)} produtos · ${state(item.active)}`;
    return canEdit ? disclosure(label, professionalForm(item, save)) : muted(label);
  });
  const serviceRows = model.services.map((item) => {
    const label = `${item.name} · ${item.duration_minutes} min · ${currency.format(item.price_cents / 100)} · ${state(item.active)}`;
    return canEdit ? disclosure(label, serviceForm(item, save), deleteControl('services', item, save)) : muted(label);
  });
  const toBuy = lowStock(model.offerings);
  const productRows = (model.offerings ?? []).map((item) => {
    const stock = item.track_stock ? `saldo ${item.stock_quantity} (mín. ${item.min_stock})` : 'sem controle de estoque';
    const label = `${toBuy.includes(item) ? '⚠ ' : ''}${item.name} · ${currency.format(item.price_cents / 100)} · ${stock} · ${state(item.active)}`;
    if (canEdit) {
      return disclosure(label, offeringForm(item, save), item.track_stock ? disclosure('Entrada ou ajuste de estoque', stockForm(item, save)) : null,
        deleteControl('offerings', item, save));
    }
    return element('div', {class: 'record'}, element('strong', {}, label), item.description && muted(item.description));
  });
  const hourRows = model.hours.map((item) => {
    const label = `${professionals.get(item.professional_id)} · ${weekdays[item.weekday]} · ${item.opens_at.slice(0, 5)}–${item.closes_at.slice(0, 5)} · ${state(item.active)}`;
    return canEdit ? disclosure(label, hoursForm(item, model.professionals, save)) : muted(label);
  });
  const alert = canEdit && toBuy.length ? element('section', {class: 'panel stock-alert', role: 'alert'},
    element('h2', {}, `Produtos para comprar (${toBuy.length})`),
    muted('Estes produtos estão com saldo igual ou abaixo do estoque mínimo:'),
    element('ul', {}, toBuy.map((item) => element('li', {}, `${item.name}: saldo ${item.stock_quantity}, mínimo ${item.min_stock}`)))) : null;
  return [
    alert,
    panel('Profissionais', canEdit ? disclosure('Novo profissional', professionalForm(null, save)) : null,
      listOrEmpty(professionalRows, 'Nenhum profissional cadastrado.')),
    panel('Serviços', canEdit ? disclosure('Novo serviço', serviceForm(null, save)) : null,
      listOrEmpty(serviceRows, 'Nenhum serviço cadastrado.')),
    panel('Produtos', canEdit ? disclosure('Novo produto', offeringForm(null, save)) : null,
      listOrEmpty(productRows, 'Nenhum produto cadastrado.')),
    panel('Taxas das formas de pagamento',
      muted('Taxa cobrada pela maquininha ou banco em cada forma de pagamento. A comissão do barbeiro é calculada sobre o valor já sem a taxa.'),
      canEdit ? feesForm(model.payment_fees, save) : definitionList(paymentMethods.map(([key, label]) => [label, percent(model.payment_fees?.[key] ?? 0)]))),
    panel('Expediente semanal', muted('Cadastre faixas separadas no mesmo dia para representar pausas.'),
      canEdit && model.professionals.length ? disclosure('Novo horário', hoursForm(null, model.professionals, save)) : null,
      listOrEmpty(hourRows, 'Nenhum horário cadastrado.')),
  ];
}

function conversationView(config, canEdit, save, withBot = false) {
  const messages = [
    ['greeting', 'Saudação'], ['confirmation', 'Confirmação'], ['cancellation', 'Cancelamento'],
    ['handoff', 'Encaminhamento à equipe'], ['faq', 'Perguntas frequentes'],
  ];
  const numbers = [
    ['minimum_notice_minutes', 'Antecedência para agendar (min)', 0, 10080],
    ['booking_horizon_days', 'Período máximo para agendar (dias)', 1, 365],
    ['cancellation_notice_minutes', 'Antecedência para cancelamento automático futuro (min)', 0, 10080],
  ];
  const intro = muted(withBot
    ? 'O atendente do WhatsApp usa estes textos e regras. Um texto preenchido aqui vale no lugar do equivalente no Fluxo de conversação; vazio, vale o do fluxo. Use apenas informações gerais do estabelecimento.'
    : 'Os textos serão usados na futura integração do chatbot. Use apenas informações gerais do estabelecimento.');
  const details = canEdit ? actionForm([
    ...messages.map(([key, label]) => field(label, element('textarea', {name: key, rows: 3, maxlength: key === 'faq' ? 2000 : 600}, config[key]))),
    element('div', {class: 'form-grid'}, numbers.map(([key, label, min, max]) => inputField(label, key, {
      type: 'number', min, max, value: config[key], required: true,
    }))),
  ], 'Salvar configurações', (data) => {
    const body = Object.fromEntries(data);
    for (const [key] of numbers) body[key] = Number(body[key]);
    return save('/conversation', {method: 'PUT', body}, 'Configurações salvas.');
  }) : element('div', {class: 'stack compact'}, [...messages, ...numbers].map(([key, label]) => (
    element('div', {}, element('strong', {}, label), muted(config[key] === '' ? 'Sem texto cadastrado.' : String(config[key])))
  )));
  return [panel('Mensagens e regras', intro, details)];
}

export async function renderAgenda(target, {tenant, tool, signal, canEdit}) {
  const base = `/tenants/${resource(tenant.id)}/tools/${resource(tool.slug)}/agenda`;
  let model = await api(base, {signal});
  if (signal?.aborted) return;

  // O link de aceite do WhatsApp (#aceite=...) abre direto a aba de conexão.
  // #painel abre direto o painel do dia (endereço para a TV, totem ou tablet).
  let selected = tool.slug === 'barbearia' && (location.hash.startsWith('#aceite=') || location.hash === '#whatsapp')
    ? 'whatsapp' : tool.slug === 'barbearia' && location.hash === '#painel' ? 'panel' : 'agenda';
  let revision = 0;
  const today = todayLocal();
  const view = {
    day: today >= model.range_start && today < model.range_end ? today : model.range_start,
    professional: '',
    slot: '',
    message: '',
  };
  // A comanda abre numa janela própria do atendimento, sobre a agenda.
  const dialog = element('dialog', {class: 'comanda-dialog'});
  dialog.addEventListener('close', () => {
    if (!view.slot) return;
    view.slot = '';
    view.message = '';
    draw();
  });
  function syncComanda() {
    const body = selected === 'agenda' && view.slot
      ? comandaPanel(model, view, canEdit, save, () => dialog.close(), {barber: tool.slug === 'barbearia'}) : null;
    if (!body) {
      view.slot = '';
      if (dialog.open) dialog.close();
      dialog.replaceChildren();
      return;
    }
    dialog.replaceChildren(body);
    if (!dialog.open) dialog.showModal();
  }
  signal?.addEventListener('abort', () => { view.slot = ''; if (dialog.open) dialog.close(); dialog.remove(); });
  const content = element('div', {class: 'stack'});
  const feedback = statusMessage();
  const tabs = [['agenda', 'Agenda']];
  // Painel do dia (TV, totem ou tablet) e fila de espera: só no Barber Manager.
  if (tool.slug === 'barbearia') tabs.push(['panel', 'Painel'], ['queue', 'Fila de espera']);
  tabs.push(['occupancy', 'Ocupação']);
  if (canEdit) tabs.push(['closing', 'Fechamento'], ['clients', 'Clientes']);
  tabs.push(['catalog', 'Cadastros'], ['conversation', 'Configuração de conversa']);
  if (tool.slug === 'barbearia') {
    tabs.push(['attendance', 'Atendimentos'], ['whatsapp', 'WhatsApp'], ['flow', 'Fluxo de conversação']);
  }
  const navigation = element('nav', {class: 'form-actions', 'aria-label': 'Seções da agenda'});
  const controls = new Map(tabs.map(([key, label]) => {
    const tab = button(label, true);
    tab.addEventListener('click', () => {
      selected = key;
      draw();
      focusHeading(content);
    });
    navigation.append(tab);
    return [key, tab];
  }));

  async function load(first, last) {
    const current = ++revision;
    const query = new URLSearchParams({from: first, to: last});
    const next = await api(`${base}?${query}`, {signal});
    if (signal?.aborted || current !== revision) return;
    model = next;
    draw();
  }

  // Avisos no nome das abas: produtos para comprar e clientes no limite de faltas.
  function labels() {
    const toBuy = canEdit ? lowStock(model.offerings).length : 0;
    controls.get('catalog').textContent = toBuy ? `Cadastros · ${toBuy} para comprar` : 'Cadastros';
    const alerts = canEdit ? model.client_alerts ?? 0 : 0;
    if (controls.has('clients')) controls.get('clients').textContent = alerts ? `Clientes · ${alerts} com faltas` : 'Clientes';
  }

  // Recarrega a agenda sem redesenhar a aba aberta (ex.: depois de bloquear um cliente).
  async function refreshQuietly() {
    const query = new URLSearchParams({from: model.range_start, to: model.range_end});
    const next = await api(`${base}?${query}`, {signal}).catch(() => null);
    if (!next || signal?.aborted) return;
    model = next;
    labels();
  }

  async function save(path, options, message, conflict) {
    let result;
    try {
      result = await api(`${base}${path}`, {...options, signal});
    } catch (error) {
      const known = typeof conflict === 'string' ? {409: conflict} : conflict;
      if (known && error instanceof ApiError && known[error.status]) throw new UserMessage(known[error.status]);
      throw error;
    }
    if (signal?.aborted) return;
    const day = result?.starts_at && localInput(result.starts_at).slice(0, 10);
    const outside = day && (day < model.range_start || day >= model.range_end);
    feedback.className = 'status-message success';
    feedback.textContent = message;
    if (view.slot) view.message = message;
    try {
      await load(outside ? day : model.range_start, outside ? shiftDate(day, 7) : model.range_end);
    } catch {
      if (signal?.aborted) return;
      feedback.className = 'status-message error';
      feedback.textContent = `${message} Atualize a agenda para ver os dados atuais.`;
    }
  }

  // Cada aba carregada sob demanda recebe um sinal próprio, cancelado ao trocar de aba.
  let tabController;
  function tabSignal() {
    tabController?.abort();
    tabController = new AbortController();
    return signal ? AbortSignal.any([signal, tabController.signal]) : tabController.signal;
  }

  function draw() {
    if (selected !== 'agenda') syncComanda();
    const scoped = tabSignal();
    labels();
    for (const [key, control] of controls) {
      const active = key === selected;
      control.setAttribute('aria-pressed', String(active));
      control.className = active ? 'button' : 'button secondary';
    }
    if (selected === 'whatsapp') {
      const holder = element('div', {class: 'stack'});
      content.replaceChildren(holder);
      void import('./whatsapp.js')
        .then(({renderWhatsApp}) => renderWhatsApp(holder, {
          tenant, signal: scoped, integrated: {path: base.replace(/\/agenda$/, '/whatsapp'), name: tool.name},
        }))
        .catch((error) => {
          if (!scoped.aborted) holder.replaceChildren(notice(error instanceof UserMessage ? error.message : 'Não foi possível carregar o WhatsApp.', true));
        });
      return;
    }
    if (selected === 'panel' || selected === 'queue') {
      const holder = element('div', {class: 'stack'});
      content.replaceChildren(holder);
      void import('./barber-queue.js')
        .then(({renderPanel, renderQueue}) => (selected === 'panel'
          ? renderPanel(holder, {base, signal: scoped, companyName: tenant.name ?? '', canEdit})
          : renderQueue(holder, {base, signal: scoped, model})))
        .catch((error) => {
          if (!scoped.aborted) holder.replaceChildren(notice(error instanceof UserMessage ? error.message : 'Não foi possível carregar esta aba.', true));
        });
      return;
    }
    if (selected === 'occupancy') {
      const holder = element('div', {class: 'stack'});
      content.replaceChildren(holder);
      const staff = tool.slug === 'barbearia' ? ['Barbeiro', 'barbeiros'] : ['Profissional', 'profissionais'];
      void import('./occupancy.js')
        .then(({renderOccupancy}) => renderOccupancy(holder, {base, signal: scoped, professionals: model.professionals, staff}))
        .catch((error) => {
          if (!scoped.aborted) holder.replaceChildren(notice(error instanceof UserMessage ? error.message : 'Não foi possível carregar a ocupação.', true));
        });
      return;
    }
    if (selected === 'clients') {
      const holder = element('div', {class: 'stack'});
      content.replaceChildren(holder);
      void import('./clients.js')
        .then(({renderClients}) => renderClients(holder, {base, signal: scoped,
          // Atualiza o alerta da aba e as marcações da agenda depois de bloquear ou desbloquear.
          onChange: () => void refreshQuietly()}))
        .catch((error) => {
          if (!scoped.aborted) holder.replaceChildren(notice(error instanceof UserMessage ? error.message : 'Não foi possível carregar os clientes.', true));
        });
      return;
    }
    if (selected === 'closing') {
      const holder = element('div', {class: 'stack'});
      content.replaceChildren(holder);
      void import('./closing.js')
        .then(({renderClosing}) => renderClosing(holder, {base, signal: scoped, staff: tool.slug === 'barbearia' ? 'Barbeiro' : 'Profissional'}))
        .catch((error) => {
          if (!scoped.aborted) holder.replaceChildren(notice(error instanceof UserMessage ? error.message : 'Não foi possível carregar o fechamento.', true));
        });
      return;
    }
    if (selected === 'attendance') {
      const holder = element('div', {class: 'stack'});
      content.replaceChildren(holder);
      void import('./attendance.js')
        .then(({renderAttendance}) => renderAttendance(holder, {tenant, signal: scoped}))
        .catch((error) => {
          if (!scoped.aborted) holder.replaceChildren(notice(error instanceof UserMessage ? error.message : 'Não foi possível carregar os atendimentos.', true));
        });
      return;
    }
    if (selected === 'flow') {
      const holder = element('div', {class: 'stack'});
      content.replaceChildren(holder);
      void import('../flow-editor.js')
        .then(({renderFlowEditor}) => renderFlowEditor(holder, {path: base.replace(/\/agenda$/, '/flow'), canEdit, signal: scoped}))
        .catch((error) => {
          if (!scoped.aborted) holder.replaceChildren(notice(error instanceof UserMessage ? error.message : 'Não foi possível carregar o fluxo.', true));
        });
      return;
    }
    const sections = selected === 'catalog' ? catalogView(model, canEdit, save)
      : selected === 'conversation' ? conversationView(model.conversation, canEdit, save, tool.slug === 'barbearia')
        : scheduleView(model, canEdit, load, save, view, draw);
    content.replaceChildren(...sections.filter(Boolean));
    syncComanda();
  }

  target.replaceChildren(navigation, feedback, content, dialog);
  draw();

  // Mais espaço para o quadro: a página usa a largura da tela enquanto a ferramenta estiver aberta.
  document.body.classList.add('wide-tool');
  signal?.addEventListener('abort', () => document.body.classList.remove('wide-tool'));

  // A agenda se atualiza sozinha a cada minuto, exceto com formulário aberto ou em edição.
  const timer = setInterval(() => {
    const editing = view.slot || content.querySelector('details[open]') || content.contains(document.activeElement);
    if (selected === 'agenda' && !editing && !document.hidden) void load(model.range_start, model.range_end).catch(() => {});
  }, 60000);
  signal?.addEventListener('abort', () => clearInterval(timer));
}
