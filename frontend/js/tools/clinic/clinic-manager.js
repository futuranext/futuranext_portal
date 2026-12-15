// Clinic Manager: tela principal da ferramenta `clinica`. Independente do Barber Manager
// (não usa tools/agenda.js nem as rotas /agenda).
import {api, ApiError, resource} from '../../client.js';
import {button, element, focusHeading, notice, statusMessage, UserMessage} from '../../ui.js';
import {agendaView} from './agenda.js';
import {proceduresView, settingsView, structureView, teamView} from './catalog.js';
import {clientsView} from './clients.js';
import {budgetsView, templatesPanel} from './records.js';
import {communicationsPanel, financeView, salesView, stockView} from './finance.js';
import {attendanceView, whatsappView} from './whatsapp.js';
import {importView} from './import.js';
import {shiftDate, today} from './common.js';

export async function renderClinicManager(target, {tenant, signal, canEdit}) {
  const base = `/tenants/${resource(tenant.id)}/clinic`;
  const view = {day: today(), professional: '', hideCancelled: true};
  const rangeFor = (day) => ({from: shiftDate(day, -3), to: shiftDate(day, 11)});
  let model = await api(`${base}?${new URLSearchParams(rangeFor(view.day))}`, {signal});
  if (signal?.aborted) return;

  // O link do e-mail de aceite do WhatsApp volta para esta tela com #aceite=...
  let selected = location.hash.startsWith('#aceite=') ? 'whatsapp' : 'agenda';
  const content = element('div', {class: 'stack'});
  const feedback = statusMessage();
  const tabs = [['agenda', 'Agenda'], ['attendance', 'Atendimentos'], ['sales', 'Comandas e caixa'], ['clients', 'Clientes'], ['budgets', 'Orçamentos'], ['stock', 'Estoque'],
    ...(canEdit ? [['finance', 'Financeiro']] : []), ['procedures', 'Procedimentos'], ['team', 'Equipe e expediente'],
    ['structure', 'Salas e equipamentos'], ['whatsapp', 'WhatsApp'], ['settings', 'Configurações'],
    ...(canEdit ? [['import', 'Importar dados']] : [])];
  const navigation = element('nav', {class: 'form-actions clinic-tabs', 'aria-label': 'Seções do Clinic Manager'});
  const controls = new Map(tabs.map(([key, label]) => {
    const tab = button(label, true);
    tab.addEventListener('click', () => {
      selected = key;
      feedback.textContent = '';
      void draw().then(() => focusHeading(content));
    });
    navigation.append(tab);
    return [key, tab];
  }));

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

  view.openSale = (appointmentId) => {
    view.saleForAppointment = appointmentId;
    selected = 'sales';
    feedback.textContent = '';
    void draw().then(() => focusHeading(content));
  };

  async function draw() {
    for (const [key, control] of controls) control.setAttribute('aria-current', key === selected ? 'page' : 'false');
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
    else body = element('div', {class: 'stack'}, settingsView(model, canEdit, save), canEdit ? await templatesPanel(base, signal) : null,
      canEdit ? await communicationsPanel(base, signal) : null);
    if (signal?.aborted) return;
    content.replaceChildren(body);
  }

  target.replaceChildren(element('div', {class: 'stack clinic-manager', 'data-clinic-assistant': tenant.id},
    element('header', {class: 'clinic-heading'}, element('h1', {}, 'Clinic Manager'),
      element('p', {class: 'muted'}, canEdit ? 'Agenda, clientes, procedimentos, equipe e estrutura da clínica.'
        : 'Agenda e clientes da clínica. Cadastros e configurações são alterados pelo administrador.')),
    navigation, feedback, content));
  await draw();
  if (!model.procedures.length && canEdit) {
    content.prepend(notice('Primeiros passos: cadastre os profissionais e o expediente (Equipe e expediente), depois os procedimentos.'));
  }
}
