// Barber Manager: fila de espera (na loja e pelo WhatsApp) e painel do dia para TV, totem ou tablet.
import {api, ApiError, resource} from '../client.js';
import {
  actionForm, button, element, field, inputField, muted, notice, panel, runAction, select, statusMessage, UserMessage,
} from '../ui.js';
import {comandaPanel} from './agenda.js';
import {formatPhone, normalizePhone} from './clients.js';

const timeZone = 'America/Sao_Paulo';
const clock = new Intl.DateTimeFormat('pt-BR', {timeZone, hour: '2-digit', minute: '2-digit', hourCycle: 'h23'});
const longDay = new Intl.DateTimeFormat('pt-BR', {timeZone, weekday: 'long', day: '2-digit', month: 'long'});
const shortDay = new Intl.DateTimeFormat('pt-BR', {timeZone: 'UTC', weekday: 'short', day: '2-digit', month: '2-digit'});
const localParts = new Intl.DateTimeFormat('en-CA', {timeZone, year: 'numeric', month: '2-digit', day: '2-digit'});
const REFRESH_MS = 30000;

const todayLocal = (date = new Date()) => localParts.format(date);
const timeOf = (value) => clock.format(new Date(value));
const pairs = (items) => items.map(({id, name}) => [id, name]);
// No painel e na fila aparece só o primeiro nome do cliente.
const firstName = (label) => String(label ?? '').replace(/\s*·\s*WhatsApp$/, '').trim().split(/\s+/)[0] || 'Cliente';

function weekdayOf(day) {
  return (new Date(`${day}T12:00:00Z`).getUTCDay() + 6) % 7;
}

function shiftDate(day, days) {
  const date = new Date(`${day}T00:00:00Z`);
  date.setUTCDate(date.getUTCDate() + days);
  return date.toISOString().slice(0, 10);
}

function catalogOf(model) {
  const professionals = model.professionals.filter((item) => item.active);
  const services = model.services.filter((item) => item.active);
  return {
    professionals, services,
    professionalName: new Map(model.professionals.map((item) => [item.id, item.name])),
    serviceName: new Map(model.services.map((item) => [item.id, item.name])),
  };
}

function servicesText(entry, catalog) {
  return entry.service_ids.map((id) => catalog.serviceName.get(id) ?? 'Serviço').join(' + ');
}

// --- Aba "Fila de espera" ------------------------------------------------------------------------

