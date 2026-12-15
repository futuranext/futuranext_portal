// Clinic Manager: importação de dados exportados do Avec (só administrador).
// Fluxo: escolher os arquivos → conferir (prévia, sem gravar) → ligar serviços e profissionais → importar.
import {api, ApiError} from '../../client.js';
import {button, element, field, panel, runAction, select, statusMessage, UserMessage} from '../../ui.js';
import {dateLabel, hour, table} from './common.js';

const kindLabel = {clients: 'Clientes', services: 'Serviços → procedimentos', appointments: 'Agendamentos',
  packages: 'Pacotes ativos', credits: 'Créditos e dívidas'};
const countLabel = {
  new: 'novos', existing: 'já existiam ou já importados', duplicated: 'repetidos no arquivo',
  from_appointments: 'criados a partir da agenda', from_packages: 'criados a partir dos pacotes', from_credits: 'criados a partir dos saldos',
  cancelled: 'cancelados (não importados)', past_open: 'passados e não concluídos (não importados)', unmapped: 'sem correspondência',
  conflict: 'sala ou equipamento ocupados (não importados)', used_up: 'sem sessões restantes (não importados)', expired: 'vencidos (não importados)',
  credit: 'créditos', debt: 'dívidas',
};
const reports = [
  ['Clientes', '0004 – Lista de dados de todos os clientes'],
  ['Agendamentos', '0051 – Clientes com agendamentos (escolha o período, ex.: hoje até o fim do ano que vem)'],
  ['Pacotes ativos', '0067 – Clientes que possuem pacotes ativos'],
  ['Créditos e dívidas', '0006 – Clientes com crédito e/ou débito'],
  ['Serviços', 'Configurações → Serviços (lista com Serviço, Categoria, Duração e Valor)'],
];
const MAX_BYTES = 3 * 1024 * 1024;

function base64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(',')[1] ?? '');
    reader.onerror = () => reject(new UserMessage(`Não foi possível ler ${file.name}.`));
    reader.readAsDataURL(file);
  });
}

function counts(summary) {
  const rows = Object.entries(summary.counts ?? {}).map(([kind, values]) => [
    kindLabel[kind] ?? kind, summary.files?.[kind]?.name ?? '—',
    Object.entries(values).map(([name, total]) => `${total} ${countLabel[name] ?? name}`).join(' · '),
  ]);
  return table(['Dados', 'Arquivo', 'Resultado'], rows, 'Nenhum registro encontrado nos arquivos.');
}

function problems(summary) {
  if (!summary.problems_total) return element('p', {class: 'muted'}, 'Nenhum aviso.');
  const more = summary.problems_total - summary.problems.length;
  return element('details', {class: 'clinic-disclosure'},
    element('summary', {}, `${summary.problems_total} aviso(s) — clique para ver`),
    element('ul', {class: 'clinic-import-problems'}, summary.problems.map((text) => element('li', {}, text))),
    more > 0 ? element('p', {class: 'muted'}, `E mais ${more} aviso(s).`) : null);
}

