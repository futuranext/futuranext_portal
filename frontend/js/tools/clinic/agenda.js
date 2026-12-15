// Agenda do Clinic Manager: dia por profissional, novo agendamento por horários livres, encaixe,
// situação do atendimento, remarcação e bloqueios de profissional, sala ou equipamento.
import {api, resource} from '../../client.js';
import {
  actionForm, button, combobox, element, field, inputField, panel, runAction, select, statusMessage,
  UserMessage,
} from '../../ui.js';
import {clientBody, clientFields} from './clients.js';
import {
  activeOnly, badge, byId, formatPhone, hour, local, longDay, money, nextActions, options, requestId, shiftDate,
  statusLabel, today,
} from './common.js';

const tone = {scheduled: '', confirmed: 'ok', checked_in: 'info', completed: 'ok', cancelled: 'off', no_show: 'warn', blocked: 'off'};

function entriesOf(model, day, professional) {
  return model.appointments.filter((item) => local(item.starts_at).slice(0, 10) === day
    && (!professional || item.professional_id === professional));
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
  if (!isBlock) {
    for (const [next, label] of nextActions[item.status] ?? []) {
      const control = button(label, next !== 'confirmed' && next !== 'completed');
      control.addEventListener('click', runAction(control, status, () => save(`/appointments/${resource(item.id)}`,
        {method: 'PATCH', body: {status: next}}, `${statusLabel[next]}.`)));
      actions.append(control);
    }
    if (['checked_in', 'completed'].includes(item.status) && view.openSale) {
      const sale = button('Comanda', item.status === 'checked_in');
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
      item.anamnesis_pending ? badge('Anamnese pendente', 'warn') : null,
    ),
    element('p', {}, isBlock ? item.label : element('span', {}, element('strong', {}, item.client_name ?? 'Cliente'),
      ` · ${item.label} · ${money(item.price_cents)}`)),
    element('p', {class: 'muted'}, [view.professional ? '' : names.pro.get(item.professional_id)?.name, where,
      !isBlock && item.client_phone ? formatPhone(item.client_phone) : '', item.cancel_reason ? `Motivo: ${item.cancel_reason}` : '']
      .filter(Boolean).join(' · ')),
    item.notes ? element('p', {class: 'muted'}, item.notes) : null,
    actions,
    more.childElementCount ? element('details', {class: 'clinic-more'}, element('summary', {}, 'Cancelar ou remarcar'), more) : null,
    status);
}

function dayBoard(model, view, save, redraw, load) {
  const previous = button('Dia anterior', true);
  const next = button('Próximo dia', true);
  const todayButton = button('Hoje', true);
  const refresh = button('Atualizar', true);
  const go = async (day) => {
    view.day = day;
    if (day < model.range_start || day >= model.range_end) await load(day);
    else redraw();
  };
  previous.addEventListener('click', () => void go(shiftDate(view.day, -1)));
  next.addEventListener('click', () => void go(shiftDate(view.day, 1)));
  todayButton.addEventListener('click', () => void go(today()));
  refresh.addEventListener('click', () => void load(view.day));
  const filter = select([['', 'Todos os profissionais'], ...options(activeOnly(model.professionals))], {'aria-label': 'Profissional'}, view.professional);
  filter.addEventListener('change', () => { view.professional = filter.value; redraw(); });
  const hideCancelled = element('input', {type: 'checkbox', checked: view.hideCancelled});
  hideCancelled.addEventListener('change', () => { view.hideCancelled = hideCancelled.checked; redraw(); });

  const entries = entriesOf(model, view.day, view.professional)
    .filter((item) => !(view.hideCancelled && item.status === 'cancelled'));
  const columns = (view.professional ? model.professionals.filter((item) => item.id === view.professional) : activeOnly(model.professionals))
    .map((person) => {
      const mine = entries.filter((item) => item.professional_id === person.id);
      return element('section', {class: 'clinic-column'}, element('h3', {}, person.name),
        mine.length ? mine.map((item) => entryCard(item, model, view, save)) : element('p', {class: 'muted'}, 'Livre.'));
    });
  const others = entries.filter((item) => !item.professional_id);
  if (others.length) {
    columns.push(element('section', {class: 'clinic-column'}, element('h3', {}, 'Salas e equipamentos'),
      others.map((item) => entryCard(item, model, view, save))));
  }
  const totals = entries.filter((item) => item.kind === 'appointment' && item.status !== 'cancelled');
  return panel(longDay.format(new Date(`${view.day}T00:00:00Z`)),
    element('div', {class: 'form-actions'}, previous, todayButton, next, refresh, filter,
      element('label', {class: 'check'}, hideCancelled, 'Ocultar cancelados')),
    element('p', {class: 'muted'}, `${totals.length} atendimento(s) · ${money(totals.reduce((sum, item) => sum + item.price_cents, 0))} previstos`),
    model.professionals.length ? element('div', {class: 'clinic-board'}, columns)
      : element('p', {class: 'muted'}, 'Cadastre profissionais, procedimentos e expediente na aba Equipe para começar.'));
}

