// Chat de ajuda do portal: botão fixo que abre uma janela lateral.
// * "Tirar dúvida": a IA responde com o manual (no Clinic Manager, o manual e a chave da clínica).
// * "Cadastrar ou agendar" (só administradores no Barber Manager e no Clinic Manager): o pedido vai por
//   texto, áudio gravado ou imagem; a IA prepara formulários e nada é gravado até clicar em "Confirmar".
// O histórico de texto fica só nesta aba do navegador (sessionStorage). Áudio e imagem não são guardados.
import {api} from './client.js';
import {element} from './ui.js';

const STORAGE = 'futuranext-help-chat';
const CLINIC = {
  storage: 'futuranext-clinic-assistant', title: 'Assistente do Clinic Manager', typing: 'Pensando…',
  note: 'Respostas com base no manual do Clinic Manager. Não use para dados de saúde de clientes. A IA pode errar.',
  greeting: 'Olá! Sou o assistente do Clinic Manager. Pergunte como usar a agenda, comandas, estoque, '
    + 'WhatsApp ou outra tela, por exemplo: "Como vendo um pacote de sessões?"',
};
const GENERAL = {
  storage: STORAGE, title: 'Ajuda do portal', typing: 'Procurando no manual…',
  note: 'Respostas com base no manual do usuário. A IA pode errar: em caso de dúvida, fale com suporte@futuranext.com.br.',
  greeting: null,
};
const ACTIONS = {
  title: 'Cadastrar ou agendar', typing: 'Preparando…',
  note: 'Escreva, grave um áudio ou envie uma foto. Nada é gravado antes de você conferir e clicar em "Confirmar".',
};
const ACTION_GREETING = {
  barbearia: 'Diga o que cadastrar ou agendar. Exemplos: "Cadastra o barbeiro Carlos com 40% de comissão", '
    + '"Serviço barba, 30 minutos, 35 reais", "Agenda o Pedro amanhã às 15h para corte com o Carlos", '
    + '"Cancela o horário do Pedro". Você também pode mandar a foto da tabela de preços.',
  clinica: 'Diga o que cadastrar ou agendar. Exemplos: "Cadastra a cliente Ana Souza, celular 11 98888-7777", '
    + '"Procedimento drenagem, 50 minutos, 150 reais", "Agenda a Ana sexta às 10h com a Dra. Bia", '
    + '"Cancela o horário da Ana". Não envie fotos de anamnese, prontuário ou do corpo do cliente.',
};
const MAX_TURNS = 20;
const MAX_CHARS = 1200;
const MAX_RECORDING_MS = 120000;
const AUDIO_MARK = '🎤 ';
const IMAGE_MARK = '🖼 ';
const GREETING = 'Olá! Sou a ajuda do portal da FuturaNext. Pergunte como usar uma tela ou ferramenta, '
  + 'por exemplo: "Como marco um atendimento como concluído?"';

function toolContext() {
  const node = document.querySelector('[data-assistant-tool]');
  return node ? {tool: node.dataset.assistantTool, tenant: node.dataset.assistantTenant} : null;
}

function questionMode() {
  const clinic = document.querySelector('[data-clinic-assistant]');
  if (clinic) return {...CLINIC, kind: 'question', path: `/tenants/${encodeURIComponent(clinic.dataset.clinicAssistant)}/clinic/assistant`, tool: 'clinica'};
  return {...GENERAL, kind: 'question', path: '/help/chat', tool: toolContext()?.tool || new URLSearchParams(location.search).get('ferramenta') || ''};
}

function actionMode(context) {
  const base = `/tenants/${encodeURIComponent(context.tenant)}/assistant/${context.tool}`;
  return {...ACTIONS, kind: 'action', base, path: `${base}/interpret`, tool: context.tool,
    storage: `futuranext-assistant-actions:${context.tool}:${context.tenant}`, greeting: ACTION_GREETING[context.tool]};
}

