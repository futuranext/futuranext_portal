// Fase 4 do Clinic Manager: conexão do WhatsApp (tela padrão da plataforma, com canal próprio da
// clínica), preferências do atendente automático e atendimentos (conversas).
import {api, ApiError, resource} from '../../client.js';
import {actionForm, button, checkField, element, field, inputField, notice, panel, runAction, statusMessage, UserMessage} from '../../ui.js';
import {badge, dateLabel, formatPhone, hour, humanTag, requestId, table} from './common.js';

const authorLabel = {cliente: 'Cliente', bot: 'Atendente automático', equipe: 'Equipe'};

function botPanel(base, overview, canEdit, signal, refresh) {
  const current = overview.settings;
  const warnings = [];
  if (!overview.ai_configured) warnings.push(notice('O atendente automático ainda não foi ativado pela FuturaNext. As mensagens chegam em Atendimentos para a equipe responder.'));
  if (!overview.channel_active) warnings.push(notice('Conecte o WhatsApp abaixo para o atendente começar a responder.'));
  const summary = element('p', {class: 'muted'}, current.enabled ? 'Atendente ligado: responde dúvidas, mostra horários, agenda, remarca e cancela, sempre pedindo a confirmação do cliente. Nunca orienta sobre saúde: nesses casos passa para a equipe.'
    : 'Atendente desligado: todas as mensagens ficam para a equipe responder em Atendimentos.');
  if (!canEdit) return panel('Atendente automático', ...warnings, summary);
  return panel('Atendente automático', ...warnings, summary, actionForm([
    checkField('Atendente ligado', 'enabled', current.enabled),
    checkField('Enviar lembrete antes do atendimento (pede confirmação)', 'reminders', current.reminders),
    inputField('Lembrete quantas horas antes', 'reminder_hours', {type: 'number', min: 2, max: 72, value: current.reminder_hours}),
    checkField('Convidar clientes sem retorno (só quem autorizou contato pelo WhatsApp)', 'rescue', current.rescue),
    inputField('Convidar depois de quantos dias sem atendimento', 'rescue_days', {type: 'number', min: 30, max: 365, value: current.rescue_days}),
    inputField('Saudação (enviada no início de cada conversa)', 'greeting', {maxlength: 500, value: current.greeting, placeholder: 'Ex.: Olá, {cliente.nome}! Aqui é a Clínica Bela, como podemos ajudar?'}),
    field('Informações para o atendente (opcional)', element('textarea', {name: 'knowledge', maxlength: 4000, rows: 5,
      placeholder: 'Endereço, estacionamento, formas de pagamento, política de atraso… Não escreva dados de clientes nem orientações de saúde.'}, current.knowledge)),
  ], 'Salvar atendente', async (data) => {
    await api(`${base}/whatsapp/bot`, {method: 'PUT', signal, body: {
      enabled: data.get('enabled') === 'on', reminders: data.get('reminders') === 'on', reminder_hours: Number(data.get('reminder_hours')),
      rescue: data.get('rescue') === 'on', rescue_days: Number(data.get('rescue_days')),
      greeting: String(data.get('greeting') ?? '').trim(), knowledge: String(data.get('knowledge') ?? '').trim()}});
    await refresh();
    return 'Atendente salvo.';
  }));
}

export async function whatsappView(base, tenant, canEdit, signal) {
  const holder = element('div', {class: 'stack'});
  const bot = element('div', {class: 'stack'});
  const connection = element('div', {class: 'stack'});
  const refresh = async () => {
    const overview = await api(`${base}/whatsapp/bot`, {signal});
    if (!signal?.aborted) bot.replaceChildren(botPanel(base, overview, canEdit, signal, refresh));
  };
  await refresh();
  holder.append(bot, connection);
  const {renderWhatsApp} = await import('../whatsapp.js');
  await renderWhatsApp(connection, {tenant, signal, integrated: {path: `${base}/whatsapp`, name: 'Clinic Manager'}});
  return holder;
}

