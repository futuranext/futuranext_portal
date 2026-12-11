// Editor do fluxo de conversação do bot (Barber Manager). Usado no perfil da empresa
// (Administração → Empresas) e na própria ferramenta pelo administrador do cliente.
import {api} from './client.js';
import {
  actionForm, button, checkField, element, field, inputField, muted, notice, runAction,
  select, statusMessage, UserMessage,
} from './ui.js';

export const BOT_TOOLS = [
  ['identificar_cliente', 'Identificar cliente'],
  ['consultar_historico_cliente', 'Histórico do cliente'],
  ['consultar_servicos_ativos', 'Serviços ativos'],
  ['consultar_produtos_ativos', 'Produtos ativos'],
  ['consultar_precos', 'Preços'],
  ['consultar_barbeiros_ativos', 'Barbeiros ativos'],
  ['consultar_barbeiros_habilitados', 'Barbeiros habilitados'],
  ['consultar_disponibilidade', 'Disponibilidade'],
  ['calcular_duracao_atendimento', 'Calcular duração'],
  ['calcular_valor_atendimento', 'Calcular valor'],
  ['consultar_estoque', 'Estoque'],
  ['recomendar_servicos_adicionais', 'Recomendar serviços'],
  ['recomendar_produtos', 'Recomendar produtos'],
  ['reservar_horario_temporariamente', 'Reserva temporária'],
  ['confirmar_agendamento', 'Confirmar agendamento'],
  ['consultar_agendamentos', 'Consultar agendamentos'],
  ['reagendar_atendimento', 'Remarcar'],
  ['cancelar_agendamento', 'Cancelar agendamento'],
  ['liberar_reserva', 'Liberar reserva'],
  ['adicionar_lista_espera', 'Lista de espera'],
  ['transferir_atendimento_humano', 'Transferir para a equipe'],
];

const VARIABLES = '{{empresa.nome}}, {{cliente.nome}}, {{assistente.nome}}, {{atendimento.servicos}}, '
  + '{{atendimento.data}}, {{atendimento.horario}}, {{atendimento.profissional}}, {{atendimento.valor}}, '
  + '{{atendimento.duracao}}, {{atendimento.resumo}}, {{horarios.opcoes}}, {{reserva.minutos}}, '
  + '{{oferta.descricao}}, {{oferta.valor}}, {{oferta.duracao}}';

const RULE_NUMBERS = [
  ['reserva_temporaria_minutos', 'Reserva temporária (minutos)', 1, 30],
  ['opcoes_de_horario_por_resposta', 'Horários oferecidos por resposta', 1, 6],
  ['max_ofertas_por_atendimento', 'Máximo de ofertas por atendimento', 0, 3],
  ['dias_entre_ofertas_repetidas', 'Dias antes de repetir a mesma oferta', 0, 365],
  ['falhas_antes_de_transferir', 'Falhas de entendimento antes de transferir', 1, 5],
  ['lembrete_minutos_antes', 'Lembrete: minutos antes do horário', 15, 1440],
  ['resgate_apos_minutos', 'Resgate: minutos sem resposta após o resumo', 10, 720],
  ['retomada_apos_minutos', 'Retomada: minutos sem resposta a uma pergunta do assistente', 5, 720],
];
const RULE_FLAGS = [
  ['oferecer_servicos_adicionais', 'Oferecer serviços adicionais'],
  ['oferecer_produtos', 'Oferecer produtos'],
  ['aceitar_audio', 'Entender mensagens de áudio'],
  ['lembrete_ativo', 'Enviar lembrete antes do horário (agendamentos feitos pelo WhatsApp)'],
  ['resgate_ativo', 'Enviar uma mensagem de resgate a quem não confirmou o agendamento'],
  ['retomada_ativa', 'Chamar uma vez quem parou de responder no meio do atendimento'],
];
const RULE_TEXTS = [
  ['horario_atendimento_humano', 'Horário de atendimento humano'],
  ['politica_cancelamento', 'Política de cancelamento'],
  ['observacoes', 'Observações para o assistente'],
];
const MESSAGES = [
  ['transferencia', 'Transferência para a equipe'],
  ['fora_do_horario', 'Fora do horário'],
  ['sem_horario', 'Sem horário disponível'],
  ['reserva_expirada', 'Reserva expirada'],
  ['recusa_oferta', 'Cliente recusou a oferta'],
  ['nao_entendi', 'Não entendeu a mensagem'],
  ['ia_indisponivel', 'IA indisponível'],
  ['lembrete', 'Lembrete antes do horário'],
  ['resgate', 'Resgate de agendamento não confirmado'],
  ['retomada', 'Retomada de atendimento parado'],
];

