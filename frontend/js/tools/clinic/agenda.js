// Agenda do Clinic Manager: dia por profissional, novo agendamento por horários livres, encaixe,
// situação do atendimento, remarcação e bloqueios de profissional, sala ou equipamento.
import {api, resource} from '../../client.js';
import {
  actionForm, button, combobox, element, field, inputField, panel, runAction, select, statusMessage,
  UserMessage,
} from '../../ui.js';
import {clientBody, clientFields} from './clients.js';
import {
  activeOnly, agendaRange, badge, byId, formatPhone, hour, local, localSearch, longDay, mondayOf, money, monthStart, nextActions, options,
  requestId, shiftDate, shiftMonth, statusLabel, today, weekdayOf,
} from './common.js';

const tone = {scheduled: '', confirmed: 'ok', checked_in: 'info', completed: 'ok', cancelled: 'off', no_show: 'warn', blocked: 'off'};

function entriesOf(model, day, professional) {
  return model.appointments.filter((item) => local(item.starts_at).slice(0, 10) === day
    && (!professional || item.professional_id === professional));
}

// Confirmação pelo WhatsApp: texto pronto (com emojis) e editável; a conversa passa para a equipe e o
// atendimento só vira "Confirmado" quando a equipe marcar na agenda.
function confirmationBlock(item, view) {
  const status = statusMessage();
  const message = element('textarea', {maxlength: 2000, 'aria-label': 'Mensagem de confirmação'});
  const send = button('Enviar confirmação');
  const info = element('p', {class: 'muted'});
  const box = element('div', {class: 'clinic-confirm'}, info, message, element('div', {class: 'form-actions'}, send), status);
  const block = element('details', {class: 'clinic-more'}, element('summary', {}, 'Confirmação pelo WhatsApp'), box);
  let loaded = false;
  function describe(draft) {
    const notes = [];
    if (!draft.connected) notes.push('WhatsApp não conectado (aba WhatsApp).');
    if (!draft.phone) notes.push('Cliente sem celular válido no cadastro.');
    if (draft.opted_out) notes.push('Cliente pediu para não receber mensagens (SAIR).');
    if (draft.phone && !draft.whatsapp_opt_in) notes.push('Cliente sem autorização de WhatsApp no cadastro.');
    if (draft.sent_at) notes.push(`Confirmação já enviada em ${new Date(draft.sent_at).toLocaleString('pt-BR', {dateStyle: 'short', timeStyle: 'short'})}.`);
    notes.push('A resposta do cliente aparece em WhatsApp › Conversas; marque "Confirmar" aqui na agenda.');
    info.textContent = notes.join(' ');
    send.disabled = !draft.connected || !draft.phone || draft.opted_out;
  }
  block.addEventListener('toggle', async () => {
    if (!block.open || loaded) return;
    loaded = true;
    send.disabled = true;
    try {
      const draft = await view.confirmation.draft(item.id);
      message.value = draft.text;
      describe(draft);
    } catch (error) {
      loaded = false;
      status.className = 'status-message error';
      status.textContent = error instanceof UserMessage ? error.message : 'Não foi possível preparar a mensagem.';
    }
  });
  let pending = requestId();
  send.addEventListener('click', runAction(send, status, async () => {
    const text = message.value.trim();
    if (!text) throw new UserMessage('Escreva a mensagem.');
    const draft = await view.confirmation.send(item.id, text, pending);
    pending = requestId();
    describe(draft);
    return 'Confirmação enviada pelo WhatsApp.';
  }));
  return block;
}

// Quantos horários (procedimentos) ativos tem o atendimento deste horário.
function groupSize(item, model) {
  const key = item.group_id ?? item.id;
  return model.appointments.filter((other) => (other.group_id ?? other.id) === key
    && !['cancelled', 'no_show'].includes(other.status)).length;
}

