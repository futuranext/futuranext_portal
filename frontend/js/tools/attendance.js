import {api, ApiError, resource} from '../client.js';
import {
  button, dateTime, definitionList, element, muted, panel, runAction, statusMessage, UserMessage,
} from '../ui.js';

// Tela "Atendimentos" do Barber Manager: conversas do WhatsApp com o assistente de IA.
// A equipe acompanha, assume a conversa (o bot para de responder aquele cliente), responde
// pelo WhatsApp da empresa e devolve ao bot quando terminar.

const REFRESH_MS = 15000;
const authors = {cliente: 'Cliente', bot: 'Assistente', equipe: 'Equipe'};

function formatPhone(phone) {
  const match = /^55(\d{2})(\d{4,5})(\d{4})$/.exec(phone);
  return match ? `+55 (${match[1]}) ${match[2]}-${match[3]}` : `+${phone}`;
}

function contactName(item) {
  return item.name ? `${item.name} · ${formatPhone(item.phone)}` : formatPhone(item.phone);
}

function requestId() {
  return crypto.randomUUID();
}

function friendly(error, fallback) {
  if (error instanceof ApiError && error.status === 409) {
    return new UserMessage('Não foi possível enviar: o cliente pediu para não receber mensagens ou o WhatsApp está desconectado.');
  }
  if (error instanceof ApiError && error.status === 503) {
    return new UserMessage('O WhatsApp não respondeu agora. Tente novamente em instantes.');
  }
  return error instanceof UserMessage ? error : new UserMessage(fallback);
}