export async function renderQueue(holder, {base, signal, model}) {
  const catalog = catalogOf(model);
  const path = `${base}/queue`;
  const feedback = statusMessage();
  const walkInList = element('div', {class: 'stack compact'});
  const remoteList = element('div', {class: 'stack compact'});
  const calledList = element('div', {class: 'stack compact'});
  let requestId = crypto.randomUUID();
  let remoteRequest = crypto.randomUUID();

  async function send(target, options, done) {
    await api(target, {...options, signal, detail: true});
    feedback.className = 'status-message success';
    feedback.textContent = done;
    await refresh();
    return done;
  }

  const anyBarber = [['', 'Qualquer barbeiro (o primeiro livre)'], ...pairs(catalog.professionals)];
  const serviceOptions = catalog.services.map((item) => [item.id, `${item.name} · ${item.duration_minutes} min`]);

  const walkInForm = actionForm([element('div', {class: 'form-grid'},
    inputField('Primeiro nome', 'name', {maxlength: 80, required: true, autocomplete: 'off'}),
    field('Serviço', select([['', 'Selecione'], ...serviceOptions], {name: 'service', required: true})),
    field('Barbeiro', select(anyBarber, {name: 'professional_id'})),
    inputField('Telefone (opcional)', 'phone', {type: 'tel', maxlength: 20, autocomplete: 'off'}),
  )], 'Colocar na fila', async (data, form) => {
    const body = {channel: 'presencial', name: String(data.get('name')).trim(), service_ids: [data.get('service')],
      request_id: requestId};
    if (data.get('professional_id')) body.professional_id = data.get('professional_id');
    const typed = String(data.get('phone') ?? '').trim();
    if (typed) {
      body.phone = normalizePhone(typed);
      if (!body.phone) throw new UserMessage('Informe o telefone com DDD, por exemplo (11) 98888-7777.');
    }
    const message = await send(path, {method: 'POST', body}, `${body.name} entrou na fila.`);
    requestId = crypto.randomUUID();
    form.reset();
    return message;
  });

  const today = todayLocal();
  const remoteForm = actionForm([element('div', {class: 'form-grid'},
    inputField('Nome', 'name', {maxlength: 80, required: true, autocomplete: 'off'}),
    inputField('WhatsApp', 'phone', {type: 'tel', maxlength: 20, required: true, autocomplete: 'off'}),
    inputField('Data', 'day', {type: 'date', min: today, value: today, required: true}),
    field('Serviço', select([['', 'Selecione'], ...serviceOptions], {name: 'service', required: true})),
    field('Barbeiro', select([['', 'Qualquer barbeiro'], ...pairs(catalog.professionals)], {name: 'professional_id'})),
    inputField('A partir de (opcional)', 'after_time', {type: 'time'}),
    inputField('Até (opcional)', 'before_time', {type: 'time'}),
  )], 'Incluir na lista de espera', async (data, form) => {
    const phone = normalizePhone(data.get('phone'));
    if (!phone) throw new UserMessage('Informe o WhatsApp com DDD, por exemplo (11) 98888-7777.');
    const body = {channel: 'whatsapp', name: String(data.get('name')).trim(), phone, day: data.get('day'),
      service_ids: [data.get('service')], request_id: remoteRequest};
    for (const key of ['professional_id', 'after_time', 'before_time']) if (data.get(key)) body[key] = data.get(key);
    const message = await send(path, {method: 'POST', body}, `${body.name} entrou na lista de espera.`);
    remoteRequest = crypto.randomUUID();
    form.reset();
    return message;
  });

  function walkInRow(entry) {
    const status = statusMessage();
    const preferred = entry.professional_id ? catalog.professionalName.get(entry.professional_id) : 'qualquer barbeiro';
    const forecast = entry.estimated_start
      ? `previsão ${timeOf(entry.estimated_start)} com ${catalog.professionalName.get(entry.estimated_professional_id) ?? '—'}`
      : 'sem previsão no expediente de hoje';
    const who = select(pairs(catalog.professionals), {'aria-label': `Barbeiro que vai atender ${entry.name}`},
      entry.professional_id ?? entry.estimated_professional_id ?? '');
    const callButton = button('Chamar agora');
    callButton.addEventListener('click', runAction(callButton, status, () => {
      if (!who.value) throw new UserMessage('Escolha o barbeiro.');
      return send(`${path}/${resource(entry.id)}/call`, {method: 'POST', body: {professional_id: who.value}},
        `${entry.name} chamado. O atendimento entrou na agenda.`);
    }));
    const leave = button('Desistiu', true);
    leave.addEventListener('click', runAction(leave, status, () => (
      window.confirm(`Tirar ${entry.name} da fila?`) ? send(`${path}/${resource(entry.id)}`, {method: 'DELETE'}, `${entry.name} saiu da fila.`) : null)));
    const since = Math.max(0, Math.round((Date.now() - Date.parse(entry.created_at)) / 60000));
    return element('article', {class: 'record queue-row'},
      element('strong', {}, `${entry.position}. ${entry.name} · ${servicesText(entry, catalog)}`),
      muted(`Prefere ${preferred} · ${forecast} · aguardando há ${since} min`),
      element('div', {class: 'form-actions'}, field('Atender com', who), callButton, leave), status);
  }

  function remoteRow(entry) {
    const status = statusMessage();
    const leave = button('Remover', true);
    leave.addEventListener('click', runAction(leave, status, () => (
      window.confirm(`Tirar ${entry.name} da lista de espera?`) ? send(`${path}/${resource(entry.id)}`, {method: 'DELETE'}, `${entry.name} saiu da lista.`) : null)));
    const range = entry.after_time || entry.before_time
      ? ` · ${entry.after_time ? `a partir de ${entry.after_time.slice(0, 5)}` : ''}${entry.after_time && entry.before_time ? ' ' : ''}${entry.before_time ? `até ${entry.before_time.slice(0, 5)}` : ''}`
      : ' · qualquer horário';
    const state = entry.status === 'oferecido' && entry.offer
      ? `Oferta enviada: ${timeOf(entry.offer.starts_at)} com ${catalog.professionalName.get(entry.offer.professional_id) ?? '—'}, aguardando resposta até ${timeOf(entry.offer.expires_at)}`
      : 'Aguardando um horário vagar';
    return element('article', {class: 'record'},
      element('strong', {}, `${shortDay.format(new Date(`${entry.day}T00:00:00Z`))} · ${entry.name} · ${servicesText(entry, catalog)}`),
      muted(`${formatPhone(entry.phone)} · ${entry.professional_id ? catalog.professionalName.get(entry.professional_id) : 'qualquer barbeiro'}${range}`),
      muted(state), element('div', {class: 'form-actions'}, leave), status);
  }

  async function refresh() {
    const view = await api(path, {signal});
    if (signal?.aborted) return;
    const walkIn = view.entries.filter((entry) => entry.channel === 'presencial');
    const remote = view.entries.filter((entry) => entry.channel === 'whatsapp');
    walkInList.replaceChildren(...(walkIn.length ? walkIn.map(walkInRow) : [muted('Ninguém na fila agora.')]));
    remoteList.replaceChildren(...(remote.length ? remote.map(remoteRow) : [muted('Ninguém na lista de espera.')]));
    calledList.replaceChildren(...(view.called.length ? view.called.map((entry) => muted(
      `${timeOf(entry.updated_at)} · ${entry.name} · ${servicesText(entry, catalog)} · ${catalog.professionalName.get(entry.professional_id) ?? '—'}`))
      : [muted('Ninguém foi chamado hoje.')]));
  }

  holder.replaceChildren(
    feedback,
    panel('Fila na loja', muted('Para quem chegou sem horário. A previsão considera a agenda de hoje e a ordem de chegada; "Chamar agora" registra o atendimento confirmado na agenda do barbeiro.'),
      catalog.services.length && catalog.professionals.length ? walkInForm : muted('Cadastre barbeiros e serviços ativos para usar a fila.'),
      walkInList),
    panel('Lista de espera pelo WhatsApp', muted('Quem não achou horário. Quando vagar um horário compatível, o atendente do WhatsApp oferece ao primeiro da lista, que tem 15 minutos para responder sim. O cliente também pode entrar na lista conversando com o atendente.'),
      catalog.services.length ? remoteForm : null, remoteList),
    panel('Chamados hoje', calledList),
  );
  await refresh();

  // Atualiza sozinha, exceto enquanto alguém digita.
  const timer = setInterval(() => {
    if (!document.hidden && !holder.contains(document.activeElement)) void refresh().catch(() => {});
  }, REFRESH_MS);
  signal?.addEventListener('abort', () => clearInterval(timer));
}