const textarea = (name, value, rows = 3, maxlength = 1000) => element('textarea', {name, rows, maxlength}, value ?? '');
const lines = (value) => String(value ?? '').split('\n').map((line) => line.trim()).filter(Boolean);
const disclosure = (title, ...content) => element('details', {class: 'edit-disclosure'}, element('summary', {}, title), ...content);
const stamp = new Intl.DateTimeFormat('pt-BR', {dateStyle: 'short', timeStyle: 'short', timeZone: 'America/Sao_Paulo'});

function origin(state) {
  if (state.is_template) return 'Este é o fluxo modelo: empresas novas recebem uma cópia dele no primeiro acesso.';
  if (state.from_template) return 'Fluxo copiado do modelo e editável só para esta empresa.';
  return 'Fluxo próprio desta empresa.';
}

function checkboxes(name, options, selected) {
  const chosen = new Set(selected);
  return element('div', {class: 'check-grid'}, options.map(([value, label]) => (
    element('label', {class: 'check'}, element('input', {type: 'checkbox', name, value, checked: chosen.has(value)}), label)
  )));
}

function faqText(items) {
  return items.map(({pergunta, resposta}) => `${pergunta} :: ${resposta}`).join('\n');
}

function parseFaq(value) {
  return lines(value).map((line) => {
    const [pergunta, ...rest] = line.split('::');
    const resposta = rest.join('::').trim();
    if (!pergunta.trim() || !resposta) throw new UserMessage('Escreva cada pergunta frequente como "Pergunta :: Resposta".');
    return {pergunta: pergunta.trim(), resposta};
  });
}

// Lê os campos do formulário sobre uma cópia do fluxo, preservando o que a tela não mostra.
function collect(flow, data) {
  const next = structuredClone(flow);
  for (const key of ['nome', 'tom', 'personalidade', 'emojis', 'boas_vindas']) next.assistente[key] = data.get(`assistente.${key}`);
  for (const [key] of RULE_NUMBERS) next.regras[key] = Number(data.get(`regras.${key}`));
  for (const [key] of RULE_FLAGS) next.regras[key] = data.has(`regras.${key}`);
  for (const [key] of RULE_TEXTS) next.regras[key] = data.get(`regras.${key}`);
  next.etapa_inicial = data.get('etapa_inicial');
  next.etapas = next.etapas.map((step) => ({
    ...step,
    titulo: data.get(`etapa.${step.id}.titulo`),
    objetivo: data.get(`etapa.${step.id}.objetivo`),
    mensagem: data.get(`etapa.${step.id}.mensagem`),
    ferramentas: data.getAll(`etapa.${step.id}.ferramentas`),
    proximas: data.getAll(`etapa.${step.id}.proximas`),
    exige_confirmacao: data.has(`etapa.${step.id}.exige_confirmacao`),
  }));
  next.intencoes = next.intencoes.map((intent) => ({
    ...intent,
    descricao: data.get(`intencao.${intent.id}.descricao`),
    exemplos: lines(data.get(`intencao.${intent.id}.exemplos`)),
    etapa: data.get(`intencao.${intent.id}.etapa`),
  }));
  for (const [key] of MESSAGES) next.mensagens[key] = data.get(`mensagens.${key}`);
  next.transferencia_humana.gatilhos = lines(data.get('gatilhos'));
  next.faq = parseFaq(data.get('faq'));
  next.base_conhecimento = data.get('base_conhecimento');
  return next;
}

