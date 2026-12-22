// Clinic Manager: tela principal da ferramenta `clinica`. Independente do Barber Manager
// (não usa tools/agenda.js nem as rotas /agenda).
import {api, ApiError, resource} from '../../client.js';
import {button, element, focusHeading, notice, statusMessage, UserMessage} from '../../ui.js';
import {agendaView} from './agenda.js';
import {contactView, proceduresView, settingsView, structureView, teamView} from './catalog.js';
import {clientsView, openClientDialog} from './clients.js';
import {budgetsView, templatesPanel} from './records.js';
import {communicationsPanel, financeView, openSaleDialog, salesView, stockView} from './finance.js';
import {attendanceView, whatsappView} from './whatsapp.js';
import {importView} from './import.js';
import {campaignsView, clubView, duplicatesView, fiscalView, giftCardsView, loyaltyView, relationshipView} from './growth.js';
import {agendaRange, humanConversations, today} from './common.js';

export async function renderClinicManager(target, {tenant, signal, canEdit}) {
  const base = `/tenants/${resource(tenant.id)}/clinic`;
  const view = {day: today(), mode: 'day', professional: '', hideCancelled: true};
  const rangeFor = (day) => agendaRange(day, view.mode);
  let model = await api(`${base}?${new URLSearchParams(rangeFor(view.day))}`, {signal});
  if (signal?.aborted) return;

  // O link do e-mail de aceite do WhatsApp volta para esta tela com #aceite=...; #whatsapp vem da
  // ferramenta WhatsApp avulsa, que não aparece para quem tem o Clinic Manager.
  let selected = location.hash.startsWith('#aceite=') || location.hash === '#whatsapp' ? 'whatsapp' : 'agenda';
  const content = element('div', {class: 'stack'});
  const feedback = statusMessage();
  // Navegação em dois níveis: grupos no alto e as seções do grupo logo abaixo.
  const groups = [
    ['Agenda', [['agenda', 'Agenda']]],
    ['Clientes', [['clients', 'Clientes'], ['budgets', 'Orçamentos'], ['relationship', 'Relacionamento'], ...(canEdit ? [['duplicates', 'Cadastros repetidos']] : [])]],
    ['Caixa e estoque', [['sales', 'Comandas e caixa'], ['stock', 'Estoque'], ...(canEdit ? [['finance', 'Financeiro']] : [])]],
    ['Marketing', [['club', 'Clube de assinatura'], ['gifts', 'Vale-presente'],
      ...(canEdit ? [['campaigns', 'Campanhas'], ['loyalty', 'Fidelidade (cashback)']] : [])]],
    ['WhatsApp', [['attendance', 'Conversas'], ['whatsapp', 'Conexão e atendente']]],
    ['Cadastros', [['procedures', 'Procedimentos'], ['team', 'Equipe e expediente'], ['structure', 'Salas e equipamentos']]],
    ['Configurações', [['settings', 'Configurações'], ...(canEdit ? [['fiscal', 'Nota fiscal'], ['import', 'Importar dados']] : [])]],
  ];
  const groupOf = new Map(groups.flatMap(([name, items]) => items.map(([key]) => [key, name])));
  const remembered = new Map(groups.map(([name, items]) => [name, items[0][0]]));
  const navigation = element('nav', {class: 'clinic-nav', 'aria-label': 'Seções do Clinic Manager'});
  const primary = element('div', {class: 'clinic-nav-groups'});
  const secondary = element('div', {class: 'clinic-nav-sections'});
  navigation.append(primary, secondary);
  const go = (key) => {
    selected = key;
    remembered.set(groupOf.get(key), key);
    feedback.textContent = '';
    void draw().then(() => focusHeading(content));
  };
  const groupButtons = new Map(groups.map(([name]) => {
    const control = element('button', {type: 'button', class: 'clinic-nav-group'}, name);
    control.addEventListener('click', () => go(remembered.get(name)));
    primary.append(control);
    return [name, control];
  }));
  // Quantas conversas do WhatsApp estão com a equipe: aparece no grupo WhatsApp e em Conversas.
  let waiting = 0;
  const counter = () => element('span', {class: 'clinic-nav-count', title: 'Conversas em atendimento humano'}, String(waiting));
  const refreshWaiting = async () => {
    const items = await humanConversations(base, signal);
    if (signal?.aborted) return;
    waiting = items.length;
    drawNavigation();
  };
  function drawNavigation() {
    const current = groupOf.get(selected);
    for (const [name, control] of groupButtons) {
      control.setAttribute('aria-current', name === current ? 'true' : 'false');
      control.replaceChildren(name, ...(name === 'WhatsApp' && waiting ? [counter()] : []));
    }
    const items = groups.find(([name]) => name === current)[1];
    secondary.hidden = items.length < 2;
    secondary.replaceChildren(...items.map(([key, label]) => {
      const control = element('button', {type: 'button', class: 'clinic-nav-section', 'aria-current': key === selected ? 'page' : 'false'},
        label, ...(key === 'attendance' && waiting ? [counter()] : []));
      control.addEventListener('click', () => go(key));
      return control;
    }));
  }

  async function load(day = view.day) {
    const next = await api(`${base}?${new URLSearchParams(rangeFor(day))}`, {signal});
    if (signal?.aborted) return;
    model = next;
    view.day = day;
    await draw();
  }

  // Envia uma alteração, mostra o resultado e recarrega os dados (salvo {stay: true}).
  async function save(path, options, message, conflict, {stay = false} = {}) {
    let result;
    try {
      result = await api(`${base}${path}`, {...options, signal});
    } catch (error) {
      const known = typeof conflict === 'string' ? {409: conflict} : conflict;
      if (known && error instanceof ApiError && known[error.status]) throw new UserMessage(known[error.status]);
      throw error;
    }
    if (signal?.aborted) return result;
    feedback.className = 'status-message success';
    feedback.textContent = message ?? '';
    if (!stay) await load(view.day);
    return result;
  }

  // Ficha completa do cliente (pacotes, saldo, histórico…) em janela, sem sair da agenda.
  view.openClient = (clientId) => void openClientDialog(base, clientId, {signal, save, model, canEdit});

  // Comanda do atendimento em janela, sem sair da agenda; ao fechar, a agenda recarrega (situação atualizada).
  view.openSale = (appointmentId) => void openSaleDialog(base, appointmentId, {model, signal, onClose: () => void load(view.day)});

  // Mensagem de confirmação do atendimento pelo WhatsApp (texto pronto, editável); a equipe confirma à mão.
  view.confirmation = {
    draft: (appointmentId) => api(`${base}/whatsapp/appointments/${resource(appointmentId)}/confirmation`, {signal, detail: true}),
    send: (appointmentId, text, request_id) => api(`${base}/whatsapp/appointments/${resource(appointmentId)}/confirmation`,
      {method: 'POST', body: {text, request_id}, signal, detail: true, timeoutMs: 30000}),
  };

  async function draw() {
    drawNavigation();
    void refreshWaiting();
    const redraw = () => void draw();
    let body;
    if (selected === 'agenda') body = agendaView(base, model, view, signal, save, redraw, load);
    else if (selected === 'clients') body = await clientsView(base, signal, save, model, canEdit);
    else if (selected === 'budgets') body = await budgetsView(base, model, signal);
    else if (selected === 'sales') body = await salesView(base, model, view, signal);
    else if (selected === 'stock') body = await stockView(base, model, canEdit, signal);
    else if (selected === 'finance') body = await financeView(base, signal);
    else if (selected === 'attendance') body = await attendanceView(base, signal);
    else if (selected === 'whatsapp') body = await whatsappView(base, tenant, canEdit, signal);
    else if (selected === 'procedures') body = proceduresView(model, canEdit, save);
    else if (selected === 'team') body = teamView(model, canEdit, save, canEdit ? await api(`${base}/members`, {signal}).catch(() => []) : []);
    else if (selected === 'structure') body = structureView(model, canEdit, save);
    else if (selected === 'import') body = await importView(base, signal);
    else if (selected === 'relationship') body = await relationshipView(base, signal);
    else if (selected === 'duplicates') body = await duplicatesView(base, signal);
    else if (selected === 'club') body = await clubView(base, model, canEdit, signal);
    else if (selected === 'gifts') body = await giftCardsView(base, canEdit, signal);
    else if (selected === 'campaigns') body = await campaignsView(base, model, signal);
    else if (selected === 'loyalty') body = await loyaltyView(base, signal);
    else if (selected === 'fiscal') body = await fiscalView(base, tenant.id, signal, canEdit);
    else body = element('div', {class: 'stack'}, settingsView(model, canEdit, save), contactView(model, canEdit, save), canEdit ? await templatesPanel(base, signal) : null,
      canEdit ? await communicationsPanel(base, signal) : null);
    if (signal?.aborted) return;
    content.replaceChildren(body);
  }

  // Tela cheia (TV, totem ou tablet), como no painel do Barber Manager: a ferramenta inteira fica na tela,
  // com relógio, a agenda se atualiza sozinha a cada minuto e a tela não apaga (quando o navegador permite).
  const fullscreen = button('Tela cheia', true);
  fullscreen.classList.add('clinic-fullscreen-toggle');
  const clock = element('p', {class: 'clinic-clock', 'aria-hidden': 'true'});
  const clockFormat = new Intl.DateTimeFormat('pt-BR', {timeZone: 'America/Sao_Paulo', hour: '2-digit', minute: '2-digit', hourCycle: 'h23'});
  const shell = element('div', {class: 'stack clinic-manager', 'data-clinic-assistant': tenant.id},
    element('header', {class: 'clinic-heading'},
      element('div', {class: 'clinic-heading-text'}, element('h1', {}, 'Clinic Manager'),
        element('p', {class: 'muted'}, canEdit ? 'Agenda, clientes, procedimentos, equipe e estrutura da clínica.'
          : 'Agenda e clientes da clínica. Cadastros e configurações são alterados pelo administrador.')),
      clock, fullscreen),
    navigation, feedback, content);
  target.replaceChildren(shell);
  // iPhone (Safari e Chrome no iOS) não permite tela cheia de uma página: no lugar, a ferramenta cobre a
  // tela inteira do navegador (classe clinic-kiosk). Vale o mesmo se o navegador recusar o pedido.
  let pseudo = false;
  const nativeActive = () => (document.fullscreenElement ?? document.webkitFullscreenElement) === shell;
  const isActive = () => pseudo || nativeActive();
  const setPseudo = (on) => {
    pseudo = on;
    shell.classList.toggle('clinic-kiosk', on);
    document.documentElement.classList.toggle('clinic-kiosk-open', on);
    onModeChange();
  };
  fullscreen.addEventListener('click', async () => {
    if (pseudo) { setPseudo(false); return; }
    if (nativeActive()) { void (document.exitFullscreen ?? document.webkitExitFullscreen)?.call(document); return; }
    const request = shell.requestFullscreen ?? shell.webkitRequestFullscreen;
    try {
      if (!request) throw new Error('sem suporte');
      await request.call(shell);
      if (!nativeActive()) setTimeout(() => { if (!nativeActive()) setPseudo(true); }, 300);
    } catch {
      setPseudo(true);
    }
  });
  let refresher = null;
  let ticker = null;
  let wakeLock = null;
  const tick = () => { clock.textContent = clockFormat.format(new Date()); };
  const keepAwake = async () => {
    try {
      if (isActive() && !document.hidden && navigator.wakeLock && !wakeLock) {
        wakeLock = await navigator.wakeLock.request('screen');
        wakeLock.addEventListener('release', () => { wakeLock = null; });
      }
    } catch {
      wakeLock = null;
    }
  };
  const stopKiosk = () => {
    clearInterval(refresher);
    clearInterval(ticker);
    refresher = ticker = null;
    void wakeLock?.release().catch(() => {});
    wakeLock = null;
  };
  function onModeChange() {
    const active = isActive();
    fullscreen.textContent = active ? 'Sair da tela cheia' : 'Tela cheia';
    stopKiosk();
    if (!active) return;
    tick();
    ticker = setInterval(tick, 15000);
    void keepAwake();
    // Atualiza a agenda, exceto com detalhes abertos ou alguém preenchendo um campo.
    refresher = setInterval(() => {
      const typing = shell.contains(document.activeElement) && document.activeElement.matches('input, select, textarea');
      if (selected === 'agenda' && !document.hidden && !shell.querySelector('.clinic-drawer') && !typing) {
        void load(view.day).catch(() => {});
      }
    }, 60000);
  }
  document.addEventListener('fullscreenchange', onModeChange, {signal});
  document.addEventListener('webkitfullscreenchange', onModeChange, {signal});
  document.addEventListener('visibilitychange', () => void keepAwake(), {signal});
  signal?.addEventListener('abort', () => {
    stopKiosk();
    document.documentElement.classList.remove('clinic-kiosk-open');
    if (nativeActive()) void (document.exitFullscreen ?? document.webkitExitFullscreen)?.call(document);
  });
  await draw();
  if (!model.procedures.length && canEdit) {
    content.prepend(notice('Primeiros passos: cadastre os profissionais e o expediente (Equipe e expediente), depois os procedimentos.'));
  }
}
