// Fase 2 do Clinic Manager: prontuário (anamnese, evolução, fotos e documentos), pacotes e orçamentos.
import {api, ApiError, resource} from '../../client.js';
import {
  actionForm, button, checkField, element, field, inputField, panel, runAction, select, statusMessage, UserMessage,
} from '../../ui.js';
import {activeOnly, badge, centsInput, dateLabel, hour, money, options, table, toCents, today, shiftDate} from './common.js';

const kinds = [['before', 'Foto antes'], ['after', 'Foto depois'], ['photo', 'Foto'], ['consent', 'Termo de consentimento'], ['document', 'Documento']];
const kindLabel = Object.fromEntries(kinds);
const budgetStatus = {open: 'Aberto', approved: 'Aprovado', rejected: 'Recusado'};

function readFile(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).replace(/^data:[^,]*,/, ''));
    reader.onerror = () => reject(new UserMessage('Não foi possível ler o arquivo.'));
    reader.readAsDataURL(file);
  });
}

// --- Prontuário ---------------------------------------------------------------------------------

function anamnesisForm(templates, onSave) {
  const chosen = select([['', 'Escolha o modelo'], ...options(activeOnly(templates))], {'aria-label': 'Modelo de anamnese'});
  const area = element('div', {class: 'stack compact'});
  chosen.addEventListener('change', () => {
    const template = templates.find((item) => item.id === chosen.value);
    if (!template) { area.replaceChildren(); return; }
    area.replaceChildren(actionForm([
      ...template.questions.map((question) => {
        const label = `${question.label}${question.required ? ' *' : ''}`;
        if (question.type === 'yes_no') {
          return field(label, select([['', 'Sem resposta'], ['sim', 'Sim'], ['nao', 'Não']], {name: question.id}));
        }
        if (question.type === 'choice') {
          return field(label, select([['', 'Sem resposta'], ...question.options.map((item) => [item, item])], {name: question.id}));
        }
        return field(label, element('textarea', {name: question.id, maxlength: 1000, rows: 2}));
      }),
      checkField('O cliente leu e confirmou as respostas', 'client_acknowledged', false),
    ], 'Salvar ficha', (data) => onSave({
      template_id: template.id, client_acknowledged: data.get('client_acknowledged') === 'on',
      answers: Object.fromEntries(template.questions.map((question) => [question.id, String(data.get(question.id) ?? '').trim()])
        .filter(([, value]) => value)),
    })));
  });
  return element('div', {class: 'stack compact'}, chosen, area);
}

function formSummary(form) {
  const answers = form.questions.map((question) => {
    const value = form.answers[question.id];
    if (!value) return null;
    return element('li', {}, element('strong', {}, `${question.label}: `), value === 'sim' ? 'Sim' : value === 'nao' ? 'Não' : value);
  }).filter(Boolean);
  return element('details', {class: 'clinic-disclosure'},
    element('summary', {}, `${form.template_name} · ${dateLabel(form.created_at)} · válida até ${dateLabel(`${form.valid_until}T12:00:00Z`)}`,
      form.alerts.length ? badge(` ${form.alerts.length} alerta(s)`, 'warn') : null),
    form.alerts.length ? element('p', {class: 'notice error'}, `Atenção: ${form.alerts.join('; ')}`) : null,
    element('ul', {class: 'clinic-answers'}, answers),
    element('p', {class: 'muted'}, form.client_acknowledged ? 'Respostas confirmadas pelo cliente.' : 'Sem confirmação do cliente.'));
}

async function openFile(base, file, signal) {
  const response = await api(`${base}/files/${resource(file.id)}`, {signal, responseType: 'blob'});
  const url = URL.createObjectURL(response);
  window.open(url, '_blank', 'noopener');
  setTimeout(() => URL.revokeObjectURL(url), 60000);
}