function load(key = STORAGE) {
  try {
    const saved = JSON.parse(sessionStorage.getItem(key) || '[]');
    return Array.isArray(saved) ? saved.filter((item) => item && ['user', 'assistant'].includes(item.role)
      && typeof item.content === 'string') : [];
  } catch {
    return [];
  }
}

function save(history, key = STORAGE) {
  try {
    sessionStorage.setItem(key, JSON.stringify(history));
  } catch { /* sem armazenamento: a conversa vale só enquanto a janela estiver aberta */ }
}

function svgIcon(paths, className) {
  const ns = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(ns, 'svg');
  for (const [name, value] of Object.entries({viewBox: '0 0 24 24', width: '24', height: '24', fill: 'none',
    stroke: 'currentColor', 'stroke-width': '2', 'stroke-linecap': 'round', 'stroke-linejoin': 'round',
    'aria-hidden': 'true', focusable: 'false', class: className})) svg.setAttribute(name, value);
  for (const d of paths) {
    const path = document.createElementNS(ns, 'path');
    path.setAttribute('d', d);
    svg.append(path);
  }
  return svg;
}

// Ícone de balão de conversa com ponto de interrogação (decorativo: o botão tem rótulo próprio).
const helpIcon = () => svgIcon(['M21 11.5a8.4 8.4 0 0 1-9 8.4 8.6 8.6 0 0 1-3.8-.9L3 20.5l1.5-4.6A8.4 8.4 0 1 1 21 11.5z',
  'M9.6 9.2a2.5 2.5 0 0 1 4.8.8c0 1.7-2.4 2.2-2.4 3.6', 'M12 16.6h.01'], 'help-chat-icon');
const micIcon = () => svgIcon(['M12 3a3 3 0 0 0-3 3v6a3 3 0 0 0 6 0V6a3 3 0 0 0-3-3z', 'M19 11a7 7 0 0 1-14 0', 'M12 18v3'], 'help-chat-tool-icon');
const imageIcon = () => svgIcon(['M4 5h16v14H4z', 'M4 16l5-5 4 4 3-3 4 4', 'M15.5 9.5h.01'], 'help-chat-tool-icon');

function toBase64(blob) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(',', 2)[1] || '');
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(blob);
  });
}

// Fotos de celular passam de 5 MB: reduz para até 1600 px em JPEG antes de enviar.
async function shrinkImage(file) {
  if (!['image/jpeg', 'image/png', 'image/webp'].includes(file.type)) throw new Error('Envie a imagem em JPG, PNG ou WEBP.');
  const bitmap = await createImageBitmap(file);
  const scale = Math.min(1, 1600 / Math.max(bitmap.width, bitmap.height));
  if (scale === 1 && file.size <= 3 * 1024 * 1024) return file;
  const canvas = document.createElement('canvas');
  canvas.width = Math.round(bitmap.width * scale);
  canvas.height = Math.round(bitmap.height * scale);
  canvas.getContext('2d').drawImage(bitmap, 0, 0, canvas.width, canvas.height);
  return new Promise((resolve) => canvas.toBlob((blob) => resolve(blob), 'image/jpeg', 0.85));
}

