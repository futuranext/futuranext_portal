// Chat de ajuda do portal: botão fixo que abre uma janela lateral. A IA responde só com o
// manual do usuário. O histórico fica apenas nesta aba do navegador (sessionStorage).
import {api} from './client.js';
import {element} from './ui.js';

const STORAGE = 'futuranext-help-chat';
const MAX_TURNS = 20;
const MAX_CHARS = 1200;
const GREETING = 'Olá! Sou a ajuda do portal da FuturaNext. Pergunte como usar uma tela ou ferramenta, '
  + 'por exemplo: "Como marco um atendimento como concluído?"';

function load() {
  try {
    const saved = JSON.parse(sessionStorage.getItem(STORAGE) || '[]');
    return Array.isArray(saved) ? saved.filter((item) => item && ['user', 'assistant'].includes(item.role)
      && typeof item.content === 'string') : [];
  } catch {
    return [];
  }
}

function save(history) {
  try {
    sessionStorage.setItem(STORAGE, JSON.stringify(history));
  } catch { /* sem armazenamento: a conversa vale só enquanto a janela estiver aberta */ }
}

export function mountHelpChat() {
  if (document.getElementById('help-chat')) return;
  let history = load();
  let busy = false;

  const opener = element('button', {type: 'button', class: 'help-chat-open', 'aria-haspopup': 'dialog'}, 'Ajuda');
  const messages = element('div', {class: 'help-chat-messages', role: 'log', 'aria-live': 'polite'});
  const input = element('textarea', {rows: 2, maxlength: MAX_CHARS, placeholder: 'Escreva sua dúvida sobre o portal',
    'aria-label': 'Sua dúvida'});
  const send = element('button', {type: 'submit', class: 'button'}, 'Enviar');
  const status = element('p', {class: 'help-chat-status', role: 'status'});
  const restart = element('button', {type: 'button', class: 'button secondary'}, 'Recomeçar');
  const close = element('button', {type: 'button', class: 'button secondary', 'aria-label': 'Fechar a ajuda'}, 'Fechar');
  const form = element('form', {class: 'help-chat-form'}, input, send);
  const dialog = element('dialog', {id: 'help-chat', class: 'help-chat', 'aria-labelledby': 'help-chat-title'},
    element('div', {class: 'help-chat-panel'},
      element('header', {class: 'help-chat-top'},
        element('div', {},
          element('h2', {id: 'help-chat-title'}, 'Ajuda do portal'),
          element('p', {}, 'Respostas com base no manual do usuário. A IA pode errar: em caso de dúvida, '
            + 'fale com suporte@futuranext.com.br.'),
        ),
        element('div', {class: 'help-chat-actions'}, restart, close),
      ),
      messages, form, status,
    ),
  );

  function bubble(role, text) {
    return element('div', {class: `help-chat-message ${role}`},
      element('span', {class: 'help-chat-role'}, role === 'user' ? 'Você' : 'Ajuda'),
      element('div', {class: 'help-chat-bubble'}, text));
  }

  function draw() {
    messages.replaceChildren(bubble('assistant', GREETING), ...history.map((item) => bubble(item.role, item.content)));
    if (busy) messages.append(element('div', {class: 'help-chat-message assistant typing'},
      element('div', {class: 'help-chat-bubble'}, 'Procurando no manual…')));
    messages.scrollTop = messages.scrollHeight;
    send.disabled = busy;
    input.disabled = busy;
  }

  async function ask(text) {
    busy = true;
    status.textContent = '';
    history = [...history, {role: 'user', content: text}].slice(-MAX_TURNS);
    save(history);
    draw();
    try {
      const answer = await api('/help/chat', {method: 'POST', timeoutMs: 45000,
        body: {messages: history, page: (location.pathname + location.hash).slice(0, 160)}});
      history = [...history, {role: 'assistant', content: answer.reply}].slice(-MAX_TURNS);
      // O histórico precisa começar por uma pergunta.
      while (history.length && history[0].role !== 'user') history.shift();
      save(history);
      status.textContent = answer.remaining <= 5 ? `Você ainda pode fazer ${answer.remaining} pergunta(s) hoje.` : '';
    } catch (error) {
      history = history.slice(0, -1);
      save(history);
      input.value = text;
      status.textContent = error?.status === 429
        ? 'Você chegou ao limite de 30 perguntas por dia. Volte amanhã ou escreva para suporte@futuranext.com.br.'
        : error?.status === 503
          ? 'A ajuda está indisponível agora. Tente de novo em instantes ou escreva para suporte@futuranext.com.br.'
          : error?.message || 'A ajuda não respondeu agora. Tente de novo.';
    } finally {
      busy = false;
      draw();
      input.focus();
    }
  }

  form.addEventListener('submit', (event) => {
    event.preventDefault();
    const text = input.value.trim().slice(0, MAX_CHARS);
    if (!text || busy) return;
    input.value = '';
    ask(text);
  });
  input.addEventListener('keydown', (event) => {
    if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault();
      form.requestSubmit();
    }
  });
  restart.addEventListener('click', () => {
    if (busy) return;
    history = [];
    save(history);
    status.textContent = '';
    draw();
    input.focus();
  });
  close.addEventListener('click', () => dialog.close());
  dialog.addEventListener('click', (event) => {
    if (event.target === dialog) dialog.close();  // clique fora do painel
  });
  dialog.addEventListener('close', () => opener.focus());
  opener.addEventListener('click', () => {
    draw();
    dialog.showModal();
    input.focus();
  });

  document.body.append(opener, dialog);
}