// --- Aba "Painel": todos os barbeiros numa tela, para TV, totem ou tablet --------------------------
// Hoje: situação de cada barbeiro e, no horário de cada cliente, "Iniciar atendimento" ou "Aguardar
// mais 10 minutos" (depois da espera, também "Registrar falta"). Tocar num horário abre a comanda.
// Outros dias: a agenda inteira de cada barbeiro; o painel volta sozinho para hoje.

const ACTIVE = ['scheduled', 'confirmed'];
const ARRIVAL_WINDOW_MS = 75 * 60000;  // o painel pergunta pelo cliente até 1h15 depois do horário
const BACK_TO_TODAY_MS = 3 * 60000;
const listedStatus = {completed: 'concluído', no_show: 'falta'};

function windowsOn(model, professionalId, day) {
  const weekday = weekdayOf(day);
  return model.hours.filter((item) => item.active && item.professional_id === professionalId && item.weekday === weekday)
    .sort((a, b) => a.opens_at.localeCompare(b.opens_at));
}

// Botão de duas etapas: evita confirm() do navegador, que tira o painel da tela cheia.
function twoStep(label, confirmLabel, feedback, action) {
  const control = button(label, true);
  let armed = 0;
  const perform = runAction(control, feedback, action);
  control.addEventListener('click', () => {
    if (Date.now() - armed < 5000) {
      armed = 0;
      control.textContent = label;
      void perform();
      return;
    }
    armed = Date.now();
    control.textContent = confirmLabel;
    setTimeout(() => { if (armed && Date.now() - armed >= 5000) { armed = 0; control.textContent = label; } }, 5100);
  });
  return control;
}

function hoursText(hours, prefix) {
  return hours.length ? element('p', {class: 'barber-panel-hours'},
    `${prefix} ${hours.map((item) => `${item.opens_at.slice(0, 5)}–${item.closes_at.slice(0, 5)}`).join(', ')}`) : null;
}