function bookingPanel(base, model, view, signal, save) {
  const procedures = activeOnly(model.procedures);
  const status = statusMessage();
  const clientSelect = element('select', {name: 'client_id', required: true}, element('option', {value: ''}, 'Selecione'));
  const clientBox = combobox(clientSelect, {
    placeholder: 'Digite o nome, celular ou CPF',
    source: async (term) => (await api(`${base}/clients?${new URLSearchParams({search: term})}`, {signal}))
      .filter((item) => item.active).map((item) => [item.id, `${item.full_name}${item.phone ? ` · ${formatPhone(item.phone)}` : ''}`]),
  });
  const procedure = select([['', 'Selecione'], ...options(procedures, (item) => `${item.name} · ${item.duration_minutes} min · ${money(item.price_cents)}`)], {name: 'procedure_id', required: true});
  const professional = select([['', 'Qualquer profissional']], {name: 'professional_id'});
  const day = element('input', {type: 'date', name: 'day', value: view.day, required: true});
  const slots = element('div', {class: 'clinic-slots', role: 'group', 'aria-label': 'Horários livres'});
  const notes = element('input', {type: 'text', maxlength: 1000, placeholder: 'Observação para a equipe (opcional)', 'aria-label': 'Observação'});
  const packageChoice = select([['', 'Sem pacote (valor do procedimento)']], {'aria-label': 'Pacote'});
  const packageField = field('Usar sessão de pacote', packageChoice);
  packageField.hidden = true;
  let clientPackages = [];
  function packageOptions() {
    const usable = clientPackages.filter((item) => item.status === 'active' && item.sessions_left > 0 && item.procedure_id === procedure.value);
    packageChoice.replaceChildren(...[['', 'Sem pacote (valor do procedimento)'],
      ...usable.map((item) => [item.id, `${item.procedure} · ${item.sessions_left} sessão(ões) livre(s)`])].map(([value, name]) => element('option', {value}, name)));
    packageField.hidden = !usable.length;
    if (usable.length === 1) packageChoice.value = usable[0].id;
  }
  clientSelect.addEventListener('change', async () => {
    clientPackages = clientSelect.value ? await api(`${base}/clients/${resource(clientSelect.value)}/packages`, {signal}).catch(() => []) : [];
    packageOptions();
  });

  function performers() {
    const able = new Set(model.links.filter((link) => link.procedure_id === procedure.value).map((link) => link.professional_id));
    professional.replaceChildren(...[['', 'Qualquer profissional'], ...options(activeOnly(model.professionals).filter((item) => able.has(item.id)))]
      .map(([value, name]) => element('option', {value}, name)));
  }
  procedure.addEventListener('change', () => { performers(); packageOptions(); slots.replaceChildren(); });

  async function book(body, message) {
    if (!clientSelect.value) throw new UserMessage('Escolha o cliente.');
    await save('/appointments', {method: 'POST', body: {request_id: requestId(), client_id: clientSelect.value,
      procedure_id: procedure.value, notes: notes.value.trim(), package_id: packageChoice.value || null, ...body}}, message,
    {409: 'Esse horário acabou de ser ocupado ou está fora do expediente. Busque os horários de novo.'});
  }

  const search = button('Ver horários livres');
  search.addEventListener('click', runAction(search, status, async () => {
    if (!procedure.value) throw new UserMessage('Escolha o procedimento.');
    const query = new URLSearchParams({procedure_id: procedure.value, day: day.value});
    if (professional.value) query.set('professional_id', professional.value);
    const found = await api(`${base}/availability?${query}`, {signal});
    slots.replaceChildren(...(found.length ? found.map((item) => {
      const choice = button(`${hour(item.starts_at)} · ${item.professional}`, true);
      choice.addEventListener('click', runAction(choice, status, () => book({professional_id: item.professional_id,
        starts_at: local(item.starts_at), room_id: item.room_id}, `Agendado para ${hour(item.starts_at)} com ${item.professional}.`)));
      return choice;
    }) : [element('p', {class: 'muted'}, 'Nenhum horário livre neste dia. Tente outro dia ou use o encaixe.')]));
    return null;
  }));

  const fitWhen = element('input', {type: 'datetime-local', 'aria-label': 'Horário do encaixe'});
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

  return element('details', {class: 'clinic-disclosure clinic-booking', open: view.bookingOpen},
    element('summary', {}, 'Novo agendamento'),
    procedures.length ? element('div', {class: 'stack compact'},
      field('Cliente', clientBox), quick,
      field('Procedimento', procedure), packageField, field('Profissional', professional), field('Dia', day), notes,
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
  return element('div', {class: 'stack'},
    bookingPanel(base, model, view, signal, save),
    dayBoard(model, view, save, redraw, load),
    blockPanel(model, view, save));
}