function entryCard(item, model, view, save) {
  const names = {pro: byId(model.professionals), room: byId(model.rooms), equipment: byId(model.equipment)};
  const status = statusMessage();
  const actions = element('div', {class: 'form-actions'});
  const more = element('div', {class: 'form-actions'});
  const isBlock = item.kind === 'block';
  const where = [names.room.get(item.room_id)?.name, names.equipment.get(item.equipment_id)?.name].filter(Boolean).join(' · ');
  if (isBlock && item.status === 'blocked') {
    const cancel = button('Liberar bloqueio', true);
    cancel.addEventListener('click', runAction(cancel, status, () => save(`/blocks/${resource(item.id)}/cancel`, {method: 'POST'}, 'Bloqueio liberado.')));
    actions.append(cancel);
  }
  if (!isBlock && item.client_id && view.openClient) {
    const profile = button('Ficha do cliente', true);
    profile.addEventListener('click', () => view.openClient(item.client_id));
    actions.append(profile);
  }
  if (!isBlock) {
    for (const [next, label] of nextActions[item.status] ?? []) {
      const control = button(label, next !== 'confirmed' && next !== 'completed');
      control.addEventListener('click', runAction(control, status, () => save(`/appointments/${resource(item.id)}`,
        {method: 'PATCH', body: {status: next}}, `${statusLabel[next]}.`)));
      actions.append(control);
    }
    // A comanda abre em qualquer atendimento ativo, sem caixa a abrir; ao fechá-la o atendimento é concluído.
    if (['scheduled', 'confirmed', 'checked_in', 'completed'].includes(item.status) && view.openSale) {
      const sale = button(item.status === 'completed' ? 'Comanda' : 'Abrir comanda', item.status === 'completed');
      sale.addEventListener('click', () => view.openSale(item.id));
      actions.append(sale);
    }
    if (['scheduled', 'confirmed', 'checked_in'].includes(item.status)) {
      const reason = element('input', {type: 'text', maxlength: 300, placeholder: 'Motivo do cancelamento', 'aria-label': 'Motivo do cancelamento'});
      const cancel = button('Cancelar', true);
      cancel.addEventListener('click', runAction(cancel, status, () => {
        if (!window.confirm('Cancelar este atendimento?')) return null;
        return save(`/appointments/${resource(item.id)}`, {method: 'PATCH', body: {status: 'cancelled', cancel_reason: reason.value.trim()}}, 'Atendimento cancelado.');
      }));
      more.append(reason, cancel);
    }
    if (['scheduled', 'confirmed'].includes(item.status)) {
      const when = element('input', {type: 'datetime-local', value: local(item.starts_at), 'aria-label': 'Novo horário'});
      const fit = element('input', {type: 'checkbox', 'aria-label': 'Encaixe'});
      const move = button('Remarcar', true);
      move.addEventListener('click', runAction(move, status, () => save(`/appointments/${resource(item.id)}`,
        {method: 'PATCH', body: {starts_at: when.value, fit_in: fit.checked}}, 'Atendimento remarcado.', {409: 'Horário ocupado ou fora do expediente. Marque "encaixe" para agendar mesmo assim (inclusive no mesmo horário de outro atendimento).'})));
      more.append(element('span', {class: 'clinic-inline'}, when, element('label', {class: 'check'}, fit, 'encaixe'), move));
    }
  }
  return element('article', {class: `clinic-entry ${item.status}`},
    element('header', {},
      element('strong', {}, `${hour(item.starts_at)}–${hour(item.ends_at)}`),
      badge(statusLabel[item.status] ?? item.status, tone[item.status]),
      item.fit_in ? badge('Encaixe', 'info') : null,
      item.package_id ? badge('Pacote', 'info') : null,
      groupSize(item, model) > 1 ? badge(`${groupSize(item, model)} procedimentos`, 'info') : null,
      item.anamnesis_pending ? badge('Anamnese pendente', 'warn') : null,
    ),
    element('p', {}, isBlock ? item.label : element('span', {}, element('strong', {}, item.client_name ?? 'Cliente'),
      ` · ${item.label} · ${money(item.price_cents)}`)),
    element('p', {class: 'muted'}, [view.professional ? '' : names.pro.get(item.professional_id)?.name, where,
      !isBlock && item.client_phone ? formatPhone(item.client_phone) : '', item.cancel_reason ? `Motivo: ${item.cancel_reason}` : '']
      .filter(Boolean).join(' · ')),
    item.notes ? element('p', {class: 'muted'}, item.notes) : null,
    actions,
    !isBlock && item.status === 'scheduled' && item.client_id && view.confirmation
      && new Date(item.starts_at) > new Date() ? confirmationBlock(item, view) : null,
    more.childElementCount ? element('details', {class: 'clinic-more'}, element('summary', {}, 'Cancelar ou remarcar'), more) : null,
    status);
}