function proposalCard(proposal, mode) {
  const status = element('p', {class: 'help-chat-proposal-status', role: 'status'});
  const controls = proposal.fields.map((item) => {
    const id = `p-${proposal.id}-${item.name}`;
    let control;
    if (item.type === 'select') {
      control = element('select', {id, name: item.name},
        (item.options || []).map(([value, label]) => element('option', {value}, label)));
      control.value = String(item.value ?? '');
    } else {
      const type = {number: 'number', date: 'date', time: 'time', tel: 'tel', email: 'email'}[item.type] || 'text';
      control = element('input', {id, name: item.name, type, value: String(item.value ?? ''),
        ...(item.type === 'money' ? {inputmode: 'decimal', placeholder: '0,00'} : {}),
        ...(item.type === 'number' ? {min: 0, step: 'any'} : {})});
    }
    if (item.required) control.required = true;
    if (proposal.draft?.[item.name] !== undefined) control.value = proposal.draft[item.name];
    control.addEventListener('input', () => { proposal.draft = {...proposal.draft, [item.name]: control.value}; });
    return element('label', {class: 'help-chat-field', for: id},
      element('span', {}, item.label + (item.required ? ' *' : '')), control);
  });
  const confirm = element('button', {type: 'submit', class: 'button'}, 'Confirmar');
  const discard = element('button', {type: 'button', class: 'button secondary'}, 'Descartar');
  const form = element('form', {class: 'help-chat-proposal'},
    element('strong', {class: 'help-chat-proposal-title'}, proposal.title), ...controls,
    element('div', {class: 'help-chat-proposal-actions'}, confirm, discard), status);
  const finish = (text, done) => {
    status.textContent = text;
    status.classList.toggle('error', !done);
    if (done) {
      form.classList.add(proposal.done === 'discarded' ? 'discarded' : 'done');
      for (const node of form.querySelectorAll('input, select, button')) node.disabled = true;
    }
  };
  if (proposal.done) finish(proposal.result, true);
  discard.addEventListener('click', () => {
    proposal.done = 'discarded';
    proposal.result = 'Descartado.';
    finish(proposal.result, true);
  });
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    if (!form.reportValidity()) return;
    confirm.disabled = true;
    status.textContent = 'Gravando…';
    status.classList.remove('error');
    const data = Object.fromEntries(proposal.fields.map((item) => [item.name, form.elements[item.name].value.trim()]));
    try {
      const result = await api(`${mode.base}/confirm`, {method: 'POST', timeoutMs: 30000,
        body: {proposal_id: proposal.id, action: proposal.action, data}});
      if (result.ok) {
        proposal.done = 'saved';
        proposal.result = `✓ ${result.message}`;
        finish(proposal.result, true);
      } else {
        finish(result.message || 'Não foi possível gravar. Confira os campos.', false);
        confirm.disabled = false;
      }
    } catch (error) {
      finish(error?.status === 403 ? 'Somente administradores podem fazer cadastros.' : error?.message || 'Não foi possível gravar agora.', false);
      confirm.disabled = false;
    }
  });
  return form;
}

// Histórico enviado ao assistente de cadastros: transcrições viram texto; marcas de imagem saem.
function actionTurns(history) {
  return history.flatMap((item) => {
    for (const mark of [IMAGE_MARK, AUDIO_MARK]) {
      if (item.role === 'user' && item.content.startsWith(mark)) {
        const text = item.content.slice(mark.length);
        return ['Áudio enviado', 'Imagem enviada'].includes(text) ? [] : [{role: 'user', content: text}];
      }
    }
    return [{role: item.role, content: item.content.slice(0, 1500)}];
  }).filter((item) => item.content);
}