export async function clinicalPanel(base, client, canEdit, signal) {
  let record;
  try {
    record = await api(`${base}/clients/${resource(client.id)}/clinical`, {signal});
  } catch (error) {
    if (error instanceof ApiError && error.status === 403) {
      return element('p', {class: 'muted'}, 'O prontuário é visível só para profissionais (com usuário ligado ao cadastro) e para o administrador.');
    }
    throw error;
  }
  const templates = await api(`${base}/anamnesis-templates`, {signal});
  const holder = element('div', {class: 'stack'});
  const reload = async () => holder.replaceChildren(await clinicalPanel(base, client, canEdit, signal));
  const status = statusMessage();

  const upload = element('input', {type: 'file', accept: 'image/jpeg,image/png,image/webp,application/pdf', 'aria-label': 'Arquivo'});
  const kind = select(kinds, {'aria-label': 'Tipo do arquivo'}, 'photo');
  const title = element('input', {type: 'text', maxlength: 120, placeholder: 'Descrição (ex.: rosto, perfil esquerdo)', 'aria-label': 'Descrição'});
  const send = button('Enviar arquivo', true);
  send.addEventListener('click', runAction(send, status, async () => {
    const file = upload.files?.[0];
    if (!file) throw new UserMessage('Escolha um arquivo.');
    if (file.size > 5 * 1024 * 1024) throw new UserMessage('O arquivo deve ter até 5 MB.');
    await api(`${base}/clients/${resource(client.id)}/files`, {method: 'POST', signal, timeoutMs: 60000, body: {
      kind: kind.value, title: title.value.trim() || file.name.slice(0, 120), content_type: file.type, content_base64: await readFile(file),
    }});
    await reload();
    return 'Arquivo enviado.';
  }));

  const files = table(['Data', 'Tipo', 'Descrição', ''], record.files.map((file) => {
    const view = button('Abrir', true);
    const fileStatus = statusMessage();
    view.addEventListener('click', runAction(view, fileStatus, () => openFile(base, file, signal)));
    const actions = [view];
    if (canEdit) {
      const remove = button('Remover', true);
      remove.addEventListener('click', runAction(remove, fileStatus, async () => {
        if (!window.confirm('Remover este arquivo do prontuário?')) return null;
        await api(`${base}/files/${resource(file.id)}`, {method: 'DELETE', signal});
        await reload();
        return null;
      }));
      actions.push(remove);
    }
    return [dateLabel(file.created_at), kindLabel[file.kind] ?? file.kind, file.title, element('span', {class: 'clinic-inline'}, ...actions, fileStatus)];
  }), 'Nenhuma foto ou documento.');

  holder.replaceChildren(
    element('p', {class: 'muted'}, 'Dados de saúde: visíveis só para profissionais e administrador, nunca enviados à inteligência artificial.'),
    element('h3', {}, 'Anamnese'),
    record.forms.length ? element('div', {class: 'stack compact'}, record.forms.map(formSummary)) : element('p', {class: 'muted'}, 'Nenhuma ficha preenchida.'),
    templates.length ? element('details', {class: 'clinic-disclosure'}, element('summary', {}, 'Preencher nova ficha'),
      anamnesisForm(templates, async (body) => {
        await api(`${base}/clients/${resource(client.id)}/anamnesis`, {method: 'POST', body, signal});
        await reload();
        return 'Ficha salva.';
      })) : element('p', {class: 'muted'}, 'Cadastre um modelo de anamnese em Configurações.'),
    element('h3', {}, 'Evolução'),
    actionForm([field('Nova anotação', element('textarea', {name: 'body', required: true, maxlength: 10000, rows: 3,
      placeholder: 'Procedimento realizado, parâmetros, produtos, reação e orientações.'}))], 'Registrar evolução', async (data) => {
      await api(`${base}/clients/${resource(client.id)}/notes`, {method: 'POST', body: {body: String(data.get('body')).trim()}, signal});
      await reload();
      return 'Evolução registrada.';
    }),
    record.notes.length ? element('ol', {class: 'clinic-notes'}, record.notes.map((note) => element('li', {},
      element('p', {class: 'muted'}, `${dateLabel(note.created_at)} ${hour(note.created_at)}${note.professional ? ` · ${note.professional}` : ''}`),
      element('p', {}, note.body)))) : element('p', {class: 'muted'}, 'Nenhuma evolução registrada.'),
    element('p', {class: 'muted'}, 'Evoluções não são editadas nem apagadas: para corrigir, registre uma nova anotação.'),
    element('h3', {}, 'Fotos e documentos'),
    element('div', {class: 'form-actions'}, kind, title, upload, send), status, files);
  return holder;
}

// --- Pacotes -----------------------------------------------------------------------------------