export async function importView(base, signal) {
  const status = statusMessage();
  const input = element('input', {type: 'file', multiple: true, accept: '.xlsx,.csv', 'aria-describedby': 'clinic-import-help'});
  const result = element('div', {class: 'stack'});
  const history = element('div', {class: 'stack'});
  let payload = null;

  async function loadHistory() {
    const runs = await api(`${base}/import/runs`, {signal}).catch(() => []);
    if (signal?.aborted) return;
    history.replaceChildren(table(['Data', 'Resultado'], runs.map((run) => [
      `${dateLabel(run.created_at)} ${hour(run.created_at)}`,
      Object.entries(run.summary.counts ?? {}).map(([kind, values]) => `${kindLabel[kind] ?? kind}: ${values.new ?? values.credit ?? 0} novo(s)`).join(' · '),
    ]), 'Nenhuma importação feita ainda.'));
  }

  function mappingSelect(name, suggestion, choices, newLabel) {
    const control = select([['', 'Escolha…'], ...choices.map((item) => [item.id, item.name]), ['novo', newLabel]],
      {'aria-label': `Correspondência para ${name}`, 'data-name': name}, suggestion ?? '');
    return control;
  }

  function showPreview(preview) {
    const serviceControls = preview.services_to_map.map((item) => ({item, control: mappingSelect(item.name, item.suggestion,
      preview.procedures, 'Criar procedimento com este nome (60 min, sem preço)')}));
    const professionalControls = preview.professionals_to_map.map((item) => ({item, control: mappingSelect(item.name, item.suggestion,
      preview.professionals, 'Cadastrar profissional com este nome')}));
    const past = select([['skip', 'Não importar'], ['completed', 'Importar como concluídos (histórico)']], {'aria-label': 'Agendamentos passados'}, 'skip');
    const confirm = button('Importar agora');
    const parts = [element('h3', {}, 'Conferência (nada foi gravado ainda)'), counts(preview), problems(preview)];
    if (serviceControls.length) {
      parts.push(element('h3', {}, 'Serviços sem procedimento correspondente'),
        element('p', {class: 'muted'}, 'Estes serviços aparecem na agenda ou nos pacotes, mas não existem como procedimento. Escolha o correspondente.'),
        table(['Serviço no Avec', 'Linhas', 'Procedimento no Clinic Manager'], serviceControls.map(({item, control}) => [item.name, String(item.rows), control])));
    }
    if (professionalControls.length) {
      parts.push(element('h3', {}, 'Profissionais da agenda'),
        table(['Profissional no Avec', 'Agendamentos', 'Profissional no Clinic Manager'], professionalControls.map(({item, control}) => [item.name, String(item.rows), control])));
    }
    if (preview.files?.appointments) {
      parts.push(field('Agendamentos passados que não foram concluídos no Avec', past));
    }
    parts.push(element('p', {class: 'muted'}, 'Clientes entram sem autorização de WhatsApp e e-mail (o Avec não registra o consentimento): marque na ficha quando o cliente autorizar. '
      + 'Agendamentos entram como encaixe, porque no Avec há atendimentos no mesmo horário. Procedimentos com preço ficam disponíveis para o atendente do WhatsApp. '
      + 'Pacotes entram só com as sessões restantes e valor zero (já foram pagos no Avec). Importar de novo os mesmos arquivos não duplica nada.'),
    element('div', {class: 'form-actions'}, confirm));
    confirm.addEventListener('click', runAction(confirm, status, async () => {
      const services = Object.fromEntries(serviceControls.map(({item, control}) => [item.name, control.value]));
      const professionals = Object.fromEntries(professionalControls.map(({item, control}) => [item.name, control.value]));
      if ([...Object.values(services), ...Object.values(professionals)].some((value) => !value)) {
        throw new UserMessage('Escolha a correspondência de cada serviço e profissional da lista.');
      }
      if (!window.confirm('Gravar os dados no Clinic Manager? Os registros importados não são apagados automaticamente.')) return null;
      const done = await api(`${base}/import/apply`, {method: 'POST', signal, detail: true,
        body: {...payload, services, professionals, past_appointments: past.value}});
      result.replaceChildren(element('h3', {}, 'Importação concluída'), counts(done), problems(done));
      await loadHistory();
      return 'Dados importados.';
    }));
    result.replaceChildren(...parts);
  }

  const check = button('Conferir arquivos');
  check.addEventListener('click', runAction(check, status, async () => {
    const files = [...input.files];
    if (!files.length) throw new UserMessage('Escolha ao menos um arquivo.');
    if (files.length > 6) throw new UserMessage('Escolha no máximo 6 arquivos.');
    const large = files.find((file) => file.size > MAX_BYTES);
    if (large) throw new UserMessage(`${large.name} passa de 3 MB.`);
    payload = {files: await Promise.all(files.map(async (file) => ({name: file.name, content_base64: await base64(file)})))};
    try {
      showPreview(await api(`${base}/import/preview`, {method: 'POST', signal, body: payload, detail: true}));
    } catch (error) {
      if (error instanceof ApiError && error.status === 413) throw new UserMessage('Os arquivos são grandes demais (máximo de 6 MB somados).');
      throw error;
    }
    return null;
  }));

  await loadHistory();
  return element('div', {class: 'stack'},
    panel('Importar dados do Avec',
      element('p', {id: 'clinic-import-help'}, 'No Avec, abra Relatórios, procure o relatório pelo código, clique em Buscar e depois em Excel. Envie os arquivos aqui (pode ser todos de uma vez):'),
      element('ul', {}, reports.map(([name, report]) => element('li', {}, element('strong', {}, `${name}: `), report))),
      element('p', {class: 'muted'}, 'Cada arquivo é reconhecido pelas colunas. Primeiro é feita uma conferência; nada é gravado antes de você confirmar.'),
      field('Arquivos (.xlsx ou .csv)', input), element('div', {class: 'form-actions'}, check), status, result),
    panel('Importações anteriores', history));
}
