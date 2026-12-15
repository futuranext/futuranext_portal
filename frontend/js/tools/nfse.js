// Emissor Nacional (ferramenta nfse): certificado, parâmetros, emissão por planilha e histórico.
import {api} from '../client.js';
import {
  actionForm, button, checkField, dateTime, element, field, inputField, muted, notice, runAction, select,
  statusMessage, UserMessage,
} from '../ui.js';
import {certificatePanel, fileBase64, formatCnpj} from './fiscal.js';

const SPREADSHEET_LIMIT = 5 * 1024 * 1024;
const POLL_MS = 2500;
const money = new Intl.NumberFormat('pt-BR', {style: 'currency', currency: 'BRL'});
const environments = [['restrita', 'Produção restrita (testes, sem valor fiscal)'], ['producao', 'Produção (notas com valor fiscal)']];
const statusInfo = {
  pendente: ['Pendente', 'info'], invalida: ['Dados inválidos', 'bad'], duplicada: ['Já emitida antes', 'off'],
  enviando: ['Enviando', 'info'], emitida: ['Emitida', 'ok'], rejeitada: ['Rejeitada', 'bad'],
  verificar: ['Verificar', 'warn'], pulada: ['Competência futura', 'off'],
};
const batchInfo = {
  pronto: ['Aguardando emissão', 'info'], emitindo: ['Emitindo', 'info'], interrompido: ['Com pendências', 'warn'],
  concluido: ['Concluído', 'ok'], descartado: ['Descartado', 'off'],
};

const badge = ([label, tone]) => element('span', {class: 'nfse-badge ' + tone}, label);
const date = (value) => value ? new Date(value + (value.length === 10 ? 'T12:00:00' : '')).toLocaleDateString('pt-BR') : '—';
const formatDocument = (value) => value?.length === 11
  ? value.replace(/^(\d{3})(\d{3})(\d{3})(\d{2})$/, '$1.$2.$3-$4') : value?.length === 14 ? formatCnpj(value) : (value || '—');
const environmentName = (value) => value === 'producao' ? 'Produção' : 'Produção restrita';

function table(headers, rows, emptyText) {
  if (!rows.length) return element('p', {class: 'muted nfse-empty'}, emptyText);
  return element('div', {class: 'nfse-table-wrap'}, element('table', {class: 'nfse-table'},
    element('thead', {}, element('tr', {}, ...headers.map((text) => element('th', {scope: 'col'}, text)))),
    element('tbody', {}, ...rows)));
}