const shortDay = new Intl.DateTimeFormat('pt-BR', {timeZone: 'UTC', weekday: 'short', day: '2-digit', month: '2-digit'});
const monthName = new Intl.DateTimeFormat('pt-BR', {timeZone: 'UTC', month: 'long', year: 'numeric'});
const minutes = (text) => Number(text.slice(0, 2)) * 60 + Number(text.slice(3, 5));
// Pixels por minuto na grade do dia: o atendimento mais curto do dia ganha altura para mostrar horário e cliente.
const MIN_CHIP = 48;
const scaleFor = (durations) => Math.min(2.4, Math.max(1.6, MIN_CHIP / Math.max(10, Math.min(60, ...durations))));
// A política de segurança do site bloqueia o atributo style; medidas vão pelo CSSOM (node.style).
function styled(node, css) {
  for (const rule of css.split(';')) {
    const at = rule.indexOf(':');
    if (at > 0) node.style.setProperty(rule.slice(0, at).trim(), rule.slice(at + 1).trim());
  }
  return node;
}

// Painel lateral com os detalhes e as ações do atendimento.
function openDrawer(item, model, view, save) {
  document.querySelector('.clinic-drawer')?.remove();
  const close = element('button', {type: 'button', class: 'button secondary clinic-drawer-close', 'aria-label': 'Fechar detalhes'}, 'Fechar');
  const drawer = element('aside', {class: 'clinic-drawer', role: 'dialog', 'aria-label': 'Detalhes do atendimento'},
    element('div', {class: 'clinic-drawer-top'}, element('h3', {}, item.kind === 'block' ? 'Bloqueio' : (item.client_name ?? 'Atendimento')), close),
    entryCard(item, model, view, save));
  const dismiss = () => { drawer.remove(); document.removeEventListener('keydown', onKey); };
  const onKey = (event) => { if (event.key === 'Escape') dismiss(); };
  close.addEventListener('click', dismiss);
  document.addEventListener('keydown', onKey);
  document.querySelector('.clinic-manager')?.append(drawer);
  close.focus();
}

function chip(item, model, view, save, extra = {}) {
  const size = item.kind === 'block' ? 1 : groupSize(item, model);
  const label = item.kind === 'block' ? item.label
    : `${item.client_name ?? 'Cliente'} · ${item.label}${size > 1 ? ` · ${size} proced.` : ''}`;
  const control = element('button', {type: 'button', class: `clinic-chip ${item.status}${item.fit_in ? ' fit' : ''}`,
    title: `${hour(item.starts_at)}–${hour(item.ends_at)} · ${label} · ${statusLabel[item.status] ?? ''}`, ...extra},
  element('strong', {}, `${hour(item.starts_at)}–${hour(item.ends_at)}`), element('span', {}, label));
  control.addEventListener('click', () => openDrawer(item, model, view, save));
  return control;
}

// Distribui atendimentos que se sobrepõem lado a lado (encaixes simultâneos).
function lanes(items) {
  const sorted = [...items].sort((a, b) => a.starts_at.localeCompare(b.starts_at));
  const placed = [];
  let cluster = [];
  let clusterEnd = '';
  const flush = () => {
    const ends = [];
    for (const item of cluster) {
      let lane = ends.findIndex((end) => end <= item.starts_at);
      if (lane < 0) { lane = ends.length; ends.push(''); }
      ends[lane] = item.ends_at;
      placed.push({item, lane});
    }
    for (const entry of placed.slice(placed.length - cluster.length)) entry.of = ends.length;
    cluster = [];
  };
  for (const item of sorted) {
    if (cluster.length && item.starts_at >= clusterEnd) { flush(); clusterEnd = ''; }
    cluster.push(item);
    if (item.ends_at > clusterEnd) clusterEnd = item.ends_at;
  }
  if (cluster.length) flush();
  return placed;
}

