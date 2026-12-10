// Fechamento do caixa: atendimentos pagos por forma de pagamento, comissão por profissional e pendências.
import {api} from '../client.js';
import {button, element, field, muted, panel, statusMessage, UserMessage} from '../ui.js';

const timeZone = 'America/Sao_Paulo';
const localDay = new Intl.DateTimeFormat('en-CA', {timeZone, year: 'numeric', month: '2-digit', day: '2-digit'});
const localTime = new Intl.DateTimeFormat('pt-BR', {timeZone, day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit'});
const shortDate = new Intl.DateTimeFormat('pt-BR', {timeZone: 'UTC', day: '2-digit', month: '2-digit', year: 'numeric'});
const currency = new Intl.NumberFormat('pt-BR', {style: 'currency', currency: 'BRL'});
const decimal = new Intl.NumberFormat('pt-BR', {minimumFractionDigits: 2, maximumFractionDigits: 2});
const methods = {dinheiro: 'Dinheiro', pix: 'Pix', debito: 'Cartão de débito', credito: 'Cartão de crédito'};
const statusLabel = {scheduled: 'Agendado', confirmed: 'Confirmado', completed: 'Concluído sem pagamento'};

const money = (cents) => currency.format(cents / 100);
const today = () => localDay.format(new Date());
const asDate = (day) => new Date(`${day}T00:00:00Z`);

function shift(day, days) {
  const date = asDate(day);
  date.setUTCDate(date.getUTCDate() + days);
  return date.toISOString().slice(0, 10);
}

function presets() {
  const now = today();
  const monday = shift(now, -((asDate(now).getUTCDay() + 6) % 7));
  const month = `${now.slice(0, 7)}-01`;
  return [['Hoje', now, now], ['Ontem', shift(now, -1), shift(now, -1)], ['Esta semana', monday, now], ['Este mês', month, now]];
}

function table(caption, head, rows, foot) {
  return element('div', {class: 'report-scroll'}, element('table', {class: 'report-table'},
    element('caption', {}, caption),
    element('thead', {}, element('tr', {}, head.map((name) => element('th', {scope: 'col'}, name)))),
    element('tbody', {}, rows.map(([name, ...cells]) => element('tr', {},
      element('th', {scope: 'row'}, name), cells.map((cell) => element('td', {}, cell))))),
    foot ? element('tfoot', {}, element('tr', {}, element('th', {scope: 'row'}, foot[0]),
      foot.slice(1).map((cell) => element('td', {}, cell)))) : null,
  ));
}

function tiles(items) {
  return element('div', {class: 'report-tiles'}, items.map(([label, number, hint]) => (
    element('div', {class: 'report-tile'}, element('span', {}, label), element('strong', {}, number), element('small', {}, hint))
  )));
}

const csvCell = (value) => {
  const text = String(value);
  return /[";\n]/.test(text) ? `"${text.replaceAll('"', '""')}"` : text;
};

function exportCsv(report, names, staff) {
  const lines = [[staff, 'Atendimentos', 'Serviços (R$)', 'Produtos (R$)', 'Taxas (R$)', 'Comissão serviços (R$)',
    'Comissão produtos (R$)', 'Comissão total (R$)']];
  for (const row of report.by_professional) {
    lines.push([names.get(row.professional_id) ?? 'Removido', row.appointments,
      ...[row.service_cents, row.products_cents, row.fee_cents, row.service_commission_cents,
        row.product_commission_cents, row.commission_cents].map((cents) => decimal.format(cents / 100))]);
  }
  lines.push([], ['Forma de pagamento', 'Atendimentos', 'Serviços (R$)', 'Produtos (R$)', 'Taxas (R$)', 'Líquido (R$)']);
  for (const row of report.methods) {
    lines.push([methods[row.method], row.appointments,
      ...[row.service_cents, row.products_cents, row.fee_cents, row.net_cents].map((cents) => decimal.format(cents / 100))]);
  }
  const body = '﻿' + lines.map((line) => line.map(csvCell).join(';')).join('\r\n');
  const url = URL.createObjectURL(new Blob([body], {type: 'text/csv;charset=utf-8'}));
  const last = shift(report.range_end, -1);
  const anchor = element('a', {href: url, download: `fechamento-${report.range_start}-a-${last}.csv`});
  document.body.append(anchor);
  anchor.click();
  anchor.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function printReport(section) {
  document.body.classList.add('printing-report');
  section.classList.add('print-target');
  const done = () => {
    document.body.classList.remove('printing-report');
    section.classList.remove('print-target');
    window.removeEventListener('afterprint', done);
  };
  window.addEventListener('afterprint', done);
  window.print();
}

export async function renderClosing(target, {base, signal, staff = 'Profissional'}) {
  const from = element('input', {type: 'date', value: today(), required: true});
  const to = element('input', {type: 'date', value: today(), required: true});
  const status = statusMessage();
  const result = element('div', {class: 'stack'});
  const generate = button('Gerar fechamento');
  const csv = button('Baixar planilha (CSV)', true);
  const print = button('Imprimir / salvar PDF', true);
  csv.disabled = print.disabled = true;
  const shortcuts = element('div', {class: 'form-actions'});
  for (const [label, first, last] of presets()) {
    const control = button(label, true);
    control.addEventListener('click', () => {
      from.value = first;
      to.value = last;
      void run();
    });
    shortcuts.append(control);
  }

  async function run() {
    status.className = 'status-message';
    status.textContent = '';
    try {
      if (!from.value || !to.value || from.value > to.value) throw new UserMessage('Escolha a data inicial e a final.');
      generate.disabled = true;
      const query = new URLSearchParams({from: from.value, to: shift(to.value, 1)});
      const report = await api(`${base}/closing?${query}`, {signal});
      if (signal?.aborted) return;
      draw(report);
    } catch (error) {
      if (signal?.aborted) return;
      status.className = 'status-message error';
      status.textContent = error instanceof UserMessage ? error.message : 'Não foi possível gerar o fechamento.';
    } finally {
      generate.disabled = false;
    }
  }

  function draw(report) {
    const names = new Map(report.professionals.map((item) => [item.id, item.name]));
    const sum = (rows, key) => rows.reduce((total, row) => total + row[key], 0);
    const gross = sum(report.methods, 'service_cents') + sum(report.methods, 'products_cents');
    const fees = sum(report.methods, 'fee_cents');
    const commission = sum(report.by_professional, 'commission_cents');
    const count = sum(report.methods, 'appointments');
    const last = shift(report.range_end, -1);
    const period = report.range_start === last ? shortDate.format(asDate(last))
      : `${shortDate.format(asDate(report.range_start))} a ${shortDate.format(asDate(last))}`;
    const section = panel(`Fechamento · ${period}`,
      tiles([
        ['Recebido', money(gross), `${count} atendimento${count === 1 ? '' : 's'} pago${count === 1 ? '' : 's'}`],
        ['Taxas', money(fees), 'maquininha e banco'],
        ['Líquido', money(gross - fees), 'recebido menos taxas'],
        ['Comissões', money(commission), 'sobre o valor sem a taxa'],
      ]),
      table('Por forma de pagamento', ['Forma', 'Atendimentos', 'Serviços', 'Produtos', 'Taxas', 'Líquido'],
        report.methods.map((row) => [methods[row.method], String(row.appointments), money(row.service_cents),
          money(row.products_cents), money(row.fee_cents), money(row.net_cents)]),
        ['Total', String(count), money(sum(report.methods, 'service_cents')), money(sum(report.methods, 'products_cents')),
          money(fees), money(gross - fees)]),
      report.by_professional.length
        ? table(`Comissão por ${staff.toLowerCase()}`, [staff, 'Atendimentos', 'Serviços', 'Produtos', 'Taxas', 'Comissão serviços', 'Comissão produtos', 'Comissão total'],
          report.by_professional.map((row) => [names.get(row.professional_id) ?? 'Removido', String(row.appointments),
            money(row.service_cents), money(row.products_cents), money(row.fee_cents), money(row.service_commission_cents),
            money(row.product_commission_cents), money(row.commission_cents)]))
        : muted('Nenhum atendimento pago no período.'),
      report.pending.length ? element('div', {class: 'stack compact'},
        element('h3', {}, `Pendências (${report.pending.length})`),
        muted('Atendimentos que já começaram e ainda não têm forma de pagamento. Abra a comanda na agenda para registrar.'),
        table('Atendimentos sem pagamento', ['Cliente', staff, 'Horário', 'Situação', 'Serviço', 'Produtos'],
          report.pending.map((row) => [row.label, names.get(row.professional_id) ?? 'Removido',
            localTime.format(new Date(row.starts_at)), statusLabel[row.status] ?? row.status,
            money(row.service_cents), money(row.products_cents)]))) : null,
    );
    result.replaceChildren(section);
    csv.disabled = print.disabled = false;
    csv.onclick = () => exportCsv(report, names, staff);
    print.onclick = () => printReport(section);
  }

  generate.addEventListener('click', () => void run());
  target.replaceChildren(
    panel('Fechamento do caixa',
      muted('Atendimentos pagos no período (pelo horário do atendimento), com as taxas e a comissão gravadas no pagamento.'),
      shortcuts,
      element('div', {class: 'form-grid'}, field('De', from), field('Até', to)),
      element('div', {class: 'form-actions'}, generate, csv, print), status),
    result,
  );
  await run();
}