export async function attendanceView(base, signal) {
  const holder = element('div', {class: 'stack'});
  const detail = element('div', {class: 'stack'});
  const list = element('div', {class: 'stack'});

  async function open(phone) {
    const data = await api(`${base}/whatsapp/conversations/${resource(phone)}`, {signal});
    if (signal?.aborted) return;
    const {conversation} = data;
    const status = statusMessage();
    const mode = button(conversation.mode === 'human' ? 'Devolver ao atendente automático' : 'Assumir a conversa', conversation.mode !== 'human');
    mode.addEventListener('click', runAction(mode, status, async () => {
      await api(`${base}/whatsapp/conversations/${resource(phone)}/mode`, {method: 'POST', signal,
        body: {mode: conversation.mode === 'human' ? 'bot' : 'human'}});
      await Promise.all([open(phone), load()]);
      return null;
    }));
    const messages = element('ol', {class: 'clinic-chat'}, data.messages.map((item) => element('li', {class: `clinic-chat-${item.author}`},
      element('p', {class: 'muted'}, `${authorLabel[item.author]} · ${dateLabel(item.created_at)} ${hour(item.created_at)}`),
      element('p', {}, item.body))));
    const form = actionForm([field('Responder pelo WhatsApp', element('textarea', {name: 'text', required: true, maxlength: 2000, rows: 3}),
      'Ao responder, você assume a conversa e o atendente automático para de responder este cliente.')], 'Enviar', async (values, target) => {
      try {
        await api(`${base}/whatsapp/conversations/${resource(phone)}/messages`, {method: 'POST', signal, timeoutMs: 30000,
          body: {text: String(values.get('text')).trim(), request_id: requestId()}});
      } catch (error) {
        if (error instanceof ApiError && error.status === 409) throw new UserMessage('Não foi possível enviar: confira se o WhatsApp está conectado e se o cliente não pediu para sair.');
        throw error;
      }
      target.reset();
      await Promise.all([open(phone), load()]);
      return 'Mensagem enviada.';
    });
    detail.replaceChildren(panel(`${conversation.name || formatPhone(conversation.phone)}`,
      conversation.mode === 'human' && !conversation.opted_out
        ? element('p', {class: 'clinic-human'}, humanTag(conversation.mode_reason),
          element('span', {}, conversation.mode_reason ? ` Motivo: ${conversation.mode_reason}. O atendente automático não responde até alguém devolver a conversa.` : ' O atendente automático não responde até alguém devolver a conversa.'))
        : null,
      element('p', {class: 'muted'}, `${formatPhone(conversation.phone)}${conversation.client_id ? ' · cliente cadastrado' : ' · sem cadastro'}`),
      conversation.opted_out ? notice('Este cliente pediu para não receber mensagens automáticas (SAIR).') : null,
      element('div', {class: 'form-actions'}, mode), status, messages, conversation.opted_out ? null : form));
  }

  async function load() {
    const items = await api(`${base}/whatsapp/conversations`, {signal});
    if (signal?.aborted) return;
    list.replaceChildren(panel('Atendimentos pelo WhatsApp',
      element('p', {class: 'muted'}, 'Conversas com a equipe no comando aparecem primeiro. O atendente automático não responde nelas.'),
      table(['Cliente', 'Última mensagem', 'Quando', 'Situação', ''], items.map((item) => {
        const show = button('Abrir', true);
        show.addEventListener('click', () => void open(item.phone));
        const state = item.opted_out ? badge('Saiu', 'off') : item.mode === 'human'
          ? element('span', {class: 'clinic-human'}, humanTag(item.mode_reason), item.mode_reason ? element('small', {class: 'muted'}, item.mode_reason) : null)
          : badge('Atendente automático', 'ok');
        return [element('strong', {}, item.name || formatPhone(item.phone)), (item.last_message || '').slice(0, 80),
          item.last_activity_at ? `${dateLabel(item.last_activity_at)} ${hour(item.last_activity_at)}` : '—', state, show];
      }), 'Nenhuma conversa ainda.')));
  }

  await load();
  holder.append(list, detail);
  return holder;
}
