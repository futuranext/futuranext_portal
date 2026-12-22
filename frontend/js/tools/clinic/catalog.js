// Cadastros do Clinic Manager: procedimentos, equipe e expediente, estrutura e configurações.
import {actionForm, checkField, element, field, inputField, panel, select, UserMessage} from '../../ui.js';
import {
  activeOnly, badge, byId, centsInput, dateLabel, disclosure, editorSlot, formatPhone, matches, money, options, PAGE_SIZES, paginate, percent,
  table, toCents, weekdays,
} from './common.js';

const flag = (data, name) => data.get(name) === 'on';
const text = (data, name) => String(data.get(name) ?? '').trim();
const optional = (data, name) => text(data, name) || null;
const state = (item) => (item.active ? badge('Ativo', 'ok') : badge('Inativo', 'off'));

function multiSelect(name, items, chosen) {
  const control = element('select', {name, multiple: true, size: Math.min(6, Math.max(3, items.length))},
    items.map((item) => element('option', {value: item.id, selected: chosen.has(item.id)}, item.name)));
  return control;
}

const picked = (form, name) => [...form.querySelector(`select[name="${name}"]`)?.selectedOptions ?? []].map(({value}) => value);

// --- Procedimentos ----------------------------------------------------------------------------

function procedureForm(model, item, save) {
  const performers = new Set(model.links.filter((link) => link.procedure_id === item?.id).map((link) => link.professional_id));
  return actionForm([
    inputField('Nome', 'name', {required: true, minlength: 2, maxlength: 120, value: item?.name ?? ''}),
    inputField('Categoria', 'category', {maxlength: 60, value: item?.category ?? '', placeholder: 'Facial, corporal, capilar, injetável…'}),
    field('Descrição para o cliente', element('textarea', {name: 'description', maxlength: 1000, rows: 2}, item?.description ?? '')),
    inputField('Duração (minutos)', 'duration_minutes', {type: 'number', min: 5, max: 480, required: true, value: item?.duration_minutes ?? 60}),
    inputField('Preço (R$)', 'price', {inputmode: 'decimal', required: true, value: centsInput(item?.price_cents ?? 0)}),
    inputField('Sessões recomendadas', 'recommended_sessions', {type: 'number', min: 1, max: 60, value: item?.recommended_sessions ?? 1}),
    inputField('Intervalo entre sessões (dias)', 'session_interval_days', {type: 'number', min: 0, max: 365, value: item?.session_interval_days ?? 0}),
    field('Equipamento usado', select([['', 'Nenhum'], ...options(activeOnly(model.equipment))], {name: 'equipment_id'}, item?.equipment_id ?? '')),
    field('Profissionais que realizam', multiSelect('professional_ids', activeOnly(model.professionals), performers),
      'Segure Ctrl (ou Cmd) para escolher mais de um.'),
    field('Preparo (orientação antes)', element('textarea', {name: 'preparation', maxlength: 1000, rows: 2}, item?.preparation ?? '')),
    field('Cuidados depois', element('textarea', {name: 'aftercare', maxlength: 1000, rows: 2}, item?.aftercare ?? '')),
    checkField('Precisa de sala', 'needs_room', item?.needs_room ?? false),
    checkField('Exige anamnese antes do primeiro atendimento', 'requires_anamnesis', item?.requires_anamnesis ?? false),
    checkField('Pode ser agendado pelo atendimento automático', 'online_booking', item?.online_booking ?? true),
    checkField('Ativo', 'active', item?.active ?? true),
  ], item ? 'Salvar procedimento' : 'Cadastrar procedimento', (data, form) => save(item ? `/procedures/${item.id}` : '/procedures', {
    method: item ? 'PUT' : 'POST',
    body: {
      name: text(data, 'name'), category: text(data, 'category'), description: text(data, 'description'),
      duration_minutes: Number(data.get('duration_minutes')), price_cents: toCents(data.get('price')),
      recommended_sessions: Number(data.get('recommended_sessions')), session_interval_days: Number(data.get('session_interval_days')),
      equipment_id: optional(data, 'equipment_id'), professional_ids: picked(form, 'professional_ids'),
      preparation: text(data, 'preparation'), aftercare: text(data, 'aftercare'), needs_room: flag(data, 'needs_room'),
      requires_anamnesis: flag(data, 'requires_anamnesis'), online_booking: flag(data, 'online_booking'), active: flag(data, 'active'),
    },
  }, item ? 'Procedimento salvo.' : 'Procedimento cadastrado.'));
}