function dayGrid(model, view, save, entries) {
  const weekday = weekdayOf(view.day);
  const people = view.professional ? model.professionals.filter((item) => item.id === view.professional) : activeOnly(model.professionals);
  const hours = model.hours.filter((row) => row.active && row.weekday === weekday && people.some((person) => person.id === row.professional_id));
  const times = [...hours.flatMap((row) => [minutes(row.opens_at), minutes(row.closes_at)]),
    ...entries.flatMap((item) => [minutes(hour(item.starts_at)), minutes(hour(item.ends_at)) || 24 * 60])];
  const first = Math.max(0, Math.floor(Math.min(8 * 60, ...times) / 60) * 60);
  const last = Math.min(24 * 60, Math.ceil(Math.max(19 * 60, ...times) / 60) * 60);
  const PX = scaleFor(entries.filter((item) => item.kind === 'appointment')
    .map((item) => (new Date(item.ends_at) - new Date(item.starts_at)) / 60000));
  const height = (last - first) * PX;
  const top = (text) => (minutes(text) - first) * PX;

  const ruler = styled(element('div', {class: 'clinic-ruler', 'aria-hidden': 'true'}), `height:${height}px`);
  for (let at = first; at < last; at += 60) {
    ruler.append(styled(element('span', {}, `${String(at / 60).padStart(2, '0')}:00`), `top:${(at - first) * PX}px`));
  }
  const column = (title, mine, open) => {
    const body = styled(element('div', {class: 'clinic-track'}), `height:${height}px`);
    for (const row of open) {
      body.append(styled(element('i', {class: 'clinic-open'}), `top:${top(row.opens_at)}px;height:${(minutes(row.closes_at) - minutes(row.opens_at)) * PX}px`));
    }
    for (let at = first; at < last; at += 60) body.append(styled(element('i', {class: 'clinic-hourline'}), `top:${(at - first) * PX}px`));
    if (view.day === today()) {
      const now = local(new Date()).slice(11);
      if (minutes(now) >= first && minutes(now) <= last) body.append(styled(element('i', {class: 'clinic-now'}), `top:${top(now)}px`));
    }
    for (const {item, lane, of} of lanes(mine)) {
      const start = hour(item.starts_at);
      const end = local(item.ends_at).slice(0, 10) > view.day ? '24:00' : hour(item.ends_at);
      const size = Math.max((minutes(end) - minutes(start)) * PX, MIN_CHIP - 4);
      body.append(styled(chip(item, model, view, save), `top:${top(start)}px;height:${size}px;left:calc(${(lane / of) * 100}% + 2px);width:calc(${100 / of}% - 4px)`));
    }
    return element('section', {class: 'clinic-daycol'}, element('h3', {}, title), body);
  };
  const columns = people.map((person) => column(person.name, entries.filter((item) => item.professional_id === person.id),
    hours.filter((row) => row.professional_id === person.id)));
  const others = entries.filter((item) => !item.professional_id);
  if (others.length) columns.push(column('Salas e equipamentos', others, []));
  return element('div', {class: 'clinic-daygrid'}, element('div', {class: 'clinic-daycol clinic-rulercol'}, element('h3', {}, ''), ruler), ...columns);
}

function weekGrid(model, view, save, visible, go) {
  const monday = mondayOf(view.day);
  return element('div', {class: 'clinic-week'}, Array.from({length: 7}, (_, index) => {
    const day = shiftDate(monday, index);
    const mine = visible(day).sort((a, b) => a.starts_at.localeCompare(b.starts_at));
    const open = element('button', {type: 'button', class: 'clinic-week-day'}, shortDay.format(new Date(`${day}T00:00:00Z`)));
    open.addEventListener('click', () => { view.mode = 'day'; void go(day); });
    return element('section', {class: `clinic-week-col${day === today() ? ' today' : ''}`}, open,
      element('span', {class: 'muted'}, `${mine.filter((item) => item.kind === 'appointment').length} atend.`),
      mine.length ? mine.map((item) => chip(item, model, view, save)) : element('p', {class: 'muted'}, 'Livre'));
  }));
}