export function mountHelpChat() {
  if (document.getElementById('help-chat')) return;
  let mode = questionMode();
  let history = load(mode.storage);
  let busy = false;
  let access = null; // {key, available}: modo de cadastro para a ferramenta aberta
  let attachment = null; // {kind: 'audio'|'image', mime, blob, label}
  let recorder = null;
  const cards = new Map(); // índice da resposta → propostas (só em memória, não no sessionStorage)

  const opener = element('button', {type: 'button', class: 'help-chat-open', 'aria-haspopup': 'dialog',
    'aria-label': 'Abrir a ajuda do portal', title: 'Ajuda do portal'},
  helpIcon(), element('span', {class: 'help-chat-open-label'}, 'Ajuda'));
  const messages = element('div', {class: 'help-chat-messages', role: 'log', 'aria-live': 'polite'});
  const input = element('textarea', {rows: 2, maxlength: MAX_CHARS, placeholder: 'Escreva sua dúvida sobre o portal',
    'aria-label': 'Sua mensagem'});
  const send = element('button', {type: 'submit', class: 'button'}, 'Enviar');
  const status = element('p', {class: 'help-chat-status', role: 'status'});
  const restart = element('button', {type: 'button', class: 'button secondary'}, 'Recomeçar');
  const close = element('button', {type: 'button', class: 'button secondary', 'aria-label': 'Fechar a ajuda'}, 'Fechar');
  const askTab = element('button', {type: 'button', class: 'help-chat-mode', 'aria-pressed': 'true'}, 'Tirar dúvida');
  const actTab = element('button', {type: 'button', class: 'help-chat-mode', 'aria-pressed': 'false'}, 'Cadastrar ou agendar');
  const modes = element('div', {class: 'help-chat-modes', role: 'group', 'aria-label': 'Tipo de pedido'}, askTab, actTab);
  modes.hidden = true;
  const record = element('button', {type: 'button', class: 'help-chat-tool', title: 'Gravar áudio', 'aria-label': 'Gravar áudio'}, micIcon());
  const picker = element('input', {type: 'file', accept: 'image/jpeg,image/png,image/webp,audio/*'});
  picker.hidden = true;
  const attach = element('button', {type: 'button', class: 'help-chat-tool', title: 'Enviar imagem ou áudio',
    'aria-label': 'Enviar imagem ou arquivo de áudio'}, imageIcon());
  const tools = element('div', {class: 'help-chat-tools'}, record, attach, picker);
  tools.hidden = true;
  const chip = element('div', {class: 'help-chat-attachment'});
  chip.hidden = true;
  const form = element('form', {class: 'help-chat-form'}, tools, input, send);
  const dialog = element('dialog', {id: 'help-chat', class: 'help-chat', 'aria-labelledby': 'help-chat-title'},
    element('div', {class: 'help-chat-panel'},
      element('header', {class: 'help-chat-top'},
        element('div', {},
          element('h2', {id: 'help-chat-title'}, helpIcon(), element('span', {class: 'help-chat-title-text'}, 'Ajuda do portal')),
          element('p', {class: 'help-chat-note'}, GENERAL.note),
        ),
        element('div', {class: 'help-chat-actions'}, restart, close),
      ),
      modes, messages, chip, form, status,
    ),
  );

  function bubble(role, content) {
    return element('div', {class: `help-chat-message ${role}`},
      element('span', {class: 'help-chat-role'}, role === 'user' ? 'Você' : 'Ajuda'),
      element('div', {class: 'help-chat-bubble'}, content));
  }

  function draw() {
    const items = history.map((item, index) => {
      const node = bubble(item.role, item.content);
      for (const proposal of cards.get(index) ?? []) node.append(proposalCard(proposal, mode));
      return node;
    });
    messages.replaceChildren(bubble('assistant', mode.greeting ?? GREETING), ...items);
    if (busy) messages.append(element('div', {class: 'help-chat-message assistant typing'},
      element('div', {class: 'help-chat-bubble'}, mode.typing)));
    messages.scrollTop = messages.scrollHeight;
    send.disabled = busy;
    input.disabled = busy;
    record.disabled = busy;
    attach.disabled = busy || Boolean(recorder);
  }

  function setMode(next) {
    stopRecording(true);
    clearAttachment();
    mode = next;
    history = load(mode.storage);
    cards.clear();
    const acting = mode.kind === 'action';
    askTab.setAttribute('aria-pressed', String(!acting));
    actTab.setAttribute('aria-pressed', String(acting));
    tools.hidden = !acting;
    input.placeholder = acting ? 'Ex.: cadastra o serviço corte, 30 min, 40 reais' : 'Escreva sua dúvida sobre o portal';
    dialog.querySelector('.help-chat-title-text').textContent = mode.title;
    dialog.querySelector('.help-chat-note').textContent = mode.note;
    status.textContent = '';
    draw();
  }

  function clearAttachment() {
    attachment = null;
    chip.hidden = true;
    chip.replaceChildren();
  }

  function showAttachment(next) {
    attachment = next;
    const remove = element('button', {type: 'button', class: 'button secondary'}, 'Remover');
    remove.addEventListener('click', clearAttachment);
    chip.replaceChildren(element('span', {}, next.label), remove);
    chip.hidden = false;
  }

  function stopRecording(discard = false) {
    if (!recorder) return;
    recorder.discard = discard;
    if (recorder.state !== 'inactive') recorder.stop();
  }

  async function startRecording() {
    if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === 'undefined') {
      status.textContent = 'Este navegador não grava áudio. Envie um arquivo de áudio pelo botão de imagem.';
      return;
    }
    let stream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({audio: true});
    } catch {
      status.textContent = 'Permita o uso do microfone no navegador para gravar.';
      return;
    }
    const chunks = [];
    const started = Date.now();
    const current = new MediaRecorder(stream);
    recorder = current;
    current.addEventListener('dataavailable', (event) => event.data.size && chunks.push(event.data));
    const timer = setInterval(() => {
      const seconds = Math.floor((Date.now() - started) / 1000);
      status.textContent = `Gravando… ${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')} (toque no microfone para parar e enviar)`;
      if (Date.now() - started > MAX_RECORDING_MS) stopRecording();
    }, 500);
    current.addEventListener('stop', () => {
      clearInterval(timer);
      for (const track of stream.getTracks()) track.stop();
      const mime = (current.mimeType || 'audio/webm').split(';')[0];
      recorder = null;
      record.classList.remove('recording');
      record.setAttribute('aria-label', 'Gravar áudio');
      record.title = 'Gravar áudio';
      status.textContent = '';
      draw();
      if (!current.discard && chunks.length) {
        const seconds = Math.round((Date.now() - started) / 1000);
        showAttachment({kind: 'audio', mime, blob: new Blob(chunks, {type: mime}), label: `Áudio gravado (${seconds} s)`});
        form.requestSubmit();
      }
    });
    current.start();
    record.classList.add('recording');
    record.setAttribute('aria-label', 'Parar a gravação e enviar');
    record.title = 'Parar e enviar';
    draw();
    record.disabled = false;
  }

  async function ask(text) {
    busy = true;
    status.textContent = '';
    const sending = attachment;
    const acting = mode.kind === 'action';
    const shown = text || (sending?.kind === 'audio' ? `${AUDIO_MARK}Áudio enviado` : `${IMAGE_MARK}Imagem enviada`);
    const before = history;
    history = [...history, {role: 'user', content: sending && text ? `${sending.kind === 'image' ? IMAGE_MARK : AUDIO_MARK}${text}` : shown}];
    clearAttachment();
    draw();
    try {
      let answer;
      if (acting) {
        const turns = actionTurns(before);
        if (text) turns.push({role: 'user', content: text});
        const body = {messages: turns.slice(-MAX_TURNS)};
        if (sending) body[sending.kind] = {mime: sending.mime, data: await toBase64(sending.blob)};
        answer = await api(mode.path, {method: 'POST', timeoutMs: 90000, body});
        if (answer.transcript) history[history.length - 1] = {role: 'user', content: `${AUDIO_MARK}${answer.transcript}`};
      } else {
        const body = {messages: history.slice(-MAX_TURNS), page: (location.pathname + location.hash).slice(0, 160)};
        if (mode.tool && mode.path === '/help/chat') body.tool = mode.tool;
        answer = await api(mode.path, {method: 'POST', timeoutMs: 45000, body});
      }
      history = [...history, {role: 'assistant', content: answer.reply}];
      if (answer.proposals?.length) cards.set(history.length - 1, answer.proposals);
      // Mantém as últimas mensagens; o histórico precisa começar por uma pergunta.
      let drop = Math.max(0, history.length - MAX_TURNS);
      while (drop < history.length && history[drop].role !== 'user') drop += 1;
      if (drop) {
        history = history.slice(drop);
        const moved = [...cards].map(([index, value]) => [index - drop, value]).filter(([index]) => index >= 0);
        cards.clear();
        for (const [index, value] of moved) cards.set(index, value);
      }
      save(history, mode.storage);
      status.textContent = answer.remaining <= 5 ? `Você ainda pode fazer ${answer.remaining} pedido(s) hoje.` : '';
    } catch (error) {
      history = before;
      save(history, mode.storage);
      input.value = text;
      if (sending) showAttachment(sending);
      status.textContent = error?.status === 429
        ? 'O limite de pedidos de hoje foi atingido. Volte amanhã ou escreva para suporte@futuranext.com.br.'
        : error?.status === 413 ? 'Arquivo grande demais. Envie um áudio mais curto ou uma imagem menor.'
          : error?.status === 415 ? 'Formato não aceito. Use JPG, PNG ou WEBP, ou áudio MP3, M4A, OGG ou WAV.'
            : error?.status === 403 ? 'Somente administradores da empresa podem cadastrar pelo chat.'
              : error?.status === 503
                ? 'O assistente está indisponível agora. Tente de novo em instantes ou escreva para suporte@futuranext.com.br.'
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
    if ((!text && !attachment) || busy) return;
    input.value = '';
    ask(text);
  });
  input.addEventListener('keydown', (event) => {
    if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault();
      form.requestSubmit();
    }
  });
  record.addEventListener('click', () => (recorder ? stopRecording() : startRecording()));
  attach.addEventListener('click', () => picker.click());
  picker.addEventListener('change', async () => {
    const file = picker.files?.[0];
    picker.value = '';
    if (!file) return;
    try {
      if (file.type.startsWith('audio/')) {
        if (file.size > 8 * 1024 * 1024) throw new Error('Áudio grande demais (máximo 8 MB).');
        showAttachment({kind: 'audio', mime: file.type, blob: file, label: `Áudio: ${file.name}`});
      } else {
        const blob = await shrinkImage(file);
        showAttachment({kind: 'image', mime: blob.type || file.type, blob, label: `Imagem: ${file.name}`});
      }
      status.textContent = 'Se quiser, escreva o que fazer com o arquivo e clique em Enviar.';
      input.focus();
    } catch (error) {
      status.textContent = error?.message || 'Não foi possível ler o arquivo.';
    }
  });
  askTab.addEventListener('click', () => mode.kind !== 'question' && setMode(questionMode()));
  actTab.addEventListener('click', () => {
    const context = toolContext();
    if (context && mode.kind !== 'action') setMode(actionMode(context));
  });
  restart.addEventListener('click', () => {
    if (busy) return;
    history = [];
    cards.clear();
    save(history, mode.storage);
    clearAttachment();
    status.textContent = '';
    draw();
    input.focus();
  });
  close.addEventListener('click', () => dialog.close());
  dialog.addEventListener('click', (event) => {
    if (event.target === dialog) dialog.close();  // clique fora do painel
  });
  dialog.addEventListener('close', () => {
    stopRecording(true);
    opener.focus();
  });
  opener.addEventListener('click', async () => {
    const context = toolContext();
    // A tela pode ter mudado desde a última abertura: escolhe o modo certo para ela.
    let next = mode;
    if (mode.kind === 'action') {
      if (!context || actionMode(context).storage !== mode.storage) next = questionMode();
    } else {
      const question = questionMode();
      if (question.storage !== mode.storage || question.path !== mode.path || question.tool !== mode.tool) next = question;
    }
    if (next !== mode || !opener.dataset.ready) setMode(next);
    opener.dataset.ready = '1';
    dialog.showModal();
    input.focus();
    const key = context ? `${context.tool}:${context.tenant}` : '';
    if (!context) {
      modes.hidden = true;
      return;
    }
    if (access?.key !== key) {
      access = {key, available: false};
      try {
        const answer = await api(`/tenants/${encodeURIComponent(context.tenant)}/assistant/${context.tool}`);
        access = {key, available: Boolean(answer.available && answer.admin)};
      } catch { /* sem o modo de cadastro */ }
    }
    modes.hidden = !access.available;
  });

  document.body.append(opener, dialog);
}