function slotLine(slot, services, open, extra = null) {
  const content = [
    element('time', {}, timeOf(slot.starts_at)),
    element('span', {}, `${firstName(slot.label)} · ${services.get(slot.service_id) ?? ''}`),
    slot.status === 'confirmed' ? element('span', {class: 'barber-panel-ok', title: 'Confirmado'}, '✓') : null,
    listedStatus[slot.status] ? element('span', {class: 'barber-panel-tag'}, listedStatus[slot.status]) : null,
    extra,
  ];
  const target = element('button', {type: 'button', class: 'barber-panel-slot', 'aria-label': `Abrir comanda: ${slot.label}`}, content);
  target.addEventListener('click', () => open(slot.id));
  return element('li', {}, target);
}

function todayCard(model, professional, day, now, queue, actions) {
  const services = new Map(model.services.map((item) => [item.id, item.name]));
  const mine = model.slots.filter((slot) => slot.professional_id === professional.id && slot.status !== 'cancelled');
  const appointments = mine.filter((slot) => slot.kind === 'appointment');
  const blocked = mine.find((slot) => slot.kind === 'block' && slot.status === 'blocked'
    && Date.parse(slot.starts_at) <= now && now < Date.parse(slot.ends_at));
  const unresolved = appointments.filter((slot) => ACTIVE.includes(slot.status) && !slot.started_at);
  const inProgress = appointments.find((slot) => ACTIVE.includes(slot.status) && slot.started_at);
  const pending = unresolved.filter((slot) => Date.parse(slot.starts_at) <= now
    && (now < Date.parse(slot.starts_at) + ARRIVAL_WINDOW_MS || now < Date.parse(slot.ends_at)))
    .sort((a, b) => a.starts_at.localeCompare(b.starts_at));
  const upcoming = unresolved.filter((slot) => Date.parse(slot.starts_at) > now)
    .sort((a, b) => a.starts_at.localeCompare(b.starts_at));
  const hours = windowsOn(model, professional.id, day);
  const nowClock = clock.format(new Date(now));
  const working = hours.some((item) => item.opens_at.slice(0, 5) <= nowClock && nowClock < item.closes_at.slice(0, 5));

  let state = 'free';
  let text = 'Livre agora';
  let detail = null;
  const buttons = [];
  const arrival = pending[0];
  if (inProgress) {
    state = 'busy';
    const late = now > Date.parse(inProgress.ends_at);
    text = `Atendendo ${firstName(inProgress.label)}`;
    detail = `desde ${timeOf(inProgress.started_at)} · ${late ? 'previsto até' : 'até'} ${timeOf(inProgress.ends_at)}`;
    buttons.push(actions.openButton(inProgress, 'Comanda / finalizar'));
  } else if (arrival) {
    const waiting = arrival.wait_until && Date.parse(arrival.wait_until) > now;
    state = 'arrival';
    text = waiting ? `Aguardando ${firstName(arrival.label)}` : `${firstName(arrival.label)} chegou?`;
    detail = waiting ? `horário ${timeOf(arrival.starts_at)} · espera até ${timeOf(arrival.wait_until)}`
      : `horário ${timeOf(arrival.starts_at)}${arrival.wait_until ? ' · tempo de espera encerrado' : ''}`;
    buttons.push(actions.start(arrival));
    if (!waiting) buttons.push(actions.wait(arrival));
    if (arrival.wait_until && !waiting) buttons.push(actions.noShow(arrival));
  } else if (blocked) {
    state = 'off';
    text = `Pausa até ${timeOf(blocked.ends_at)}`;
  } else if (!working) {
    state = 'off';
    text = hours.length ? 'Fora do expediente agora' : 'Não trabalha hoje';
  } else if (upcoming[0] && Date.parse(upcoming[0].starts_at) - now <= 15 * 60000) {
    text = `Livre · próximo às ${timeOf(upcoming[0].starts_at)}`;
  }
  // Outro cliente já no horário enquanto o barbeiro atende: aparece na lista com destaque.
  const behind = inProgress ? pending : pending.slice(1);
  const lines = [...behind.map((slot) => slotLine(slot, services, actions.open,
    element('span', {class: 'barber-panel-tag late'}, 'no horário'))),
  ...upcoming.slice(0, 5).map((slot) => slotLine(slot, services, actions.open))];
  const waitingQueue = queue.filter((entry) => entry.estimated_professional_id === professional.id).length;
  return element('article', {class: `barber-panel-card ${state}`},
    element('h3', {}, professional.name),
    element('p', {class: 'barber-panel-state'}, text),
    detail ? element('p', {class: 'barber-panel-detail'}, detail) : null,
    buttons.length ? element('div', {class: 'barber-panel-actions'}, buttons) : null,
    hoursText(hours, 'Hoje'),
    lines.length ? element('ol', {class: 'barber-panel-next'}, lines)
      : hours.length ? element('p', {class: 'barber-panel-empty'}, 'Sem mais horários hoje') : null,
    waitingQueue ? element('p', {class: 'barber-panel-wait'}, `${waitingQueue} na fila para ele`) : null);
}