function monthGrid(view, visible, go) {
  const first = monthStart(view.day);
  const start = mondayOf(first);
  const month = first.slice(0, 7);
  const head = ['Seg', 'Ter', 'Qua', 'Qui', 'Sex', 'Sáb', 'Dom'].map((name) => element('span', {class: 'clinic-month-head'}, name));
  const cells = [];
  const stop = shiftDate(mondayOf(shiftDate(shiftMonth(first, 1), -1)), 7);
  for (let day = start; day < stop; day = shiftDate(day, 1)) {
    const inside = day.slice(0, 7) === month;
    const mine = inside ? visible(day).filter((item) => item.kind === 'appointment') : [];
    const cell = element('button', {type: 'button', class: `clinic-month-cell${inside ? '' : ' out'}${day === today() ? ' today' : ''}`,
      'aria-label': `${day.slice(8)}: ${mine.length} atendimento(s)`, disabled: !inside},
    element('strong', {}, String(Number(day.slice(8)))),
    mine.length ? element('span', {class: 'clinic-month-count'}, `${mine.length} atend.`) : null,
    mine.length ? element('small', {class: 'muted'}, money(mine.reduce((sum, item) => sum + (item.price_cents ?? 0), 0))) : null);
    if (inside) cell.addEventListener('click', () => { view.mode = 'day'; void go(day); });
    cells.push(cell);
  }
  return element('div', {class: 'clinic-month'}, ...head, ...cells);
}

function dayBoard(model, view, save, redraw, load) {
  const mode = view.mode ?? 'day';
  const step = (direction) => (mode === 'month' ? shiftMonth(view.day, direction) : shiftDate(view.day, direction * (mode === 'week' ? 7 : 1)));
  const go = async (day) => {
    view.day = day;
    const need = agendaRange(day, view.mode);
    if (need.from < model.range_start || need.to > model.range_end) await load(day);
    else redraw();
  };
  const modes = element('div', {class: 'clinic-segmented', role: 'group', 'aria-label': 'Visão da agenda'},
    ...[['day', 'Dia'], ['week', 'Semana'], ['month', 'Mês']].map(([key, label]) => {
      const control = element('button', {type: 'button', 'aria-pressed': String(mode === key)}, label);
      control.addEventListener('click', () => { view.mode = key; void go(view.day); });
      return control;
    }));
  const previous = button('‹', true);
  previous.setAttribute('aria-label', 'Anterior');
  const next = button('›', true);
  next.setAttribute('aria-label', 'Próximo');
  const todayButton = button('Hoje', true);
  const refresh = button('Atualizar', true);
  previous.addEventListener('click', () => void go(step(-1)));
  next.addEventListener('click', () => void go(step(1)));
  todayButton.addEventListener('click', () => void go(today()));
  refresh.addEventListener('click', () => void load(view.day));
  const filter = select([['', 'Todos os profissionais'], ...options(activeOnly(model.professionals))], {'aria-label': 'Profissional'}, view.professional);
  filter.addEventListener('change', () => { view.professional = filter.value; redraw(); });
  const hideCancelled = element('input', {type: 'checkbox', checked: view.hideCancelled});
  hideCancelled.addEventListener('change', () => { view.hideCancelled = hideCancelled.checked; redraw(); });

  const visible = (day) => entriesOf(model, day, view.professional).filter((item) => !(view.hideCancelled && item.status === 'cancelled'));
  let title;
  let body;
  let scope;
  if (mode === 'month') {
    title = monthName.format(new Date(`${monthStart(view.day)}T00:00:00Z`));
    body = monthGrid(view, visible, go);
    scope = Array.from({length: 31}, (_, index) => shiftDate(monthStart(view.day), index)).filter((day) => day.startsWith(view.day.slice(0, 7)));
  } else if (mode === 'week') {
    const monday = mondayOf(view.day);
    title = `Semana de ${shortDay.format(new Date(`${monday}T00:00:00Z`))} a ${shortDay.format(new Date(`${shiftDate(monday, 6)}T00:00:00Z`))}`;
    body = weekGrid(model, view, save, visible, go);
    scope = Array.from({length: 7}, (_, index) => shiftDate(monday, index));
  } else {
    title = longDay.format(new Date(`${view.day}T00:00:00Z`));
    body = dayGrid(model, view, save, visible(view.day));
    scope = [view.day];
  }
  const totals = scope.flatMap(visible).filter((item) => item.kind === 'appointment' && item.status !== 'cancelled');
  return panel(title,
    element('div', {class: 'clinic-toolbar'}, modes, element('span', {class: 'clinic-inline'}, previous, todayButton, next), refresh, filter,
      element('label', {class: 'check'}, hideCancelled, 'Ocultar cancelados')),
    element('p', {class: 'muted'}, `${totals.length} atendimento(s) · ${money(totals.reduce((sum, item) => sum + item.price_cents, 0))} previstos`
      + (mode === 'day' ? ' · clique num atendimento para ver detalhes e ações' : ' · clique no dia para abrir')),
    model.professionals.length ? body
      : element('p', {class: 'muted'}, 'Cadastre profissionais, procedimentos e expediente na aba Equipe para começar.'));
}