export function proceduresView(model, canEdit, save) {
  const team = byId(model.professionals);
  const {slot, editButton} = editorSlot();
  const search = element('input', {type: 'search', placeholder: 'Nome ou categoria', 'aria-label': 'Buscar procedimento', maxlength: 80});
  const size = select(PAGE_SIZES, {'aria-label': 'Quantos procedimentos mostrar'}, '10');
  const results = element('div', {class: 'stack'});
  let page = 0;
  const row = (item) => [
    element('strong', {}, item.name), item.category || '—', `${item.duration_minutes} min`, money(item.price_cents),
    item.recommended_sessions > 1 ? `${item.recommended_sessions} sessões, a cada ${item.session_interval_days} dias` : 'Sessão única',
    model.links.filter((link) => link.procedure_id === item.id).map((link) => team.get(link.professional_id)?.name).filter(Boolean).join(', ') || badge('Sem profissional', 'warn'),
    state(item),
    canEdit ? editButton(`Editar ${item.name}`, () => procedureForm(model, item, save)) : '',
  ];
  const draw = () => {
    const term = search.value.trim();
    const found = model.procedures.filter((item) => matches(`${item.name} ${item.category ?? ''}`, term));
    const view = paginate(found, {page, size: size.value, noun: found.length === 1 ? 'procedimento' : 'procedimentos', go: (to) => { page = to; draw(); }});
    page = view.page;
    results.replaceChildren(
      table(['Procedimento', 'Categoria', 'Duração', 'Preço', 'Protocolo', 'Profissionais', 'Situação', ''], view.slice.map(row),
        term ? 'Nenhum procedimento encontrado.' : 'Nenhum procedimento cadastrado. Cadastre os procedimentos para começar a agendar.'),
      found.length ? view.bar : '');
  };
  search.addEventListener('input', () => { page = 0; draw(); });
  size.addEventListener('change', () => { page = 0; draw(); });
  draw();
  return panel('Procedimentos',
    element('p', {class: 'muted'}, 'O que a clínica oferece, com duração, preço, protocolo de sessões e quem realiza.'),
    canEdit ? disclosure('Cadastrar procedimento', procedureForm(model, null, save)) : null,
    slot,
    element('div', {class: 'clinic-client-filters'}, field('Buscar', search), field('Mostrar', size)),
    results);
}

// --- Equipe e expediente ------------------------------------------------------------------------