export async function packagesPanel(base, client, model, signal, refresh) {
  const items = await api(`${base}/clients/${resource(client.id)}/packages`, {signal});
  const rows = items.map((item) => {
    const status = statusMessage();
    const actions = [];
    if (item.status === 'active') {
      const cancel = button('Cancelar pacote', true);
      cancel.addEventListener('click', runAction(cancel, status, async () => {
        if (!window.confirm('Cancelar este pacote? As sessões restantes deixam de valer.')) return null;
        try {
          await api(`${base}/packages/${resource(item.id)}`, {method: 'PATCH', body: {status: 'cancelled'}, signal});
        } catch (error) {
          if (error instanceof ApiError && error.status === 409) throw new UserMessage('Cancele as sessões agendadas deste pacote antes de cancelá-lo.');
          throw error;
        }
        await refresh();
        return null;
      }));
      actions.push(cancel);
    }
    return [element('span', {}, element('strong', {}, item.procedure), item.sale_id ? ' ' : '', item.subscription_id ? badge('Clube', 'ok') : item.sale_id ? badge('Pré-venda', 'info') : ''), `${item.sessions_used} feitas · ${item.sessions_booked} agendadas · ${item.sessions_left} livres de ${item.sessions_total}`,
      money(item.price_cents), item.expires_on ? dateLabel(`${item.expires_on}T12:00:00Z`) : 'Sem validade',
      item.status === 'active' ? badge('Ativo', 'ok') : badge('Cancelado', 'off'), element('span', {}, ...actions, status)];
  });
  return element('div', {class: 'stack'},
    table(['Procedimento', 'Sessões', 'Valor', 'Validade', 'Situação', ''], rows, 'Nenhum pacote ou pré-venda.'),
    element('p', {class: 'muted'}, 'Pré-venda: sessões pagas numa comanda para fazer depois. Ao agendar ou lançar o procedimento, a sessão é baixada automaticamente.'),
    element('details', {class: 'clinic-disclosure'}, element('summary', {}, 'Vender pacote'),
      actionForm([
        field('Procedimento', select([['', 'Selecione'], ...options(activeOnly(model.procedures))], {name: 'procedure_id', required: true})),
        inputField('Sessões', 'sessions_total', {type: 'number', min: 1, max: 60, required: true, value: 5}),
        inputField('Valor total (R$)', 'price', {inputmode: 'decimal', required: true, value: '0,00'}),
        inputField('Validade (opcional)', 'expires_on', {type: 'date'}),
      ], 'Vender pacote', async (data) => {
        await api(`${base}/packages`, {method: 'POST', signal, body: {
          client_id: client.id, procedure_id: data.get('procedure_id'), sessions_total: Number(data.get('sessions_total')),
          price_cents: toCents(data.get('price')), expires_on: data.get('expires_on') || null,
        }});
        await refresh();
        return 'Pacote vendido.';
      })));
}

// --- Orçamentos -------------------------------------------------------------------------------

function budgetRow(base, budget, signal, refresh) {
  const status = statusMessage();
  const actions = [];
  if (budget.status === 'open') {
    for (const [decision, label] of [['approve', 'Aprovar'], ['reject', 'Recusar']]) {
      const control = button(label, decision === 'reject');
      control.addEventListener('click', runAction(control, status, async () => {
        if (decision === 'approve' && !window.confirm('Aprovar o orçamento? Os pacotes de sessões serão criados para o cliente.')) return null;
        try {
          await api(`${base}/budgets/${resource(budget.id)}/${decision}`, {method: 'POST', signal});
        } catch (error) {
          if (error instanceof ApiError && error.status === 409) throw new UserMessage('Este orçamento já foi decidido ou venceu. Crie um novo, se precisar.');
          throw error;
        }
        await refresh();
        return null;
      }));
      actions.push(control);
    }
  }
  if (budget.status !== 'rejected') {
    const mail = button('Enviar por e-mail', true);
    mail.addEventListener('click', runAction(mail, status, async () => {
      const result = await api(`${base}/budgets/${resource(budget.id)}/email`, {method: 'POST', signal});
      return result.queued ? 'E-mail na fila de envio (vai só se o cliente autorizou e-mail).' : 'Já enviado hoje.';
    }));
    actions.push(mail);
  }
  const state = budget.expired ? badge('Vencido', 'warn') : badge(budgetStatus[budget.status], budget.status === 'approved' ? 'ok' : budget.status === 'rejected' ? 'off' : '');
  return [dateLabel(budget.created_at), budget.client_name,
    element('ul', {class: 'clinic-answers'}, budget.items.map((item) => element('li', {}, `${item.procedure} · ${item.sessions}× ${money(item.unit_price_cents)}`))),
    budget.discount_cents ? `${money(budget.total_cents)} (desconto ${money(budget.discount_cents)})` : money(budget.total_cents),
    dateLabel(`${budget.valid_until}T12:00:00Z`), state, element('span', {class: 'clinic-inline'}, ...actions, status)];
}