// Vários procedimentos no mesmo atendimento: depois de agendar, "+ Adicionar outro procedimento" mantém o
// cliente e liga o novo horário ao primeiro (group_id). Cada procedimento fica na agenda da sua profissional;
// a comanda é uma só para o atendimento.
function bookingPanel(base, model, view, signal, save, load) {
  const procedures = activeOnly(model.procedures);
  const status = statusMessage();
  const clientSelect = element('select', {name: 'client_id', required: true}, element('option', {value: ''}, 'Selecione'));
  const clientBox = combobox(clientSelect, {
    placeholder: 'Digite o nome, celular ou CPF',
    source: async (term) => (await api(`${base}/clients?${new URLSearchParams({search: term})}`, {signal}))
      .filter((item) => item.active).map((item) => [item.id, `${item.full_name}${item.phone ? ` · ${formatPhone(item.phone)}` : ''}`]),
  });
  const procedure = select([['', 'Selecione'], ...options(procedures, (item) => `${item.name} · ${item.duration_minutes} min · ${money(item.price_cents)}`)], {name: 'procedure_id', required: true});
  const procedureChoices = options(procedures, (item) => `${item.name} · ${item.duration_minutes} min · ${money(item.price_cents)}`);
  const procedureBox = combobox(procedure, {placeholder: 'Digite o nome do procedimento', minLength: 1, source: localSearch(() => procedureChoices)});
  const professional = select([['', 'Qualquer profissional']], {name: 'professional_id'});
  const day = element('input', {type: 'date', name: 'day', value: view.day, required: true});
  const slots = element('div', {class: 'clinic-slots', role: 'group', 'aria-label': 'Horários livres'});
  const notes = element('input', {type: 'text', maxlength: 1000, placeholder: 'Observação para a equipe (opcional)', 'aria-label': 'Observação'});
  const packageChoice = select([['', 'Sem pacote (valor do procedimento)']], {'aria-label': 'Pacote'});
  const packageField = field('Usar sessão já paga (pacote ou pré-venda)', packageChoice);
  packageField.hidden = true;
  let clientPackages = [];
  function packageOptions() {
    const usable = clientPackages.filter((item) => item.status === 'active' && item.sessions_left > 0 && item.procedure_id === procedure.value);
    packageChoice.replaceChildren(...[['', 'Sem pacote (valor do procedimento)'],
      ...usable.map((item) => [item.id, `${item.sale_id ? 'Pré-venda' : 'Pacote'} · ${item.procedure} · ${item.sessions_left} sessão(ões) livre(s)`])].map(([value, name]) => element('option', {value}, name)));
    packageField.hidden = !usable.length;
    // Sessão já paga (pacote ou pré-venda): já vem escolhida a que vence primeiro.
    if (usable.length) packageChoice.value = [...usable].sort((a, b) => (a.expires_on ?? '9999').localeCompare(b.expires_on ?? '9999'))[0].id;
  }
  clientSelect.addEventListener('change', async () => {
    clientPackages = clientSelect.value ? await api(`${base}/clients/${resource(clientSelect.value)}/packages`, {signal}).catch(() => []) : [];
    packageOptions();
  });
  const group = view.bookingGroup;
  if (group) {
    clientSelect.append(element('option', {value: group.client_id}, group.client_label));
    clientSelect.value = group.client_id;
    clientSelect.dispatchEvent(new Event('change'));
    day.value = group.day;
  }

  function performers() {
    const able = new Set(model.links.filter((link) => link.procedure_id === procedure.value).map((link) => link.professional_id));
    professional.replaceChildren(...[['', 'Qualquer profissional'], ...options(activeOnly(model.professionals).filter((item) => able.has(item.id)))]
      .map(([value, name]) => element('option', {value}, name)));
  }
  procedure.addEventListener('change', () => { performers(); packageOptions(); slots.replaceChildren(); });

  async function book(body, message) {
    if (!clientSelect.value) throw new UserMessage('Escolha o cliente.');
    const created = await save('/appointments', {method: 'POST', body: {request_id: requestId(), client_id: clientSelect.value,
      procedure_id: procedure.value, notes: notes.value.trim(), package_id: packageChoice.value || null,
      group_id: group?.id ?? null, ...body}}, message, {409: 'Esse horário acabou de ser ocupado ou está fora do expediente. Busque os horários de novo.'},
    {stay: true});
    const label = clientSelect.selectedOptions[0]?.textContent ?? 'Cliente';
    const ends = group && new Date(group.ends_at) > new Date(created.ends_at) ? group.ends_at : created.ends_at;
    view.bookingOpen = true;
    view.bookingLast = {id: group?.id ?? created.id, client_id: created.client_id, client_label: label,
      day: local(created.starts_at).slice(0, 10), ends_at: ends, count: (group?.count ?? 0) + 1};
    view.bookingGroup = null;
    await load(view.day);
    return message;
  }

  const search = button('Ver horários livres');
  search.addEventListener('click', runAction(search, status, async () => {
    if (!procedure.value) throw new UserMessage('Escolha o procedimento.');
    const query = new URLSearchParams({procedure_id: procedure.value, day: day.value});
    if (professional.value) query.set('professional_id', professional.value);
    const all = await api(`${base}/availability?${query}`, {signal});
    // No procedimento extra, os horários começam no fim do anterior (salvo "mostrar o dia todo").
    const found = group && !wholeDay.checked ? all.filter((item) => new Date(item.starts_at) >= new Date(group.ends_at)) : all;
    slots.replaceChildren(...(found.length ? found.map((item) => {
      const choice = button(`${hour(item.starts_at)} · ${item.professional}`, true);
      choice.addEventListener('click', runAction(choice, status, () => book({professional_id: item.professional_id,
        starts_at: local(item.starts_at), room_id: item.room_id}, `Agendado para ${hour(item.starts_at)} com ${item.professional}.`)));
      return choice;
    }) : [element('p', {class: 'muted'}, 'Nenhum horário livre neste dia. Tente outro dia ou use o encaixe.')]));
    return null;
  }));

  const wholeDay = element('input', {type: 'checkbox'});
  const fitWhen = element('input', {type: 'datetime-local', 'aria-label': 'Horário do encaixe'});
  if (group) fitWhen.value = local(group.ends_at);
  const fitButton = button('Agendar encaixe', true);
  fitButton.addEventListener('click', runAction(fitButton, status, () => {
    if (!professional.value) throw new UserMessage('Para o encaixe, escolha o profissional.');
    if (!fitWhen.value) throw new UserMessage('Informe o horário do encaixe.');
    return book({professional_id: professional.value, starts_at: fitWhen.value, fit_in: true}, 'Encaixe agendado.');
  }));
  const fitHint = element('p', {class: 'muted'}, 'Encaixe: pode ficar fora do expediente ou no mesmo horário de outro atendimento. Só a equipe faz encaixes; o atendente do WhatsApp agenda apenas em horários livres.');

  const quick = element('details', {class: 'clinic-disclosure'}, element('summary', {}, 'Cliente novo? Cadastre aqui'),
    actionForm(clientFields(null, {compact: true}), 'Cadastrar e selecionar', async (data, form) => {
      const created = await save('/clients', {method: 'POST', body: clientBody(data)}, 'Cliente cadastrado.', 'Já existe um cliente com este CPF.', {stay: true});
      if (created) {
        clientSelect.append(element('option', {value: created.id}, created.full_name));
        clientSelect.value = created.id;
        clientSelect.dispatchEvent(new Event('change'));
        form.reset();
        quick.open = false;
      }
    }));

  const last = view.bookingLast;
  let banner = null;
  if (group) {
    const finish = button('Concluir atendimento', true);
    finish.addEventListener('click', () => { view.bookingGroup = null; view.bookingLast = null; void load(view.day); });
    banner = element('div', {class: 'clinic-group-banner'},
      element('p', {}, element('strong', {}, `Outro procedimento para ${group.client_label}`),
        ` · ${group.count} procedimento(s) até ${hour(group.ends_at)}. Escolha o procedimento e a profissional; a comanda será uma só.`),
      element('div', {class: 'form-actions'}, finish));
  } else if (last) {
    const more = button('+ Adicionar outro procedimento a este atendimento');
    more.addEventListener('click', () => { view.bookingGroup = last; view.bookingLast = null; void load(view.day); });
    const done = button('Fechar', true);
    done.addEventListener('click', () => { view.bookingLast = null; void load(view.day); });
    banner = element('div', {class: 'clinic-group-banner'},
      element('p', {}, element('strong', {}, `Agendado para ${last.client_label}`),
        last.count > 1 ? ` · ${last.count} procedimentos no mesmo atendimento.` : '. O cliente vai fazer mais de um procedimento?'),
      element('div', {class: 'form-actions'}, more, done));
  }
  return element('details', {class: 'clinic-disclosure clinic-booking', open: view.bookingOpen},
    element('summary', {}, 'Novo agendamento'),
    procedures.length ? element('div', {class: 'stack compact'}, banner,
      group ? field('Cliente', element('p', {}, group.client_label)) : field('Cliente', clientBox), group ? null : quick,
      field('Procedimento', procedureBox), packageField, field('Profissional', professional), field('Dia', day), notes,
      group ? element('label', {class: 'check'}, wholeDay, 'Mostrar o dia todo (mesmo horário com outra profissional)') : null,
      element('div', {class: 'form-actions'}, search), slots,
      element('details', {class: 'clinic-disclosure'}, element('summary', {}, 'Encaixe (fora do expediente ou no mesmo horário)'),
        element('div', {class: 'form-actions'}, fitWhen, fitButton), fitHint),
      status) : element('p', {class: 'muted'}, 'Cadastre ao menos um procedimento com profissional e expediente.'));
}

