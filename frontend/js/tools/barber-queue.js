// Barber Manager: fila de espera (na loja e pelo WhatsApp) e painel do dia para TV, totem ou tablet.
import {api, resource} from '../client.js';
import {
  actionForm, button, element, field, inputField, muted, notice, panel, runAction, select, statusMessage, UserMessage,
} from '../ui.js';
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

function windowsToday(model, professionalId, day) {
  const weekday = weekdayOf(day);
  return model.hours.filter((item) => item.active && item.professional_id === professionalId && item.weekday === weekday)
    .sort((a, b) => a.opens_at.localeCompare(b.opens_at));
}

function professionalCard(model, professional, day, now, queue) {
  const mine = model.slots.filter((slot) => slot.professional_id === professional.id && slot.status !== 'cancelled');
  const active = (slot) => Date.parse(slot.starts_at) <= now && now < Date.parse(slot.ends_at);
  const current = mine.find((slot) => slot.kind === 'appointment' && ['scheduled', 'confirmed'].includes(slot.status) && active(slot));
  const blocked = mine.find((slot) => slot.kind === 'block' && slot.status === 'blocked' && active(slot));
  const upcoming = mine.filter((slot) => slot.kind === 'appointment' && ['scheduled', 'confirmed'].includes(slot.status)
    && Date.parse(slot.starts_at) > now).sort((a, b) => a.starts_at.localeCompare(b.starts_at));
  const hours = windowsToday(model, professional.id, day);
  const nowClock = clock.format(new Date(now));
  const working = hours.some((item) => item.opens_at.slice(0, 5) <= nowClock && nowClock < item.closes_at.slice(0, 5));

  let state = 'free';
  let text = 'Livre agora';
  if (current) {
    state = 'busy';
    text = `Atendendo ${firstName(current.label)} até ${timeOf(current.ends_at)}`;
  } else if (blocked) {
    state = 'off';
    text = `Pausa até ${timeOf(blocked.ends_at)}`;
  } else if (!working) {
    state = 'off';
    text = hours.length ? 'Fora do expediente agora' : 'Não trabalha hoje';
  } else if (upcoming[0] && Date.parse(upcoming[0].starts_at) - now <= 15 * 60000) {
    text = `Livre · próximo às ${timeOf(upcoming[0].starts_at)}`;
  }
  const services = new Map(model.services.map((item) => [item.id, item.name]));
  const next = upcoming.slice(0, 5).map((slot) => element('li', {},
    element('time', {}, timeOf(slot.starts_at)),
    element('span', {}, `${firstName(slot.label)} · ${services.get(slot.service_id) ?? ''}`),
    slot.status === 'confirmed' ? element('span', {class: 'barber-panel-ok', title: 'Confirmado'}, '✓') : null));
  const waiting = queue.filter((entry) => entry.estimated_professional_id === professional.id).length;
  return element('article', {class: `barber-panel-card ${state}`},
    element('h3', {}, professional.name),
    element('p', {class: 'barber-panel-state'}, text),
    hours.length ? element('p', {class: 'barber-panel-hours'}, `Hoje ${hours.map((item) => `${item.opens_at.slice(0, 5)}–${item.closes_at.slice(0, 5)}`).join(', ')}`) : null,
    next.length ? element('ol', {class: 'barber-panel-next'}, next)
      : hours.length ? element('p', {class: 'barber-panel-empty'}, 'Sem mais horários hoje') : null,
    waiting ? element('p', {class: 'barber-panel-wait'}, `${waiting} na fila para ele`) : null);
}

export async function renderPanel(holder, {base, signal, companyName = ''}) {
  const board = element('section', {class: 'barber-panel', 'aria-live': 'polite'});
  const clockText = element('p', {class: 'barber-panel-clock'});
  const dayText = element('p', {class: 'barber-panel-day'});
  const grid = element('div', {class: 'barber-panel-grid'});
  const queueBox = element('aside', {class: 'barber-panel-queue'});
  const status = element('p', {class: 'barber-panel-updated'});
  const fullscreen = button('Tela cheia', true);
  fullscreen.addEventListener('click', () => {
    if (document.fullscreenElement) void document.exitFullscreen();
    else void board.requestFullscreen?.().catch(() => {});
  });
  document.addEventListener('fullscreenchange', () => {
    fullscreen.textContent = document.fullscreenElement ? 'Sair da tela cheia' : 'Tela cheia';
  }, {signal});
  board.append(element('header', {class: 'barber-panel-head'},
    element('div', {}, element('h2', {}, companyName ? `${companyName} · Agenda de hoje` : 'Agenda de hoje'), dayText),
    clockText, fullscreen), grid, queueBox, status);
  holder.replaceChildren(
    muted('Painel para deixar numa TV, totem ou tablet: mostra cada barbeiro, quem está sendo atendido, os próximos horários e a fila da loja. Atualiza sozinho a cada 30 segundos. Use "Tela cheia" para esconder o restante do portal.'),
    board);

  let model = null;
  let queue = {entries: []};
  function draw() {
    const now = Date.now();
    clockText.textContent = clock.format(new Date(now));
    const day = todayLocal(new Date(now));
    const label = longDay.format(new Date(now));
    dayText.textContent = label[0].toUpperCase() + label.slice(1);
    if (!model) return;
    const walkIn = queue.entries.filter((entry) => entry.channel === 'presencial' && entry.status === 'aguardando');
    const professionals = model.professionals.filter((item) => item.active);
    grid.replaceChildren(...(professionals.length
      ? professionals.map((item) => professionalCard(model, item, day, now, walkIn))
      : [notice('Cadastre os barbeiros em Cadastros para ver o painel.')]));
    const names = new Map(model.professionals.map((item) => [item.id, item.name]));
    queueBox.replaceChildren(element('h3', {}, walkIn.length ? `Fila na loja · ${walkIn.length}` : 'Fila na loja'),
      walkIn.length ? element('ol', {}, walkIn.slice(0, 12).map((entry) => element('li', {},
        element('span', {}, firstName(entry.name)),
        element('span', {class: 'barber-panel-eta'}, entry.estimated_start
          ? `≈ ${timeOf(entry.estimated_start)} · ${names.get(entry.estimated_professional_id) ?? ''}` : 'aguardando')))
      ) : element('p', {class: 'barber-panel-empty'}, 'Ninguém aguardando'));
  }

  async function load() {
    const day = todayLocal();
    const query = new URLSearchParams({from: day, to: shiftDate(day, 1)});
    const [snapshot, waiting] = await Promise.all([api(`${base}?${query}`, {signal}), api(`${base}/queue`, {signal})]);
    if (signal?.aborted) return;
    model = snapshot;
    queue = waiting;
    status.textContent = `Atualizado às ${clock.format(new Date())}`;
    status.classList.remove('error');
    draw();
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
    void load().catch(() => {
      status.textContent = `Sem conexão. Última atualização mantida; tentando de novo.`;
      status.classList.add('error');
    });
  }, REFRESH_MS);
  const ticker = setInterval(draw, 15000);
  signal?.addEventListener('abort', () => {
    clearInterval(refresher);
    clearInterval(ticker);
    void wakeLock?.release().catch(() => {});
    if (document.fullscreenElement === board) void document.exitFullscreen();
  });
}