function budgetForm(base, model, signal, refresh, client) {
  const procedures = activeOnly(model.procedures);
  const lines = element('div', {class: 'stack compact'});
  const addLine = () => {
    const procedure = select([['', 'Procedimento'], ...options(procedures, (item) => `${item.name} · ${money(item.price_cents)}`)], {'aria-label': 'Procedimento', class: 'clinic-line-procedure'});
    const sessions = element('input', {type: 'number', min: 1, max: 60, value: 1, 'aria-label': 'Sessões', class: 'clinic-line-sessions'});
    const price = element('input', {inputmode: 'decimal', value: '0,00', 'aria-label': 'Valor por sessão', class: 'clinic-line-price'});
    procedure.addEventListener('change', () => {
      const chosen = procedures.find((item) => item.id === procedure.value);
      if (chosen) {
        price.value = centsInput(chosen.price_cents);
        sessions.value = String(chosen.recommended_sessions);
      }
    });
    const remove = button('Remover', true);
    const line = element('div', {class: 'form-actions clinic-line'}, procedure, sessions, element('span', {}, 'sessões ×'), price, remove);
    remove.addEventListener('click', () => line.remove());
    lines.append(line);
  };
  addLine();
  const more = button('Incluir procedimento', true);
  more.addEventListener('click', addLine);
  return actionForm([
    lines, element('div', {class: 'form-actions'}, more),
    inputField('Desconto (R$)', 'discount', {inputmode: 'decimal', value: '0,00'}),
    inputField('Válido até', 'valid_until', {type: 'date', required: true, value: shiftDate(today(), 15)}),
    field('Observações', element('textarea', {name: 'notes', maxlength: 1000, rows: 2})),
  ], 'Criar orçamento', async (data, form) => {
    const items = [...lines.querySelectorAll('.clinic-line')].map((line) => ({
      procedure_id: line.querySelector('.clinic-line-procedure').value,
      sessions: Number(line.querySelector('.clinic-line-sessions').value),
      unit_price_cents: toCents(line.querySelector('.clinic-line-price').value),
    })).filter((item) => item.procedure_id);
    if (!items.length) throw new UserMessage('Inclua ao menos um procedimento.');
    try {
      await api(`${base}/budgets`, {method: 'POST', signal, body: {client_id: client.id, items,
        discount_cents: toCents(data.get('discount')), valid_until: data.get('valid_until'), notes: String(data.get('notes') ?? '').trim()}});
    } catch (error) {
      if (error instanceof ApiError && error.status === 422) throw new UserMessage('Confira os itens: o desconto não pode passar do total e a validade deve ser hoje ou depois.');
      throw error;
    }
    form.reset();
    await refresh();
    return 'Orçamento criado.';
  });
}

export async function budgetsPanel(base, model, signal, refresh, client = null) {
  const query = client ? `?${new URLSearchParams({client_id: client.id})}` : '';
  const budgets = await api(`${base}/budgets${query}`, {signal});
  return element('div', {class: 'stack'},
    client ? element('details', {class: 'clinic-disclosure'}, element('summary', {}, 'Novo orçamento'), budgetForm(base, model, signal, refresh, client)) : null,
    table(['Data', 'Cliente', 'Itens', 'Total', 'Validade', 'Situação', ''], budgets.map((budget) => budgetRow(base, budget, signal, refresh)),
      'Nenhum orçamento.'));
}

export async function budgetsView(base, model, signal) {
  const holder = element('div', {class: 'stack'});
  const refresh = async () => holder.replaceChildren(panel('Orçamentos',
    element('p', {class: 'muted'}, 'Crie orçamentos na ficha do cliente (aba Clientes). Ao aprovar, os pacotes de sessões são criados.'),
    await budgetsPanel(base, model, signal, refresh)));
  await refresh();
  return holder;
}

// --- Modelos de anamnese (Configurações) ----------------------------------------------------