export async function download(path, filename, signal) {
  const blob = await api(path, {signal, responseType: 'blob', timeoutMs: 60000, detail: true});
  const url = URL.createObjectURL(blob);
  const anchor = element('a', {href: url, download: filename});
  document.body.append(anchor);
  anchor.click();
  anchor.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function downloadButton(label, path, filename, signal, secondary = true) {
  const control = button(label, secondary);
  const status = statusMessage();
  control.addEventListener('click', runAction(control, status, async () => {
    await download(path, filename, signal);
  }));
  return element('span', {class: 'nfse-inline'}, control, status);
}

// ---------------------------------------------------------------- parâmetros
const choice = (label, name, options, value, hint) =>
  field(label, select(options.map(([id, text]) => [String(id), text]), {name}, String(value)), hint);
const text = (label, name, value, attributes = {}, hint) =>
  inputField(label, name, {type: 'text', value: value ?? '', ...attributes}, hint);
const group = (title, ...content) => element('fieldset', {class: 'nfse-fieldset'}, element('legend', {}, title), ...content);
const NUMBER_FIELDS = ['simples_option', 'simples_regime', 'special_regime', 'iss_taxation', 'iss_retention',
  'ibscbs_final_consumer', 'ibscbs_destination'];

// Também usado pelo Clinic Manager (nota por comanda), com outra dica para a descrição.
export function settingsForm(base, state, signal, onSaved, {descriptionHint} = {}) {
  const s = {
    environment: 'restrita', dps_series: '1', simples_option: 1, simples_regime: 1, special_regime: 0, iss_taxation: 1,
    iss_retention: 1, approx_tax_mode: 'nao_informar', approx_tax_percent: '0', competence_rule: 'emissao',
    lookup_address: true, ibscbs_final_consumer: 1, ibscbs_destination: 0, ...state.settings,
  };
  const ibs = element('div', {class: 'nfse-grid'},
    choice('Consumidor final', 'ibscbs_final_consumer', [[1, 'Sim (pessoa física)'], [0, 'Não']], s.ibscbs_final_consumer),
    text('Indicador da operação (cIndOp)', 'ibscbs_operation', s.ibscbs_operation, {inputmode: 'numeric', pattern: '[0-9]{6}', maxlength: 6}),
    choice('Destinatário', 'ibscbs_destination', [[0, 'O próprio tomador'], [1, 'Outra pessoa']], s.ibscbs_destination),
    text('CST do IBS/CBS', 'ibscbs_cst', s.ibscbs_cst, {inputmode: 'numeric', pattern: '[0-9]{3}', maxlength: 3}),
    text('Classificação tributária (cClassTrib)', 'ibscbs_class', s.ibscbs_class, {inputmode: 'numeric', pattern: '[0-9]{6}', maxlength: 6}));
  const ibsToggle = checkField('Informar o grupo IBS/CBS na nota', 'ibscbs_enabled', Boolean(s.ibscbs_enabled));
  const ibsCheckbox = ibsToggle.querySelector('input');
  const syncIbs = () => { ibs.hidden = !ibsCheckbox.checked; };
  ibsCheckbox.addEventListener('change', syncIbs);
  syncIbs();

  const form = actionForm([
    group('Ambiente',
      choice('Onde as notas serão emitidas', 'environment', environments, s.environment,
        'Comece em produção restrita para conferir. Depois troque para produção.')),
    group('Prestador',
      element('div', {class: 'nfse-grid'},
        text('CNPJ do prestador', 'issuer_cnpj', s.issuer_cnpj ? formatCnpj(s.issuer_cnpj) : '', {required: true, maxlength: 24},
          'Precisa ser o mesmo CNPJ do certificado A1.'),
        text('Inscrição municipal', 'municipal_registration', s.municipal_registration, {maxlength: 30}, 'Opcional.'),
        text('Código IBGE do município', 'municipality_ibge', s.municipality_ibge, {required: true, inputmode: 'numeric', pattern: '[0-9]{7}', maxlength: 7},
          'Sete dígitos. Exemplo: Hortolândia/SP = 3519071.'),
        choice('Simples Nacional', 'simples_option', [[1, 'Não optante'], [2, 'MEI'], [3, 'Optante (ME/EPP)']], s.simples_option),
        choice('Apuração no Simples', 'simples_regime', [[1, 'Tributos federais e ISS pelo Simples'], [2, 'Federais pelo Simples, ISS fora'], [3, 'Federais e ISS fora do Simples']],
          s.simples_regime, 'Usado só por optantes (ME/EPP).'),
        choice('Regime especial', 'special_regime', [[0, 'Nenhum'], [1, 'Ato cooperado'], [2, 'Estimativa'], [3, 'Microempresa municipal'],
          [4, 'Notário ou registrador'], [5, 'Profissional autônomo'], [6, 'Sociedade de profissionais'], [9, 'Outros']], s.special_regime))),
    group('Serviço',
      element('div', {class: 'nfse-grid'},
        text('Código de tributação nacional', 'national_tax_code', s.national_tax_code, {required: true, inputmode: 'numeric', pattern: '[0-9]{6}', maxlength: 6},
          'Seis dígitos, sem pontos. Exemplo: 08.01.01 = 080101.'),
        text('Código de tributação municipal', 'municipal_tax_code', s.municipal_tax_code, {inputmode: 'numeric', pattern: '[0-9]{3}', maxlength: 3}, 'Opcional.'),
        text('Código NBS padrão', 'nbs_code', s.nbs_code, {inputmode: 'numeric', pattern: '[0-9]{9}', maxlength: 9},
          'Opcional. A coluna NBS da planilha tem prioridade.')),
      field('Descrição padrão do serviço', element('textarea', {name: 'service_description', rows: 3, maxlength: 1000}, s.service_description ?? ''),
        descriptionHint ?? 'Use {mes_extenso}, {ano}, {nome_aluno}, {aluno}, {vencimento}, {tomador} ou {valor}. Exemplo: Referente a mensalidade escolar paga no mês de {mes_extenso}/{ano}.'),
      element('div', {class: 'nfse-grid'},
        choice('Competência da nota', 'competence_rule', [['emissao', 'Data da emissão (mês do recebimento)'], ['vencimento', 'Data de vencimento da planilha']], s.competence_rule,
          'Vale para o modelo CCP. No modelo genérico, a coluna competencia tem prioridade.'),
        choice('Endereço do tomador', 'lookup_address', [['true', 'Completar pelo CEP (ViaCEP)'], ['false', 'Não informar endereço']], String(s.lookup_address)))),
    group('Tributos',
      element('div', {class: 'nfse-grid'},
        choice('Tributação do ISS', 'iss_taxation', [[1, 'Operação tributável'], [2, 'Imunidade'], [3, 'Exportação de serviço'], [4, 'Não incidência']], s.iss_taxation),
        choice('Retenção do ISS', 'iss_retention', [[1, 'Não retido'], [2, 'Retido pelo tomador'], [3, 'Retido pelo intermediário']], s.iss_retention),
        text('Alíquota do ISS (%)', 'iss_rate', s.iss_rate ?? '', {inputmode: 'decimal', pattern: '[0-9]{1,3}([.,][0-9]{1,2})?'},
          'Deixe em branco para o Emissor Nacional usar a alíquota do município.'),
        text('CST do PIS/COFINS', 'piscofins_cst', s.piscofins_cst, {inputmode: 'numeric', pattern: '[0-9]{2}', maxlength: 2},
          'Opcional. Exemplo: 08 = sem incidência.'),
        choice('Tributos aproximados', 'approx_tax_mode', [['nao_informar', 'Não informar'], ['simples', 'Percentual do Simples Nacional']], s.approx_tax_mode),
        text('Percentual aproximado (%)', 'approx_tax_percent', s.approx_tax_percent ?? '0', {inputmode: 'decimal', pattern: '[0-9]{1,3}([.,][0-9]{1,2})?'})),
      ibsToggle, ibs,
      muted('A partir de 01/01/2027 o grupo IBS/CBS passa a ser obrigatório. Confirme os códigos com a contabilidade.')),
    group('Numeração da DPS',
      element('div', {class: 'nfse-grid'},
        text('Série da DPS', 'dps_series', s.dps_series, {required: true, inputmode: 'numeric', pattern: '[0-9]{1,5}', maxlength: 5},
          'Use uma série exclusiva do portal, diferente da usada no site do Emissor Nacional ou em outro sistema.'))),
  ], 'Salvar parâmetros', async (data) => {
    const body = Object.fromEntries(data);
    for (const name of NUMBER_FIELDS) body[name] = Number(body[name]);
    body.lookup_address = body.lookup_address === 'true';
    body.ibscbs_enabled = ibsCheckbox.checked;
    body.iss_rate = body.iss_rate ? body.iss_rate.replace(',', '.') : null;
    body.approx_tax_percent = (body.approx_tax_percent || '0').replace(',', '.');
    const saved = await api(base + '/settings', {method: 'PUT', body, signal, detail: true});
    form.elements.namedItem('issuer_cnpj').value = formatCnpj(saved.issuer_cnpj);
    onSaved(saved);
    return 'Parâmetros salvos.';
  });
  return form;
}

export function counterForm(base, state, signal, path = base + '/dps-counter') {
  const current = state.next_dps_number ?? 1;
  return actionForm([
    inputField('Próximo número da DPS', 'next_number', {type: 'number', min: current, step: 1, value: current, required: true},
      `A série ${state.settings?.dps_series ?? '1'} continua em ${current}. Aumente só se já usou estes números em outro sistema.`),
  ], 'Atualizar numeração', async (data) => {
    const next = Number(data.get('next_number'));
    await api(path, {method: 'PUT', body: {next_number: next}, signal, detail: true});
    state.next_dps_number = next;
    return 'Numeração atualizada.';
  });
}

function settingsView(base, state, canEdit, signal, refresh) {
  if (!canEdit) {
    return element('section', {class: 'panel'}, element('h2', {}, 'Parâmetros de emissão'),
      muted(state.settings ? 'Somente administradores da empresa alteram os parâmetros.' : 'Os parâmetros ainda não foram cadastrados.'));
  }
  return element('div', {class: 'stack'},
    element('section', {class: 'panel'}, element('h2', {}, 'Parâmetros de emissão'),
      muted('Estes dados entram em todas as notas. Confira cada campo com a contabilidade antes de emitir em produção.'),
      settingsForm(base, state, signal, (saved) => { state.settings = saved; refresh(); })),
    state.settings ? element('section', {class: 'panel'}, element('h2', {}, 'Numeração'), counterForm(base, state, signal)) : null);
}

// ---------------------------------------------------------------- emissão
function readiness(state) {
  const items = [];
  const cert = state.certificate;
  items.push([Boolean(state.settings), state.settings ? 'Parâmetros cadastrados' : 'Cadastre os parâmetros de emissão']);
  const certOk = cert.status === 'vigente' || cert.status === 'a_vencer';
  items.push([certOk, certOk ? `Certificado válido até ${new Date(cert.not_after).toLocaleDateString('pt-BR')}` : 'Envie um certificado A1 válido']);
  if (state.settings) {
    items.push([true, 'Ambiente: ' + environmentName(state.settings.environment)
      + (state.settings.environment === 'producao' ? ' (notas com valor fiscal)' : ' (testes)')]);
  }
  return element('ul', {class: 'nfse-checklist'}, ...items.map(([ok, label]) =>
    element('li', {class: ok ? 'ok' : 'pending'}, element('span', {'aria-hidden': 'true'}, ok ? '✓' : '!'), label)));
}

function summary(batch) {
  const count = (status) => batch.counts?.[status] ?? 0;
  const chips = [
    ['Emitidas', count('emitida'), 'ok'], ['Pendentes', count('pendente') + count('enviando'), 'info'],
    ['Rejeitadas', count('rejeitada'), 'bad'], ['Dados inválidos', count('invalida'), 'bad'],
    ['Verificar', count('verificar'), 'warn'], ['Já emitidas antes', count('duplicada'), 'off'],
    ['Competência futura', count('pulada'), 'off'],
  ].filter(([, value], index) => value || index < 2);
  return element('div', {class: 'nfse-summary'},
    ...chips.map(([label, value, tone]) => element('div', {class: 'nfse-stat ' + tone}, element('strong', {}, String(value)), element('span', {}, label))),
    element('div', {class: 'nfse-stat'}, element('strong', {}, money.format(Number(batch.total_amount || 0))), element('span', {}, 'Valor da planilha')),
    batch.status === 'pronto' ? null
      : element('div', {class: 'nfse-stat ok'}, element('strong', {}, money.format(Number(batch.issued_amount || 0))), element('span', {}, 'Valor emitido')));
}

function rowsTable(base, rows, signal, {onlyIssued = false} = {}) {
  const list = onlyIssued ? rows.filter((row) => row.status === 'emitida') : rows;
  return table(['Linha', 'Tomador', 'CPF/CNPJ', 'Valor', 'Situação', 'NFS-e', 'Detalhe'], list.map((row) => {
    const detail = row.status === 'emitida'
      ? element('span', {class: 'nfse-inline'},
        element('small', {class: 'nfse-mono', title: 'Chave de acesso'}, row.access_key || ''),
        row.has_xml ? downloadButton('XML', `${base}/emissions/${row.id}/xml`, `NFSe_${row.access_key || row.nfse_number}.xml`, signal) : null)
      : element('small', {}, row.message || '');
    return element('tr', {},
      element('td', {}, String(row.row_number)),
      element('td', {}, element('strong', {}, row.taker_name || '—'), row.student_name ? element('small', {class: 'muted nfse-block'}, row.student_name) : null),
      element('td', {class: 'nfse-mono'}, formatDocument(row.taker_document)),
      element('td', {class: 'nfse-number'}, row.amount == null ? '—' : money.format(Number(row.amount))),
      element('td', {}, badge(statusInfo[row.status] ?? [row.status, 'off'])),
      element('td', {}, row.nfse_number || '—'),
      element('td', {class: 'nfse-detail'}, detail));
  }), onlyIssued ? 'Nenhuma nota emitida neste lote.' : 'Nenhuma linha.');
}

function batchView(base, state, batch, signal, {onChange, canEdit}) {
  const container = element('section', {class: 'panel nfse-batch'});
  let timer;
  let showAll = batch.status === 'pronto';

  const render = (current) => {
    batch = current;
    const pendingCount = (batch.counts?.pendente ?? 0) + (batch.counts?.enviando ?? 0) + (batch.counts?.verificar ?? 0);
    const done = Object.values(batch.counts ?? {}).reduce((sum, value) => sum + value, 0);
    const actions = element('div', {class: 'form-actions nfse-actions'});
    const status = statusMessage();
    const production = batch.environment === 'producao';

    if (canEdit && !batch.running && pendingCount > 0) {
      const label = batch.status === 'pronto' ? `Emitir ${pendingCount} nota${pendingCount > 1 ? 's' : ''}` : `Retomar (${pendingCount} pendente${pendingCount > 1 ? 's' : ''})`;
      const emit = button(label);
      emit.addEventListener('click', runAction(emit, status, async () => {
        const warning = production
          ? `Emitir ${pendingCount} nota(s) em PRODUÇÃO? As notas terão valor fiscal e só podem ser canceladas no Emissor Nacional.`
          : `Emitir ${pendingCount} nota(s) em produção restrita (teste)?`;
        if (!window.confirm(warning)) return;
        const updated = await api(`${base}/batches/${batch.id}/emit`, {method: 'POST', signal, detail: true, timeoutMs: 30000});
        showAll = false;
        render({...batch, ...updated, rows: batch.rows});
        poll();
      }));
      actions.append(emit);
    }
    if (canEdit && batch.running) {
      const stop = button('Parar após a nota atual', true);
      stop.addEventListener('click', runAction(stop, status, async () => {
        await api(`${base}/batches/${batch.id}/stop`, {method: 'POST', signal, detail: true});
        return 'A emissão vai parar após a nota em andamento.';
      }));
      actions.append(stop);
    }
    if (canEdit && batch.status === 'pronto' && !batch.running) {
      const discard = button('Descartar planilha', true);
      discard.addEventListener('click', runAction(discard, status, async () => {
        if (!window.confirm('Descartar esta planilha sem emitir?')) return;
        await api(`${base}/batches/${batch.id}`, {method: 'DELETE', signal, detail: true});
        container.replaceChildren(notice('Planilha descartada.'));
        onChange?.();
      }));
      actions.append(discard);
    }
    if (batch.status !== 'pronto') {
      const stem = batch.file_name.replace(/\.xlsx$/i, '');
      actions.append(downloadButton('Baixar planilha com o resultado', `${base}/batches/${batch.id}/spreadsheet`, `${stem}_emitida.xlsx`, signal, false));
    }
    const toggle = button(showAll ? 'Mostrar só as emitidas' : 'Mostrar todas as linhas', true);
    toggle.addEventListener('click', () => { showAll = !showAll; render(batch); });

    let progress = null;
    if (batch.running) {
      const bar = element('span', {});
      bar.style.width = `${done ? Math.round(((done - pendingCount) / done) * 100) : 0}%`;  // CSSOM: permitido pela CSP
      progress = element('div', {class: 'nfse-progress', role: 'progressbar', 'aria-valuemin': 0, 'aria-valuemax': done,
        'aria-valuenow': done - pendingCount, 'aria-label': 'Progresso da emissão'}, bar);
    }

    container.replaceChildren(...[
      element('div', {class: 'nfse-batch-head'},
        element('div', {},
          element('h2', {}, batch.file_name),
          element('p', {class: 'muted'}, `Enviada em ${dateTime(batch.created_at)} · ${batch.layout === 'ccp' ? 'Modelo CCP' : 'Modelo genérico'} · ${environmentName(batch.environment)}`
            + (batch.skipped_rows ? ` · ${batch.skipped_rows} linha(s) já tinham Status e foram ignoradas` : ''))),
        badge(batch.running ? ['Emitindo…', 'info'] : (batchInfo[batch.status] ?? [batch.status, 'off']))),
      production && batch.status === 'pronto' ? notice('Atenção: este lote será emitido em PRODUÇÃO, com valor fiscal.', true) : null,
      batch.message ? notice(batch.message, batch.status === 'interrompido') : null,
      summary(batch),
      progress,
      actions, status,
      element('div', {class: 'nfse-table-head'}, element('h3', {}, showAll ? 'Linhas da planilha' : 'Notas emitidas'), toggle),
      rowsTable(base, batch.rows ?? [], signal, {onlyIssued: !showAll}),
    ].filter(Boolean));
    if (batch.status === 'pronto' && (batch.counts?.invalida || batch.counts?.duplicada)) {
      container.append(muted('Linhas com dados inválidos ou já emitidas não serão enviadas. Corrija a planilha e envie de novo se precisar.'));
    }
  };

  const poll = () => {
    clearTimeout(timer);
    timer = setTimeout(async () => {
      if (signal?.aborted || !container.isConnected) return;
      try {
        const current = await api(`${base}/batches/${batch.id}`, {signal});
        render(current);
        if (current.running) poll();
        else onChange?.();
      } catch {
        poll();
      }
    }, POLL_MS);
  };
  render(batch);
  if (batch.running) poll();
  return container;
}

function uploadPanel(base, state, canEdit, signal, showBatch) {
  const templates = element('div', {class: 'form-actions'},
    downloadButton('Baixar modelo CCP (Aluno, Responsável…)', base + '/template?variant=ccp', 'Base_Emissao_Nota_Fiscal.xlsx', signal),
    downloadButton('Baixar modelo genérico', base + '/template?variant=generico', 'modelo-nfse-emissao-v1.0.xlsx', signal));
  const steps = element('ol', {class: 'nfse-steps'},
    element('li', {}, 'Baixe um modelo e preencha uma linha por nota. No modelo CCP, só entram as linhas com Status em branco.'),
    element('li', {}, 'Envie a planilha. Você confere a prévia antes de qualquer envio ao governo.'),
    element('li', {}, 'Clique em Emitir. Ao final, baixe a planilha com número da nota, chave de acesso e situação.'));
  if (!canEdit) {
    return element('section', {class: 'panel'}, element('h2', {}, 'Enviar planilha'), steps, templates,
      muted('Somente administradores da empresa podem enviar planilhas e emitir notas.'));
  }
  const ready = Boolean(state.settings) && ['vigente', 'a_vencer'].includes(state.certificate.status);
  const form = actionForm([
    inputField('Planilha preenchida (.xlsx)', 'spreadsheet', {type: 'file', accept: '.xlsx', required: true}),
  ], 'Enviar e conferir', async (data, formElement) => {
    const file = data.get('spreadsheet');
    if (!file?.name || !/\.xlsx$/i.test(file.name)) throw new UserMessage('Selecione uma planilha .xlsx.');
    if (file.size > SPREADSHEET_LIMIT) throw new UserMessage('A planilha passa de 5 MB. Divida em mais arquivos.');
    const batch = await api(base + '/batches', {
      method: 'POST', body: {file_name: file.name, content_base64: await fileBase64(file)}, signal, detail: true, timeoutMs: 60000,
    });
    formElement.reset();
    showBatch(batch);
    return 'Planilha recebida. Confira a prévia abaixo.';
  });
  return element('section', {class: 'panel'}, element('h2', {}, 'Enviar planilha'), readiness(state), steps, templates,
    ready ? form : notice('Para enviar a planilha, conclua os itens pendentes acima.', true));
}

async function emissionView(base, state, canEdit, signal) {
  const area = element('div', {class: 'stack'});
  const current = element('div', {class: 'stack'});
  const showBatch = (batch) => {
    current.replaceChildren(batchView(base, state, batch, signal, {canEdit, onChange: () => {}}));
    current.scrollIntoView({behavior: 'smooth', block: 'start'});
  };
  area.append(uploadPanel(base, state, canEdit, signal, showBatch), current);
  // Retoma a tela do lote em andamento ou aguardando, se houver.
  const recent = await api(base + '/batches?limit=5', {signal});
  const open = recent.find((batch) => batch.running || batch.status === 'pronto' || batch.status === 'interrompido');
  if (open) {
    const detail = await api(`${base}/batches/${open.id}`, {signal});
    current.replaceChildren(batchView(base, state, detail, signal, {canEdit, onChange: () => {}}));
  }
  return area;
}

// ---------------------------------------------------------------- histórico
function historyView(base, state, canEdit, signal) {
  const results = element('div', {});
  const batches = element('div', {});
  const detail = element('div', {class: 'stack'});
  const today = new Date();
  const first = new Date(today.getFullYear(), today.getMonth(), 1);
  const iso = (value) => `${value.getFullYear()}-${String(value.getMonth() + 1).padStart(2, '0')}-${String(value.getDate()).padStart(2, '0')}`;
  let query = {q: '', start: iso(first), end: iso(today), status: 'emitida'};
  const params = () => new URLSearchParams(Object.entries(query).filter(([, value]) => value)).toString();

  const load = async () => {
    const rows = await api(`${base}/emissions?${params()}`, {signal, detail: true});
    const total = rows.filter((row) => row.status === 'emitida').reduce((sum, row) => sum + Number(row.amount || 0), 0);
    results.replaceChildren(
      element('p', {class: 'muted'}, `${rows.length} nota(s)` + (rows.length === 500 ? ' (mostrando as 500 mais recentes)' : '')
        + (total ? ` · ${money.format(total)} emitidos` : '')),
      table(['Emitida em', 'NFS-e', 'Tomador', 'CPF/CNPJ', 'Valor', 'Situação', ''], rows.map((row) => element('tr', {},
        element('td', {}, row.issued_at ? dateTime(row.issued_at) : '—'),
        element('td', {}, row.nfse_number || '—'),
        element('td', {}, element('strong', {}, row.taker_name || '—'), row.student_name ? element('small', {class: 'muted nfse-block'}, row.student_name) : null),
        element('td', {class: 'nfse-mono'}, formatDocument(row.taker_document)),
        element('td', {class: 'nfse-number'}, row.amount == null ? '—' : money.format(Number(row.amount))),
        element('td', {}, badge(statusInfo[row.status] ?? [row.status, 'off']), row.status !== 'emitida' && row.message ? element('small', {class: 'nfse-block'}, row.message) : null),
        element('td', {}, row.has_xml ? downloadButton('XML', `${base}/emissions/${row.id}/xml`, `NFSe_${row.access_key || row.nfse_number}.xml`, signal) : ''))),
      'Nenhuma nota encontrada com estes filtros.'));
  };

  const filters = actionForm([
    element('div', {class: 'nfse-grid nfse-filters'},
      inputField('Buscar', 'q', {type: 'search', maxlength: 100, placeholder: 'Nome, CPF/CNPJ, nº da nota ou referência'}),
      inputField('De', 'start', {type: 'date', value: query.start}),
      inputField('Até', 'end', {type: 'date', value: query.end}),
      field('Situação', select([['emitida', 'Emitidas'], ['rejeitada', 'Rejeitadas'], ['verificar', 'Verificar'], ['invalida', 'Dados inválidos'], ['todas', 'Todas']], {name: 'status'}, 'emitida'))),
  ], 'Pesquisar', async (data) => {
    query = Object.fromEntries(data);
    await load();
  });
  const exportButton = button('Exportar para Excel', true);
  const exportStatus = statusMessage();
  exportButton.addEventListener('click', runAction(exportButton, exportStatus, async () => {
    await download(`${base}/emissions/export?${params()}`, 'notas-emitidas.xlsx', signal);
  }));

  const loadBatches = async () => {
    const list = await api(base + '/batches?limit=50', {signal});
    batches.replaceChildren(table(['Enviada em', 'Planilha', 'Ambiente', 'Emitidas', 'Problemas', 'Situação', ''], list.map((batch) => {
      const open = button('Abrir', true);
      open.addEventListener('click', async () => {
        const full = await api(`${base}/batches/${batch.id}`, {signal});
        detail.replaceChildren(batchView(base, state, full, signal, {canEdit, onChange: loadBatches}));
        detail.scrollIntoView({behavior: 'smooth', block: 'start'});
      });
      const problems = ['rejeitada', 'invalida', 'verificar'].reduce((sum, key) => sum + (batch.counts?.[key] ?? 0), 0);
      return element('tr', {},
        element('td', {}, dateTime(batch.created_at)),
        element('td', {}, batch.file_name),
        element('td', {}, environmentName(batch.environment)),
        element('td', {class: 'nfse-number'}, String(batch.counts?.emitida ?? 0)),
        element('td', {class: 'nfse-number'}, String(problems)),
        element('td', {}, badge(batch.running ? ['Emitindo…', 'info'] : (batchInfo[batch.status] ?? [batch.status, 'off'])) ),
        element('td', {}, open));
    }), 'Nenhuma planilha enviada ainda.'));
  };

  void load().catch((error) => results.replaceChildren(notice(error.message || 'Falha ao carregar.', true)));
  void loadBatches().catch(() => batches.replaceChildren(notice('Falha ao carregar as planilhas.', true)));
  return element('div', {class: 'stack'},
    element('section', {class: 'panel'}, element('h2', {}, 'Consultar notas'), filters,
      element('div', {class: 'form-actions'}, exportButton, exportStatus), results),
    element('section', {class: 'panel'}, element('h2', {}, 'Planilhas enviadas'), batches),
    detail);
}

// ---------------------------------------------------------------- abas
export function renderEmissor(target, {base, state, signal, canEdit}) {
  const tabs = [
    ['certificate', 'Certificado digital'], ['settings', 'Parâmetros de emissão'], ['emit', 'Emitir notas'], ['history', 'Histórico'],
  ];
  const navigation = element('nav', {class: 'nfse-tabs', 'aria-label': 'Seções do Emissor Nacional'});
  const content = element('div', {class: 'stack'});
  const controls = new Map();
  let active = state.settings && ['vigente', 'a_vencer'].includes(state.certificate.status) ? 'emit'
    : !state.settings ? 'settings' : 'certificate';

  const show = async (key) => {
    active = key;
    for (const [name, control] of controls) {
      if (name === key) control.setAttribute('aria-current', 'page');
      else control.removeAttribute('aria-current');
    }
    content.replaceChildren(notice('Carregando…'));
    try {
      let view;
      if (key === 'certificate') view = certificatePanel(base, state, canEdit, signal);
      else if (key === 'settings') view = settingsView(base, state, canEdit, signal, () => {});
      else if (key === 'emit') view = await emissionView(base, state, canEdit, signal);
      else view = historyView(base, state, canEdit, signal);
      if (!signal?.aborted && active === key) content.replaceChildren(view);
    } catch (error) {
      if (!signal?.aborted) content.replaceChildren(notice(error.message || 'Não foi possível carregar esta seção.', true));
    }
  };
  for (const [key, label] of tabs) {
    const control = element('button', {type: 'button', class: 'nfse-tab'}, label);
    control.addEventListener('click', () => void show(key));
    controls.set(key, control);
    navigation.append(control);
  }
  target.replaceChildren(
    element('header', {class: 'nfse-heading'},
      element('h1', {}, 'Emissor Nacional de NFS-e'),
      muted('Certificado digital, parâmetros de emissão, emissão por planilha e histórico das notas.')),
    navigation, content,
    element('a', {href: 'https://www.gov.br/nfse/pt-br/biblioteca/documentacao-tecnica/documentacao-atual', target: '_blank', rel: 'noopener noreferrer', class: 'nfse-doc-link'},
      'Documentação oficial do Sistema Nacional NFS-e'));
  void show(active);
}