function professionalForm(model, item, save, members = []) {
  const performs = new Set(model.links.filter((link) => link.professional_id === item?.id).map((link) => link.procedure_id));
  return actionForm([
    inputField('Nome', 'name', {required: true, minlength: 2, maxlength: 100, value: item?.name ?? ''}),
    inputField('Especialidade', 'specialty', {maxlength: 100, value: item?.specialty ?? '', placeholder: 'Esteticista, biomédica, dermatologista…'}),
    inputField('Registro profissional', 'council_registration', {maxlength: 40, value: item?.council_registration ?? '', placeholder: 'CRBM, CRM, COREN…'}),
    inputField('Telefone', 'phone', {type: 'tel', value: formatPhone(item?.phone)}),
    inputField('E-mail', 'email', {type: 'email', maxlength: 320, value: item?.email ?? ''}),
    inputField('Comissão (%)', 'commission', {inputmode: 'decimal', value: ((item?.commission_bp ?? 0) / 100).toString().replace('.', ',')}),
    field('Usuário do portal', select([['', 'Sem usuário'], ...members.map((member) => [member.user_id, member.email])], {name: 'user_id'}, item?.user_id ?? ''),
      'Ligue o profissional ao usuário dele para que acesse o prontuário dos clientes.'),
    field('Procedimentos que realiza', multiSelect('procedure_ids', activeOnly(model.procedures), performs),
      'Segure Ctrl (ou Cmd) para escolher mais de um.'),
    checkField('Ativo', 'active', item?.active ?? true),
  ], item ? 'Salvar profissional' : 'Cadastrar profissional', (data, form) => {
    const commission = Math.round(Number(text(data, 'commission').replace(',', '.') || 0) * 100);
    if (!(commission >= 0 && commission <= 10000)) throw new UserMessage('A comissão vai de 0% a 100%.');
    return save(item ? `/professionals/${item.id}` : '/professionals', {
      method: item ? 'PUT' : 'POST',
      body: {
        name: text(data, 'name'), specialty: text(data, 'specialty'), council_registration: text(data, 'council_registration'),
        phone: optional(data, 'phone'), email: optional(data, 'email'), commission_bp: commission,
        procedure_ids: picked(form, 'procedure_ids'), active: flag(data, 'active'), user_id: optional(data, 'user_id'),
      },
    }, item ? 'Profissional salvo.' : 'Profissional cadastrado.');
  });
}

function hoursForm(model, item, save) {
  return actionForm([
    field('Profissional', select(options(activeOnly(model.professionals)), {name: 'professional_id', required: true, disabled: Boolean(item)}, item?.professional_id ?? '')),
    field('Dia da semana', select(weekdays.map((day, index) => [String(index), day]), {name: 'weekday'}, String(item?.weekday ?? 0))),
    inputField('Início', 'opens_at', {type: 'time', required: true, value: item?.opens_at?.slice(0, 5) ?? '09:00'}),
    inputField('Fim', 'closes_at', {type: 'time', required: true, value: item?.closes_at?.slice(0, 5) ?? '18:00'}),
    model.units.length ? field('Unidade', select([['', 'Qualquer'], ...options(activeOnly(model.units))], {name: 'unit_id'}, item?.unit_id ?? '')) : null,
    checkField('Ativo', 'active', item?.active ?? true),
  ], item ? 'Salvar expediente' : 'Incluir expediente', (data) => save(item ? `/hours/${item.id}` : '/hours', {
    method: item ? 'PUT' : 'POST',
    body: {
      professional_id: item?.professional_id ?? text(data, 'professional_id'), weekday: Number(data.get('weekday')),
      opens_at: text(data, 'opens_at'), closes_at: text(data, 'closes_at'), unit_id: optional(data, 'unit_id'),
      active: flag(data, 'active'),
    },
  }, 'Expediente salvo.', 'Este horário sobrepõe outro expediente ou deixaria atendimentos futuros fora do horário.'));
}

export function teamView(model, canEdit, save, members = []) {
  const people = editorSlot();
  const shifts = editorSlot();
  const team = model.professionals.map((item) => [
    element('span', {}, element('strong', {}, item.name), item.user_id ? badge(' Acessa prontuário', 'info') : null), item.specialty || '—', item.council_registration || '—',
    formatPhone(item.phone) || '—', percent(item.commission_bp), state(item),
    canEdit ? people.editButton(`Editar ${item.name}`, () => professionalForm(model, item, save, members)) : '',
  ]);
  const names = byId(model.professionals);
  const hours = model.hours.map((item) => [
    names.get(item.professional_id)?.name ?? '—', weekdays[item.weekday], `${item.opens_at.slice(0, 5)}–${item.closes_at.slice(0, 5)}`,
    state(item), canEdit ? shifts.editButton('Editar expediente', () => hoursForm(model, item, save)) : '',
  ]);
  return element('div', {class: 'stack'},
    panel('Profissionais',
      canEdit ? disclosure('Cadastrar profissional', professionalForm(model, null, save, members)) : null,
      people.slot,
      table(['Nome', 'Especialidade', 'Registro', 'Telefone', 'Comissão', 'Situação', ''], team, 'Nenhum profissional cadastrado.')),
    panel('Expediente',
      element('p', {class: 'muted'}, 'Os horários livres da agenda saem do expediente de cada profissional.'),
      canEdit && model.professionals.length ? disclosure('Incluir expediente', hoursForm(model, null, save)) : null,
      shifts.slot,
      table(['Profissional', 'Dia', 'Horário', 'Situação', ''], hours, 'Nenhum expediente cadastrado.')));
}