function questionRow(question = {}) {
  const type = select([['yes_no', 'Sim ou não'], ['text', 'Texto'], ['choice', 'Escolha']], {'aria-label': 'Tipo', class: 'q-type'}, question.type ?? 'yes_no');
  const label = element('input', {type: 'text', maxlength: 200, value: question.label ?? '', placeholder: 'Pergunta', 'aria-label': 'Pergunta', class: 'q-label'});
  const choices = element('input', {type: 'text', maxlength: 400, value: (question.options ?? []).join('; '), placeholder: 'Opções separadas por ;', 'aria-label': 'Opções', class: 'q-options'});
  const required = element('input', {type: 'checkbox', checked: question.required ?? false, class: 'q-required'});
  const alert = element('input', {type: 'checkbox', checked: question.alert ?? false, class: 'q-alert'});
  const remove = button('Remover', true);
  const row = element('div', {class: 'form-actions clinic-question', 'data-id': question.id ?? ''}, type, label, choices,
    element('label', {class: 'check'}, required, 'obrigatória'), element('label', {class: 'check'}, alert, '"sim" gera alerta'), remove);
  remove.addEventListener('click', () => row.remove());
  return row;
}

const slug = (text, used) => {
  let base = text.normalize('NFD').replace(/[̀-ͯ]/g, '').toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_|_$/g, '').slice(0, 32) || 'pergunta';
  let candidate = base;
  for (let index = 2; used.has(candidate); index += 1) candidate = `${base}_${index}`.slice(0, 40);
  used.add(candidate);
  return candidate;
};

function templateForm(base, template, signal, refresh) {
  const rows = element('div', {class: 'stack compact'}, (template?.questions ?? [{}]).map(questionRow));
  const add = button('Incluir pergunta', true);
  add.addEventListener('click', () => rows.append(questionRow()));
  return actionForm([
    inputField('Nome do modelo', 'name', {required: true, maxlength: 120, value: template?.name ?? '', placeholder: 'Anamnese facial, corporal, laser…'}),
    inputField('Validade da ficha (dias)', 'valid_days', {type: 'number', min: 1, max: 3650, value: template?.valid_days ?? 365}),
    rows, element('div', {class: 'form-actions'}, add),
    checkField('Ativo', 'active', template?.active ?? true),
  ], template ? 'Salvar modelo' : 'Criar modelo', async (data) => {
    const used = new Set();
    const questions = [...rows.querySelectorAll('.clinic-question')].map((row) => {
      const label = row.querySelector('.q-label').value.trim();
      if (!label) return null;
      const id = row.dataset.id && !used.has(row.dataset.id) ? (used.add(row.dataset.id), row.dataset.id) : slug(label, used);
      return {id, label, type: row.querySelector('.q-type').value, required: row.querySelector('.q-required').checked,
        alert: row.querySelector('.q-alert').checked,
        options: row.querySelector('.q-options').value.split(';').map((item) => item.trim()).filter(Boolean)};
    }).filter(Boolean);
    if (!questions.length) throw new UserMessage('Inclua ao menos uma pergunta.');
    try {
      await api(template ? `${base}/anamnesis-templates/${resource(template.id)}` : `${base}/anamnesis-templates`,
        {method: template ? 'PUT' : 'POST', signal, body: {name: String(data.get('name')).trim(), valid_days: Number(data.get('valid_days')),
          active: data.get('active') === 'on', questions}});
    } catch (error) {
      if (error instanceof ApiError && error.status === 422) throw new UserMessage('Confira as perguntas: as de escolha precisam de duas opções.');
      throw error;
    }
    await refresh();
    return 'Modelo salvo.';
  });
}

export async function templatesPanel(base, signal) {
  const holder = element('div', {class: 'stack'});
  const refresh = async () => {
    const templates = await api(`${base}/anamnesis-templates`, {signal});
    holder.replaceChildren(panel('Modelos de anamnese',
      element('p', {class: 'muted'}, 'Perguntas da ficha de saúde. Alterar as perguntas cria uma nova versão; fichas antigas guardam as perguntas da época.'),
      element('details', {class: 'clinic-disclosure'}, element('summary', {}, 'Novo modelo'), templateForm(base, null, signal, refresh)),
      ...templates.map((template) => element('details', {class: 'clinic-disclosure'},
        element('summary', {}, `${template.name} · versão ${template.version} · ${template.questions.length} pergunta(s)`, template.active ? null : badge(' Inativo', 'off')),
        templateForm(base, template, signal, refresh)))));
  };
  await refresh();
  return holder;
}