function blockPanel(model, view, save) {
  const targets = [
    ...activeOnly(model.professionals).map((item) => [`professional_id:${item.id}`, `Profissional: ${item.name}`]),
    ...activeOnly(model.rooms).map((item) => [`room_id:${item.id}`, `Sala: ${item.name}`]),
    ...activeOnly(model.equipment).map((item) => [`equipment_id:${item.id}`, `Equipamento: ${item.name}`]),
  ];
  if (!targets.length) return null;
  return element('details', {class: 'clinic-disclosure'}, element('summary', {}, 'Bloquear horário (folga, reunião, manutenção)'),
    actionForm([
      field('O que bloquear', select([['', 'Selecione'], ...targets], {name: 'target', required: true})),
      inputField('Motivo', 'label', {required: true, maxlength: 120, placeholder: 'Folga, curso, manutenção…'}),
      inputField('Início', 'starts_at', {type: 'datetime-local', required: true, value: `${view.day}T12:00`}),
      inputField('Fim', 'ends_at', {type: 'datetime-local', required: true, value: `${view.day}T13:00`}),
    ], 'Bloquear', (data) => {
      const [key, id] = String(data.get('target')).split(':');
      return save('/blocks', {method: 'POST', body: {request_id: requestId(), label: String(data.get('label')).trim(),
        starts_at: data.get('starts_at'), ends_at: data.get('ends_at'), [key]: id}}, 'Horário bloqueado.',
      'Já existe atendimento ou bloqueio neste período.');
    }));
}

export function agendaView(base, model, view, signal, save, redraw, load) {
  document.querySelector('.clinic-drawer')?.remove();
  return element('div', {class: 'stack'},
    bookingPanel(base, model, view, signal, save, load),
    dayBoard(model, view, save, redraw, load),
    blockPanel(model, view, save));
}