// --- Estrutura: unidades, salas e equipamentos -------------------------------------------------

function simpleForm(kind, item, model, save) {
  const units = activeOnly(model.units);
  const fields = [inputField('Nome', 'name', {required: true, maxlength: 100, value: item?.name ?? ''})];
  if (kind === 'units') {
    fields.push(inputField('Endereço', 'address', {maxlength: 300, value: item?.address ?? ''}),
      inputField('Telefone', 'phone', {type: 'tel', value: formatPhone(item?.phone)}));
  } else if (units.length) {
    fields.push(field('Unidade', select([['', 'Todas'], ...options(units)], {name: 'unit_id'}, item?.unit_id ?? '')));
  }
  if (kind === 'equipment') fields.push(inputField('Próxima manutenção', 'next_maintenance', {type: 'date', value: item?.next_maintenance ?? ''}));
  fields.push(checkField('Ativo', 'active', item?.active ?? true));
  const label = {units: 'unidade', rooms: 'sala', equipment: 'equipamento'}[kind];
  return actionForm(fields, item ? 'Salvar' : `Cadastrar ${label}`, (data) => {
    const body = {name: text(data, 'name'), active: flag(data, 'active')};
    if (kind === 'units') Object.assign(body, {address: text(data, 'address'), phone: optional(data, 'phone')});
    else body.unit_id = optional(data, 'unit_id');
    if (kind === 'equipment') body.next_maintenance = optional(data, 'next_maintenance');
    return save(item ? `/${kind}/${item.id}` : `/${kind}`, {method: item ? 'PUT' : 'POST', body}, 'Cadastro salvo.');
  });
}

export function structureView(model, canEdit, save) {
  const units = byId(model.units);
  const unitName = (item) => (item.unit_id ? units.get(item.unit_id)?.name ?? '—' : 'Todas');
  const section = (kind, title, hint, headers, cells) => {
    const {slot, editButton} = editorSlot();
    return panel(title, element('p', {class: 'muted'}, hint),
      canEdit ? disclosure(`Cadastrar ${title.toLowerCase().replace(/s$/, '')}`, simpleForm(kind, null, model, save)) : null,
      slot,
      table(headers, model[kind].map((item) => [...cells(item), state(item),
        canEdit ? editButton(`Editar ${item.name}`, () => simpleForm(kind, item, model, save)) : ''])));
  };
  return element('div', {class: 'stack'},
    section('units', 'Unidades', 'Endereços da clínica. Opcional para quem tem um só endereço.', ['Unidade', 'Endereço', 'Situação', ''],
      (item) => [element('strong', {}, item.name), item.address || '—']),
    section('rooms', 'Salas', 'Procedimentos que "precisam de sala" recebem uma sala livre automaticamente.', ['Sala', 'Unidade', 'Situação', ''],
      (item) => [element('strong', {}, item.name), unitName(item)]),
    section('equipment', 'Equipamentos', 'Um equipamento só atende um procedimento por vez.', ['Equipamento', 'Unidade', 'Manutenção', 'Situação', ''],
      (item) => [element('strong', {}, item.name), unitName(item), dateLabel(item.next_maintenance && `${item.next_maintenance}T12:00:00Z`)]));
}