function dayCard(model, professional, day, open) {
  const services = new Map(model.services.map((item) => [item.id, item.name]));
  const appointments = model.slots.filter((slot) => slot.professional_id === professional.id && slot.kind === 'appointment'
    && slot.status !== 'cancelled').sort((a, b) => a.starts_at.localeCompare(b.starts_at));
  const blocks = model.slots.filter((slot) => slot.professional_id === professional.id && slot.kind === 'block'
    && slot.status === 'blocked');
  const hours = windowsOn(model, professional.id, day);
  const text = appointments.length ? `${appointments.length} ${appointments.length === 1 ? 'atendimento' : 'atendimentos'}`
    : hours.length ? 'Sem atendimentos' : 'Não trabalha neste dia';
  return element('article', {class: `barber-panel-card ${hours.length ? 'free' : 'off'}`},
    element('h3', {}, professional.name),
    element('p', {class: 'barber-panel-state'}, text),
    hoursText(hours, 'Expediente'),
    blocks.length ? element('p', {class: 'barber-panel-detail'}, blocks.map((slot) => `Pausa ${timeOf(slot.starts_at)}–${timeOf(slot.ends_at)}`).join(' · ')) : null,
    appointments.length ? element('ol', {class: 'barber-panel-next'}, appointments.slice(0, 14).map((slot) => slotLine(slot, services, open))) : null,
    appointments.length > 14 ? element('p', {class: 'barber-panel-empty'}, `+ ${appointments.length - 14} na aba Agenda`) : null);
}