export async function renderAttendance(target, {tenant, signal}) {
  const path = `/tenants/${resource(tenant.id)}/tools/barbearia/attendance`;
  let overview = await api(path, {signal});
  if (signal.aborted) return;
  let selected = null;
  let detail = null;
  let timer;
  let draft = '';
  const feedback = statusMessage();
  signal.addEventListener('abort', () => clearTimeout(timer));

  async function refresh({automatic = false} = {}) {
    clearTimeout(timer);
    // Atualização automática não redesenha enquanto alguém digita uma resposta.
    const typing = document.activeElement?.tagName === 'TEXTAREA' && target.contains(document.activeElement);
    if (automatic && typing) {
      schedule();
      return;
    }
    try {
      overview = await api(path, {signal});
      if (selected) detail = await api(`${path}/conversations/${selected}`, {signal});
      if (!signal.aborted) draw();
    } catch (error) {
      if (signal.aborted) return;
      feedback.className = 'status-message error';
      feedback.textContent = error instanceof UserMessage ? error.message : 'Não foi possível atualizar os atendimentos.';
    }
    schedule();
  }

  function schedule() {
    clearTimeout(timer);
    if (!signal.aborted) timer = setTimeout(() => refresh({automatic: true}), REFRESH_MS);
  }

  function statusPanel() {
    const situation = !overview.channel_active
      ? 'Aguardando conexão do WhatsApp (aba WhatsApp).'
      : !overview.ai_configured
        ? 'Assistente ainda não ativado pela FuturaNext. As mensagens ficam guardadas aqui.'
        : overview.enabled ? 'Respondendo automaticamente.' : 'Pausado: ninguém recebe resposta automática.';
    const items = [definitionList([
      ['Assistente', situation],
      ['Aguardando a equipe', String(overview.waiting_human)],
    ])];
    const status = statusMessage();
    const actions = element('div', {class: 'form-actions'});
    if (overview.can_manage) {
      const toggle = button(overview.enabled ? 'Pausar assistente' : 'Ativar assistente', overview.enabled);
      toggle.addEventListener('click', runAction(toggle, status, async () => {
        await api(`${path}/settings`, {method: 'PUT', body: {enabled: !overview.enabled}, signal});
        await refresh();
        return overview.enabled ? 'Assistente ativado.' : 'Assistente pausado.';
      }));
      actions.append(toggle);
    }
    const reload = button('Atualizar', true);
    reload.addEventListener('click', runAction(reload, status, async () => {
      await refresh();
      return null;
    }));
    actions.append(reload);
    items.push(actions, status, muted(
      'Quando o cliente pede uma pessoa (ou a equipe responde por aqui), o assistente para de responder '
      + 'aquele cliente até alguém clicar em "Devolver ao assistente".'));
    return panel('Assistente do WhatsApp', ...items);
  }

  function listPanel() {
    if (!overview.conversations.length) {
      return panel('Conversas', muted('Nenhuma conversa ainda. As mensagens recebidas no WhatsApp da barbearia aparecem aqui.'));
    }
    const list = element('ul', {class: 'record-list'}, overview.conversations.map((item) => {
      const open = button(contactName(item), item.phone !== selected);
      open.setAttribute('aria-pressed', String(item.phone === selected));
      open.addEventListener('click', runAction(open, feedback, async () => {
        if (selected !== item.phone) draft = '';
        selected = item.phone;
        detail = await api(`${path}/conversations/${item.phone}`, {signal});
        if (!signal.aborted) draw();
        return null;
      }));
      const badge = item.mode === 'human' ? 'Com a equipe' : 'Com o assistente';
      const preview = item.last_message ? `${authors[item.last_author] ?? ''}: ${item.last_message.slice(0, 90)}` : '';
      const when = item.last_activity_at ? dateTime(item.last_activity_at) : '';
      return element('li', {class: 'record'}, open,
        muted([badge, when, preview].filter(Boolean).join(' · ')));
    }));
    return panel('Conversas', list);
  }

  function conversationPanel() {
    if (!detail) return null;
    const {conversation} = detail;
    const status = statusMessage();
    const human = conversation.mode === 'human';
    const switcher = button(human ? 'Devolver ao assistente' : 'Assumir conversa', !human);
    switcher.addEventListener('click', runAction(switcher, status, async () => {
      detail = await api(`${path}/conversations/${conversation.phone}/mode`,
        {method: 'POST', body: {mode: human ? 'bot' : 'human'}, signal});
      await refresh();
      return human ? 'O assistente volta a responder este cliente.' : 'Conversa assumida pela equipe.';
    }));

    const history = element('ol', {class: 'chat-log', 'aria-label': 'Mensagens'}, detail.messages.map((message) => (
      element('li', {class: `chat-message ${message.author}`},
        element('small', {}, `${authors[message.author]} · ${dateTime(message.created_at)}`),
        element('p', {}, message.body))
    )));

    const box = element('textarea', {name: 'text', rows: 3, maxlength: 2000, required: true,
      'aria-label': 'Mensagem para o cliente'});
    box.value = draft;
    box.addEventListener('input', () => { draft = box.value; });
    const send = button('Enviar pelo WhatsApp');
    send.type = 'submit';
    const form = element('form', {class: 'stack compact'}, box, element('div', {class: 'form-actions'}, send));
    let pendingId = requestId();
    form.addEventListener('submit', (event) => {
      event.preventDefault();
      void runAction(send, status, async () => {
        const text = box.value.trim();
        if (!text) throw new UserMessage('Escreva a mensagem.');
        try {
          detail = await api(`${path}/conversations/${conversation.phone}/messages`,
            {method: 'POST', body: {text, request_id: pendingId}, signal, timeoutMs: 30000});
        } catch (error) {
          throw friendly(error, 'Não foi possível enviar a mensagem.');
        }
        pendingId = requestId();
        draft = '';
        box.value = '';
        await refresh();
        return 'Mensagem enviada.';
      })();
    });

    const bookings = detail.bookings.length
      ? element('ul', {}, detail.bookings.map((item) => element('li', {},
        `${item.day} às ${item.time} · ${item.professional} · ${item.services.join(', ')} · ${item.amount}`)))
      : muted('Nenhum agendamento futuro feito por este WhatsApp.');

    return panel(contactName(conversation),
      definitionList([
        ['Atendimento', human ? `Com a equipe${conversation.mode_reason ? ` (${conversation.mode_reason})` : ''}` : 'Com o assistente'],
      ]),
      element('div', {class: 'form-actions'}, switcher), status,
      element('h3', {}, 'Próximos agendamentos'), bookings,
      element('h3', {}, 'Mensagens'), history,
      element('h3', {}, 'Responder'),
      muted('Ao responder por aqui, a conversa passa para a equipe e o assistente deixa de responder este cliente.'),
      form);
  }

  function draw() {
    target.replaceChildren(statusPanel(), feedback,
      element('div', {class: 'split-panels'}, listPanel(), conversationPanel()));
    const log = target.querySelector('.chat-log');
    if (log) log.scrollTop = log.scrollHeight;
  }

  draw();
  schedule();
}