// --- Configurações -----------------------------------------------------------------------------

export function settingsView(model, canEdit, save) {
  const value = model.settings;
  if (!canEdit) {
    return panel('Configurações', element('p', {class: 'muted'}, 'Somente o administrador da clínica altera as configurações.'));
  }
  return panel('Configurações da agenda', actionForm([
    inputField('Antecedência mínima para agendar (minutos)', 'minimum_notice_minutes', {type: 'number', min: 0, max: 10080, value: value.minimum_notice_minutes},
      'Vale para o atendimento automático. A recepção pode agendar a qualquer momento.'),
    inputField('Agenda aberta para os próximos (dias)', 'booking_horizon_days', {type: 'number', min: 1, max: 365, value: value.booking_horizon_days}),
    inputField('Cancelamento sem custo até (minutos antes)', 'cancellation_notice_minutes', {type: 'number', min: 0, max: 10080, value: value.cancellation_notice_minutes}),
    field('Intervalo entre horários da agenda', select([5, 10, 15, 20, 30, 60].map((step) => [String(step), `${step} minutos`]),
      {name: 'slot_step_minutes'}, String(value.slot_step_minutes))),
  ], 'Salvar configurações', (data) => save('/settings', {
    method: 'PUT',
    body: {
      minimum_notice_minutes: Number(data.get('minimum_notice_minutes')), booking_horizon_days: Number(data.get('booking_horizon_days')),
      cancellation_notice_minutes: Number(data.get('cancellation_notice_minutes')), slot_step_minutes: Number(data.get('slot_step_minutes')),
    },
  }, 'Configurações salvas.')));
}

// Dados da clínica para os clientes: vão na confirmação e no lembrete do WhatsApp e no atendente virtual.
export function contactView(model, canEdit, save) {
  if (!canEdit) return null;
  const value = model.contact || {};
  const input = (label, name, attributes, hint) => inputField(label, name, {value: value[name] || '', ...attributes}, hint);
  return panel('Dados da clínica', element('p', {class: 'muted'},
    'Aparecem para os clientes: o endereço e o link do Google Maps vão na mensagem de confirmação e no lembrete do WhatsApp, ' +
    'e o atendente virtual usa todos estes dados para responder sobre endereço, como chegar e contatos.'),
  actionForm([
    input('Endereço completo', 'address', {maxlength: 300, placeholder: 'Rua, número, bairro, cidade'}),
    input('Link do Google Maps', 'maps_url', {type: 'url', maxlength: 500, placeholder: 'https://maps.app.goo.gl/...'},
      'No Google Maps, abra a clínica, toque em "Compartilhar" e copie o link.'),
    field('Como chegar (opcional)', element('textarea', {name: 'directions', maxlength: 500, rows: 3,
      placeholder: 'Ponto de referência, estacionamento, andar, interfone…'}, value.directions || '')),
    element('div', {class: 'form-grid'},
      input('Telefone', 'phone', {type: 'tel', maxlength: 40, placeholder: '(11) 99999-9999'}),
      input('Instagram', 'instagram', {maxlength: 100, placeholder: '@suaclinica'}),
      input('Site', 'website', {maxlength: 290, placeholder: 'https://...'}),
      input('E-mail', 'email', {type: 'email', maxlength: 320})),
  ], 'Salvar dados da clínica', async (data) => void await save('/settings/contact', {
    method: 'PUT',
    body: Object.fromEntries(['address', 'maps_url', 'directions', 'phone', 'instagram', 'website', 'email']
      .map((name) => [name, text(data, name)])),
  }, 'Dados da clínica salvos.', {422: 'Confira os dados: o link precisa ser do Google Maps (https://maps.app.goo.gl/...), o Instagram é o @ da clínica e o e-mail precisa ser válido.'})));
}