function stepEditor(step, stepIds, canEdit) {
  const others = stepIds.filter((id) => id !== step.id).map((id) => [id, id]);
  return disclosure(`${step.titulo} · ${step.id}`,
    element('div', {class: 'form-grid'}, inputField('Título', `etapa.${step.id}.titulo`, {value: step.titulo, required: true, maxlength: 80})),
    field('Objetivo (instrução para o assistente)', textarea(`etapa.${step.id}.objetivo`, step.objetivo)),
    field('Mensagem modelo', textarea(`etapa.${step.id}.mensagem`, step.mensagem), 'Deixe vazio quando o assistente deve responder com as próprias palavras.'),
    element('fieldset', {disabled: !canEdit}, element('legend', {}, 'Ferramentas que esta etapa pode usar'),
      checkboxes(`etapa.${step.id}.ferramentas`, BOT_TOOLS, step.ferramentas)),
    element('fieldset', {disabled: !canEdit}, element('legend', {}, 'Próximas etapas possíveis'),
      checkboxes(`etapa.${step.id}.proximas`, others, step.proximas)),
    checkField('Exigir "sim" explícito do cliente antes de executar', `etapa.${step.id}.exige_confirmacao`, step.exige_confirmacao),
  );
}

function intentEditor(intent, stepOptions) {
  return disclosure(`${intent.descricao} · ${intent.id}`,
    element('div', {class: 'form-grid'},
      inputField('Descrição', `intencao.${intent.id}.descricao`, {value: intent.descricao, required: true, maxlength: 120}),
      field('Etapa de destino', select(stepOptions, {name: `intencao.${intent.id}.etapa`, required: true}, intent.etapa)),
    ),
    field('Exemplos de mensagens (um por linha)', textarea(`intencao.${intent.id}.exemplos`, intent.exemplos.join('\n'), 4)),
  );
}

function visualForm(state, canEdit, save) {
  const {flow} = state;
  const stepIds = flow.etapas.map((step) => step.id);
  const stepOptions = flow.etapas.map((step) => [step.id, `${step.titulo} (${step.id})`]);
  const {assistente: assistant, regras: rules} = flow;
  const content = [
    disclosure('Assistente',
      element('div', {class: 'form-grid'},
        inputField('Nome do assistente', 'assistente.nome', {value: assistant.nome, required: true, maxlength: 120}),
        field('Uso de emojis', select([['nenhum', 'Nenhum'], ['moderado', 'Moderado'], ['frequente', 'Frequente']], {name: 'assistente.emojis'}, assistant.emojis)),
      ),
      field('Tom de voz', textarea('assistente.tom', assistant.tom, 2)),
      field('Personalidade', textarea('assistente.personalidade', assistant.personalidade, 2)),
      field('Mensagem de boas-vindas', textarea('assistente.boas_vindas', assistant.boas_vindas)),
    ),
    disclosure('Regras do atendimento',
      element('div', {class: 'form-grid'}, RULE_NUMBERS.map(([key, label, min, max]) => inputField(label, `regras.${key}`, {type: 'number', min, max, value: rules[key], required: true}))),
      ...RULE_FLAGS.map(([key, label]) => checkField(label, `regras.${key}`, rules[key])),
      muted('A confirmação explícita antes de agendar, remarcar ou cancelar é obrigatória e não pode ser desligada.'),
      ...RULE_TEXTS.map(([key, label]) => field(label, textarea(`regras.${key}`, rules[key], 2))),
    ),
    disclosure('Etapas da conversa',
      field('Etapa inicial', select(stepOptions, {name: 'etapa_inicial', required: true}, flow.etapa_inicial)),
      muted(`Variáveis disponíveis nas mensagens: ${VARIABLES}. Preços, barbeiros e horários vêm sempre dos cadastros.`),
      element('div', {class: 'stack compact'}, flow.etapas.map((step) => stepEditor(step, stepIds, canEdit))),
    ),
    disclosure('Intenções reconhecidas', element('div', {class: 'stack compact'}, flow.intencoes.map((intent) => intentEditor(intent, stepOptions)))),
    disclosure('Transferência e mensagens padrão',
      field('Quando transferir para a equipe (um motivo por linha)', textarea('gatilhos', flow.transferencia_humana.gatilhos.join('\n'), 5)),
      ...MESSAGES.map(([key, label]) => field(label, textarea(`mensagens.${key}`, flow.mensagens[key], 2))),
    ),
    disclosure('Perguntas frequentes e base de conhecimento',
      field('Perguntas frequentes', textarea('faq', faqText(flow.faq), 6, 60000), 'Uma por linha, no formato "Pergunta :: Resposta".'),
      field('Base de conhecimento', textarea('base_conhecimento', flow.base_conhecimento, 6, 8000), 'Informações gerais do estabelecimento (endereço, estacionamento, formas de pagamento).'),
    ),
  ];
  if (!canEdit) {
    const view = element('div', {class: 'stack compact'}, content);
    for (const control of view.querySelectorAll('input, textarea, select')) control.disabled = true;
    return view;
  }
  return actionForm(content, 'Salvar fluxo', (data) => save(collect(flow, data)));
}