export async function renderPanel(holder, {base, signal, companyName = '', canEdit = false}) {
  const board = element('section', {class: 'barber-panel', 'aria-live': 'polite'});
  const title = element('h2', {});
  const clockText = element('p', {class: 'barber-panel-clock'});
  const dayText = element('p', {class: 'barber-panel-day'});
  const grid = element('div', {class: 'barber-panel-grid'});
  const queueBox = element('aside', {class: 'barber-panel-queue'});
  const status = element('p', {class: 'barber-panel-updated'});
  const feedback = statusMessage();
  feedback.classList.add('barber-panel-feedback');
  const fullscreen = button('Tela cheia', true);
  // iPhone (Safari e Chrome no iOS) não permite tela cheia de uma página: no lugar, o painel cobre a
  // janela inteira do navegador (classe barber-kiosk). Vale o mesmo se o navegador recusar o pedido.
  let pseudo = false;
  const nativeActive = () => (document.fullscreenElement ?? document.webkitFullscreenElement) === board;
  const exitNative = () => void (document.exitFullscreen ?? document.webkitExitFullscreen)?.call(document);
  const syncLabel = () => {
    fullscreen.textContent = pseudo || nativeActive() ? 'Sair da tela cheia' : 'Tela cheia';
  };
  const setPseudo = (on) => {
    pseudo = on;
    board.classList.toggle('barber-kiosk', on);
    document.documentElement.classList.toggle('barber-kiosk-open', on);
    syncLabel();
  };
  fullscreen.addEventListener('click', async () => {
    if (pseudo) { setPseudo(false); return; }
    if (nativeActive()) { exitNative(); return; }
    const request = board.requestFullscreen ?? board.webkitRequestFullscreen;
    try {
      if (!request) throw new Error('sem suporte');
      await request.call(board);
      if (!nativeActive()) setTimeout(() => { if (!nativeActive()) setPseudo(true); }, 300);
    } catch {
      setPseudo(true);
    }
  });
  document.addEventListener('fullscreenchange', syncLabel, {signal});
  document.addEventListener('webkitfullscreenchange', syncLabel, {signal});

  let viewDay = todayLocal();
  let lastTouch = Date.now();
  const go = (day) => {
    viewDay = day;
    lastTouch = Date.now();
    feedback.className = 'status-message barber-panel-feedback';
    feedback.textContent = '';
    draw();
    void load().catch(showOffline);
  };
  const previous = button('◀ Dia anterior', true);
  const todayButton = button('Hoje', true);
  const nextDay = button('Próximo dia ▶', true);
  previous.addEventListener('click', () => go(shiftDate(viewDay, -1)));
  todayButton.addEventListener('click', () => go(todayLocal()));
  nextDay.addEventListener('click', () => go(shiftDate(viewDay, 1)));
  board.addEventListener('pointerdown', () => { lastTouch = Date.now(); });

  // Comanda numa janela sobre o painel (fica visível também em tela cheia).
  const dialog = element('dialog', {class: 'comanda-dialog'});
  const view = {slot: '', message: ''};
  dialog.addEventListener('close', () => { view.slot = ''; view.message = ''; dialog.replaceChildren(); draw(); });
  function showComanda() {
    const body = model && view.slot ? comandaPanel(model, view, canEdit, save, () => dialog.close(), {barber: true}) : null;
    if (!body) { if (dialog.open) dialog.close(); return; }
    dialog.replaceChildren(body);
    if (!dialog.open) dialog.showModal();
  }
  const open = (slotId) => { lastTouch = Date.now(); view.slot = slotId; view.message = ''; showComanda(); };

  async function request(path, options, conflict) {
    try {
      return await api(`${base}${path}`, {...options, signal});
    } catch (error) {
      if (conflict && error instanceof ApiError && conflict[error.status]) throw new UserMessage(conflict[error.status]);
      throw error;
    }
  }
  // Usada pela comanda: grava, recarrega o dia e redesenha a janela.
  async function save(path, options, message, conflict) {
    await request(path, options, typeof conflict === 'string' ? {409: conflict} : conflict);
    if (signal?.aborted) return;
    view.message = message;
    await load();
    showComanda();
  }
  let clearFeedback;
  async function act(path, message, conflict) {
    lastTouch = Date.now();
    clearTimeout(clearFeedback);
    clearFeedback = setTimeout(() => { feedback.className = 'status-message barber-panel-feedback'; feedback.textContent = ''; }, 8000);
    await request(path.startsWith('/') ? path : `/${path}`, {method: 'POST'}, conflict);
    await load();
    return message;
  }
  const actions = {
    open,
    openButton: (slot, label) => {
      const control = button(label);
      control.addEventListener('click', () => open(slot.id));
      return control;
    },
    start: (slot) => {
      const control = button('Iniciar atendimento');
      control.addEventListener('click', runAction(control, feedback, () => act(`/appointments/${resource(slot.id)}/start`,
        `Atendimento de ${firstName(slot.label)} iniciado.`, {409: 'Este atendimento mudou de situação. Aguarde a atualização do painel.'})));
      return control;
    },
    wait: (slot) => {
      const control = button('Aguardar mais 10 minutos', true);
      control.addEventListener('click', runAction(control, feedback, () => act(`/appointments/${resource(slot.id)}/wait`,
        `Aguardando ${firstName(slot.label)} por mais 10 minutos.`, {409: 'Já se passou 1 hora do horário. Inicie o atendimento ou registre a falta.'})));
      return control;
    },
    noShow: (slot) => twoStep('Registrar falta', 'Toque de novo para confirmar a falta', feedback, async () => {
      lastTouch = Date.now();
      await request(`/appointments/${resource(slot.id)}`, {method: 'PATCH', body: {status: 'no_show'}},
        {409: 'Este atendimento mudou de situação. Aguarde a atualização do painel.'});
      await load();
      return `Falta de ${firstName(slot.label)} registrada.`;
    }),
  };

  board.append(element('header', {class: 'barber-panel-head'},
    element('div', {}, title, dayText),
    element('div', {class: 'barber-panel-nav'}, previous, todayButton, nextDay),
    clockText, fullscreen), feedback, grid, queueBox, status, dialog);
  holder.replaceChildren(
    muted('Painel para deixar numa TV, totem ou tablet: mostra cada barbeiro, quem está sendo atendido, os próximos horários e a fila da loja. No horário de cada cliente aparecem "Iniciar atendimento" e "Aguardar mais 10 minutos"; toque num horário para abrir a comanda. Atualiza sozinho a cada 30 segundos.'),
    board);

  let model = null;
  let queue = {entries: []};
  function draw() {
    const now = Date.now();
    const today = todayLocal(new Date(now));
    clockText.textContent = clock.format(new Date(now));
    const isToday = viewDay === today;
    const label = longDay.format(new Date(`${viewDay}T12:00:00Z`));
    title.textContent = `${companyName ? `${companyName} · ` : ''}${isToday ? 'Agenda de hoje' : viewDay === shiftDate(today, 1) ? 'Agenda de amanhã' : 'Agenda do dia'}`;
    dayText.textContent = label[0].toUpperCase() + label.slice(1);
    todayButton.disabled = isToday;
    board.classList.toggle('other-day', !isToday);
    if (!model || dialog.open && grid.childElementCount) return;
    if (model.range_start !== viewDay) return;  // o dia escolhido ainda está carregando
    const walkIn = isToday ? queue.entries.filter((entry) => entry.channel === 'presencial' && entry.status === 'aguardando') : [];
    const professionals = model.professionals.filter((item) => item.active);
    grid.replaceChildren(...(professionals.length
      ? professionals.map((item) => (isToday ? todayCard(model, item, viewDay, now, walkIn, actions) : dayCard(model, item, viewDay, open)))
      : [notice('Cadastre os barbeiros em Cadastros para ver o painel.')]));
    const names = new Map(model.professionals.map((item) => [item.id, item.name]));
    queueBox.hidden = !isToday;
    queueBox.replaceChildren(element('h3', {}, walkIn.length ? `Fila na loja · ${walkIn.length}` : 'Fila na loja'),
      walkIn.length ? element('ol', {}, walkIn.slice(0, 12).map((entry) => element('li', {},
        element('span', {}, firstName(entry.name)),
        element('span', {class: 'barber-panel-eta'}, entry.estimated_start
          ? `≈ ${timeOf(entry.estimated_start)} · ${names.get(entry.estimated_professional_id) ?? ''}` : 'aguardando')))
      ) : element('p', {class: 'barber-panel-empty'}, 'Ninguém aguardando'));
  }

  let revision = 0;
  async function load() {
    const day = viewDay;
    const current = ++revision;
    const query = new URLSearchParams({from: day, to: shiftDate(day, 1)});
    const [snapshot, waiting] = await Promise.all([api(`${base}?${query}`, {signal}),
      day === todayLocal() ? api(`${base}/queue`, {signal}) : Promise.resolve({entries: []})]);
    if (signal?.aborted || current !== revision) return;
    model = snapshot;
    queue = waiting;
    status.textContent = `Atualizado às ${clock.format(new Date())}`;
    status.classList.remove('error');
    draw();
  }
  function showOffline() {
    status.textContent = 'Sem conexão. Última atualização mantida; tentando de novo.';
    status.classList.add('error');
  }

  // Mantém a tela do tablet ligada enquanto o painel estiver aberto (quando o navegador permite).
  let wakeLock = null;
  const keepAwake = async () => {
    try {
      if (!document.hidden && navigator.wakeLock && !wakeLock) {
        wakeLock = await navigator.wakeLock.request('screen');
        wakeLock.addEventListener('release', () => { wakeLock = null; });
      }
    } catch {
      wakeLock = null;
    }
  };
  document.addEventListener('visibilitychange', () => void keepAwake(), {signal});
  void keepAwake();

  draw();
  await load();
  const refresher = setInterval(() => {
    if (!dialog.open) void load().catch(showOffline);
  }, REFRESH_MS);
  const ticker = setInterval(() => {
    // Ninguém mexeu por 3 minutos em outro dia: volta para hoje (a TV não fica presa em outra data).
    if (viewDay !== todayLocal() && !dialog.open && Date.now() - lastTouch > BACK_TO_TODAY_MS) go(todayLocal());
    else draw();
  }, 15000);
  signal?.addEventListener('abort', () => {
    clearInterval(refresher);
    clearInterval(ticker);
    if (dialog.open) dialog.close();
    void wakeLock?.release().catch(() => {});
    document.documentElement.classList.remove('barber-kiosk-open');
    if (nativeActive()) exitNative();
  });
}
