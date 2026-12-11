// Clientes da barbearia: faltas por telefone, alerta pelo limite e bloqueio manual do administrador.
import {api, ApiError, resource} from '../client.js';
import {actionForm, button, element, inputField, muted, notice, panel, runAction, statusMessage, UserMessage} from '../ui.js';

const when = new Intl.DateTimeFormat('pt-BR', {timeZone: 'America/Sao_Paulo', day: '2-digit', month: '2-digit', year: 'numeric'});

export function formatPhone(phone) {
  const digits = String(phone ?? '');
  const local = digits.startsWith('55') && (digits.length === 12 || digits.length === 13) ? digits.slice(2) : '';
  if (!local) return digits ? `+${digits}` : '';
  const number = local.slice(2);
  return `(${local.slice(0, 2)}) ${number.slice(0, number.length - 4)}-${number.slice(-4)}`;
}

/** Mesmo formato da API: só dígitos, com 55 quando vier só DDD + número. Vazio se inválido. */
export function normalizePhone(value) {
  let digits = String(value ?? '').replace(/\D/g, '');
  if ((digits.length === 10 || digits.length === 11) && !digits.startsWith('55')) digits = `55${digits}`;
  return digits.length >= 10 && digits.length <= 15 && !digits.startsWith('0') ? digits : '';
}

function table(caption, head, rows) {
  return element('div', {class: 'report-scroll'}, element('table', {class: 'report-table'},
    element('caption', {}, caption),
    element('thead', {}, element('tr', {}, head.map((name) => element('th', {scope: 'col'}, name)))),
    element('tbody', {}, rows.map(([name, ...cells]) => element('tr', {},
      element('th', {scope: 'row'}, name), cells.map((cell) => element('td', {}, cell)))))));
}

export async function renderClients(target, {base, signal, onChange}) {
  const feedback = statusMessage();
  let report;

  async function call(path, options, message) {
    try {
      await api(`${base}${path}`, {...options, signal});
    } catch (error) {
      if (error instanceof ApiError && error.status === 422) throw new UserMessage('Confira o telefone: informe com DDD.');
      throw error;
    }
    feedback.className = 'status-message success';
    feedback.textContent = message;
    await refresh();
    onChange?.();
  }

  const block = (client) => {
    const reason = window.prompt(`Bloquear ${client.name ?? formatPhone(client.phone)}? Motivo (opcional):`,
      client.no_show ? `${client.no_show} falta${client.no_show > 1 ? 's' : ''}` : '');
    if (reason === null) return null;
    return call(`/clients/${resource(client.phone)}/block`, {method: 'PUT', body: {reason: reason.slice(0, 200)}},
      'Cliente bloqueado. No WhatsApp, ele passa a ser atendido pela equipe.');
  };
  const unblock = (client) => (window.confirm(`Desbloquear ${client.name ?? formatPhone(client.phone)}?`)
    ? call(`/clients/${resource(client.phone)}/block`, {method: 'DELETE'}, 'Cliente desbloqueado.') : null);

  function actionButton(label, secondary, action) {
    const control = button(label, secondary);
    const status = statusMessage();
    control.addEventListener('click', runAction(control, status, action));
    return element('span', {class: 'inline-action'}, control, status);
  }

  function draw() {
    const limit = report.no_show_limit;
    const alerts = report.clients.filter((client) => client.over_limit);
    const name = (client) => client.name ?? 'Sem nome';
    const state = (client) => (client.blocked
      ? `Bloqueado${client.reason ? ` · ${client.reason}` : ''}`
      : client.over_limit ? `Passou do limite (${client.no_show} faltas)` : 'Liberado');

    const alertPanel = alerts.length
      ? panel(`Clientes com ${limit} faltas ou mais`, notice(`${alerts.length} cliente${alerts.length > 1 ? 's chegaram' : ' chegou'} ao limite de faltas. Avalie o bloqueio.`, true),
        table('Clientes no limite de faltas', ['Cliente', 'Telefone', 'Faltas', 'Atendimentos', ''],
          alerts.map((client) => [name(client), formatPhone(client.phone), String(client.no_show), String(client.appointments),
            actionButton('Bloquear', false, () => block(client))])))
      : panel('Faltas', muted(`Nenhum cliente liberado chegou a ${limit} faltas.`));

    const policy = actionForm([inputField('Alertar a partir de quantas faltas', 'no_show_limit',
      {type: 'number', min: 1, max: 20, value: limit, required: true},
      'O alerta aparece aqui e no nome da aba. O bloqueio é sempre decisão do administrador.')],
    'Salvar limite', (data) => call('/clients/policy', {method: 'PUT', body: {no_show_limit: Number(data.get('no_show_limit'))}},
      'Limite de faltas salvo.'));

    const manual = actionForm([element('div', {class: 'form-grid'},
      inputField('Telefone', 'phone', {type: 'tel', maxlength: 20, required: true, autocomplete: 'off'}, 'Com DDD, por exemplo (11) 98888-7777.'),
      inputField('Motivo (opcional)', 'reason', {maxlength: 200}))],
    'Bloquear telefone', (data) => {
      const phone = normalizePhone(data.get('phone'));
      if (!phone) throw new UserMessage('Informe o telefone com DDD.');
      return call(`/clients/${resource(phone)}/block`, {method: 'PUT', body: {reason: String(data.get('reason') ?? '')}},
        'Telefone bloqueado.');
    });

    const rows = report.clients.map((client) => [name(client), formatPhone(client.phone), String(client.appointments),
      String(client.completed), String(client.no_show), String(client.cancelled),
      client.last_at ? when.format(new Date(client.last_at)) : '—', state(client),
      client.blocked ? actionButton('Desbloquear', true, () => unblock(client)) : actionButton('Bloquear', true, () => block(client))]);

    target.replaceChildren(
      feedback,
      alertPanel,
      panel('Clientes', muted('Os clientes são reconhecidos pelo telefone: o do WhatsApp nos agendamentos feitos pelo atendente e o informado nos agendamentos manuais. '
        + 'Cliente bloqueado que mandar mensagem no WhatsApp é passado para a equipe, sem o atendente automático.'),
      rows.length ? table('Clientes por telefone', ['Cliente', 'Telefone', 'Atendimentos', 'Concluídos', 'Faltas', 'Cancelados', 'Último horário', 'Situação', ''], rows)
        : muted('Ainda não há atendimentos com telefone. Informe o telefone ao agendar para contar as faltas.'),
      report.truncated ? notice('A lista mostra os 500 primeiros clientes.') : null),
      panel('Limite de faltas', policy),
      panel('Bloquear outro telefone', muted('Para quem ainda não tem atendimento registrado com telefone.'), manual),
    );
  }

  async function refresh() {
    report = await api(`${base}/clients`, {signal});
    if (!signal?.aborted) draw();
  }

  await refresh();
}