function jsonForm(state, save) {
  return disclosure('Edição avançada (JSON)',
    muted('Permite incluir ou remover etapas e intenções. O servidor confere etapas, ferramentas e variáveis antes de salvar.'),
    actionForm([field('Fluxo completo', textarea('json', JSON.stringify(state.flow, null, 2), 24, 131072))], 'Salvar JSON', (data) => {
      let flow;
      try {
        flow = JSON.parse(data.get('json'));
      } catch {
        throw new UserMessage('O JSON está inválido. Confira vírgulas, aspas e chaves.');
      }
      return save(flow);
    }),
  );
}

export async function renderFlowEditor(target, {path, canEdit, signal}) {
  target.replaceChildren(notice('Carregando fluxo de conversação…'));
  let state = await api(path, {signal});
  if (signal?.aborted) return;
  const feedback = statusMessage();

  async function save(flow) {
    try {
      state = await api(path, {method: 'PUT', body: {flow, version: state.version ?? 1}, signal});
    } catch (error) {
      if (error.status === 409) throw new UserMessage('O fluxo foi alterado em outra tela. Recarregue a página e tente novamente.');
      throw error;
    }
    done('Fluxo salvo. O bot passa a usar esta versão nas próximas mensagens.');
    return '';
  }

  // Redesenha com a versão salva (o JSON e as etapas novas aparecem) e mantém o aviso visível.
  function done(message) {
    draw();
    feedback.className = 'status-message success';
    feedback.textContent = message;
  }

  function draw() {
    if (!state.flow) {
      target.replaceChildren(muted('Ainda não há fluxo modelo cadastrado para esta ferramenta.'));
      return;
    }
    const updated = state.updated_at ? ` · versão ${state.version}, atualizada em ${stamp.format(new Date(state.updated_at))}` : '';
    feedback.className = 'status-message';
    feedback.textContent = '';
    const parts = [muted(`${origin(state)}${updated}`), feedback, visualForm(state, canEdit, save)];
    if (canEdit) parts.push(jsonForm(state, save));
    if (canEdit && state.template_available) {
      const control = button('Restaurar o fluxo modelo', true);
      const status = statusMessage();
      control.addEventListener('click', runAction(control, status, async () => {
        if (!window.confirm('Substituir o fluxo desta empresa pela versão atual do modelo?')) return '';
        state = await api(`${path}/reset`, {method: 'POST', signal});
        done('Fluxo modelo restaurado.');
        return '';
      }));
      parts.push(element('div', {class: 'form-actions'}, control), status);
    }
    target.replaceChildren(...parts);
  }

  draw();
}
