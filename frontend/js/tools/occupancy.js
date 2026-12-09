// Relatório de ocupação da agenda: período, profissional e agrupamento, com exportação CSV e impressão.
import {api} from '../client.js';
import {comparison} from './occupancy-chart.js';
import {button, element, field, muted, notice, panel, select, statusMessage, UserMessage} from '../ui.js';

const timeZone = 'America/Sao_Paulo';
const localDay = new Intl.DateTimeFormat('en-CA', {timeZone, year: 'numeric', month: '2-digit', day: '2-digit'});
const shortDate = new Intl.DateTimeFormat('pt-BR', {timeZone: 'UTC', day: '2-digit', month: '2-digit', year: 'numeric'});
const dayLabel = new Intl.DateTimeFormat('pt-BR', {timeZone: 'UTC', weekday: 'short', day: '2-digit', month: '2-digit'});
const monthLabel = new Intl.DateTimeFormat('pt-BR', {timeZone: 'UTC', month: 'long', year: 'numeric'});
const currency = new Intl.NumberFormat('pt-BR', {style: 'currency', currency: 'BRL'});
const percent = new Intl.NumberFormat('pt-BR', {style: 'percent', maximumFractionDigits: 0});
const decimal = new Intl.NumberFormat('pt-BR', {maximumFractionDigits: 2});
const weekdays = ['Segunda', 'Terça', 'Quarta', 'Quinta', 'Sexta', 'Sábado', 'Domingo'];

const today = () => localDay.format(new Date());
const asDate = (day) => new Date(`${day}T00:00:00Z`);
const weekdayOf = (day) => (asDate(day).getUTCDay() + 6) % 7;
const formatDay = (day) => shortDate.format(asDate(day));

function shift(day, days) {
  const date = asDate(day);
  date.setUTCDate(date.getUTCDate() + days);
  return date.toISOString().slice(0, 10);
}

function monthStart(day, offset = 0) {
  const date = asDate(day);
  return new Date(Date.UTC(date.getUTCFullYear(), date.getUTCMonth() + offset, 1)).toISOString().slice(0, 10);
}

// Períodos prontos: [rótulo, início, último dia (inclusive)].
function presets() {
  const now = today();
  const monday = shift(now, -weekdayOf(now));
  return {
    week: ['Esta semana', monday, shift(monday, 6)],
    month: ['Este mês', monthStart(now), shift(monthStart(now, 1), -1)],
    last_month: ['Mês passado', monthStart(now, -1), shift(monthStart(now), -1)],
    next_30: ['Próximos 30 dias', now, shift(now, 29)],
    last_30: ['Últimos 30 dias', shift(now, -29), now],
    last_90: ['Últimos 90 dias', shift(now, -89), now],
    last_6m: ['Últimos 6 meses', monthStart(now, -5), shift(monthStart(now, 1), -1)],
    year: ['Este ano', `${now.slice(0, 4)}-01-01`, `${now.slice(0, 4)}-12-31`],
  };
}

function hours(minutes) {
  const whole = Math.floor(minutes / 60);
  const rest = Math.round(minutes % 60);
  return rest ? `${whole}h${String(rest).padStart(2, '0')}` : `${whole}h`;
}

function emptyTotals() {
  return {open: 0, blocked: 0, booked: 0, appointments: 0, completed: 0, no_show: 0, cancelled: 0, revenue: 0, expected: 0};
}

function add(totals, row) {
  totals.open += row.open_minutes;
  totals.blocked += row.blocked_minutes;
  totals.booked += row.booked_minutes;
  totals.appointments += row.appointments;
  totals.completed += row.completed;
  totals.no_show += row.no_show;
  totals.cancelled += row.cancelled;
  totals.revenue += row.completed_amount_cents;
  totals.expected += row.expected_amount_cents;
  return totals;
}

// Disponível = expediente menos bloqueios; ocupação = reservado / disponível.
const available = (totals) => Math.max(totals.open - totals.blocked, 0);
const rate = (totals) => available(totals) ? totals.booked / available(totals) : null;

function periodKey(day, group) {
  if (group === 'week') return shift(day, -weekdayOf(day));
  if (group === 'month') return day.slice(0, 7);
  return day;
}

function periodName(key, group, first, last) {
  if (group === 'month') return monthLabel.format(asDate(`${key}-01`));
  if (group === 'week') {
    const begin = key < first ? first : key;
    const end = shift(key, 6) > last ? last : shift(key, 6);
    return `${formatDay(begin).slice(0, 5)} a ${formatDay(end).slice(0, 5)}`;
  }
  return dayLabel.format(asDate(key));
}

function summarize(report, filters) {
  const rows = report.rows.filter((row) => !filters.professional || row.professional_id === filters.professional);
  const last = shift(report.range_end, -1);
  const periods = new Map();
  // Todos os dias do período aparecem, inclusive os sem expediente nem atendimento.
  for (let day = report.range_start; day < report.range_end; day = shift(day, 1)) {
    const key = periodKey(day, filters.group);
    if (!periods.has(key)) periods.set(key, {name: periodName(key, filters.group, report.range_start, last), totals: emptyTotals()});
  }
  const people = new Map(report.professionals.map((item) => [item.id, {name: item.name, totals: emptyTotals()}]));
  const byWeekday = weekdays.map((name) => ({name, totals: emptyTotals()}));
  const total = emptyTotals();
  for (const row of rows) {
    add(total, row);
    add(periods.get(periodKey(row.day, filters.group)).totals, row);
    add(byWeekday[weekdayOf(row.day)].totals, row);
    if (!people.has(row.professional_id)) people.set(row.professional_id, {name: 'Profissional removido', totals: emptyTotals()});
    add(people.get(row.professional_id).totals, row);
  }
  const team = [...people.values()].filter(({totals}) => totals.open || totals.booked || totals.appointments);
  return {rows, total, periods: [...periods.values()], team, byWeekday, last};
}

function bar(totals) {
  const value = rate(totals);
  const width = value == null ? 0 : Math.min(value, 1) * 100;
  const text = value == null ? '—' : percent.format(value);
  const tip = value == null ? 'Sem expediente cadastrado'
    : `${text} ocupado · ${hours(totals.booked)} reservadas de ${hours(available(totals))} disponíveis`;
  return element('td', {class: 'occupancy-cell', title: tip},
    element('span', {class: 'occupancy-bar', 'aria-hidden': 'true'},
      element('span', {class: value != null && value > 1 ? 'over' : null, style: `width:${width.toFixed(1)}%`})),
    element('span', {class: 'occupancy-value'}, text));
}

function table(caption, firstColumn, items) {
  const head = [firstColumn, 'Disponível', 'Reservado', 'Ocupação', 'Atendimentos', 'Faltas', 'Cancelados', 'Faturado'];
  return element('div', {class: 'report-scroll'}, element('table', {class: 'report-table'},
    element('caption', {}, caption),
    element('thead', {}, element('tr', {}, head.map((name) => element('th', {scope: 'col'}, name)))),
    element('tbody', {}, items.map(({name, totals}) => element('tr', {},
      element('th', {scope: 'row'}, name),
      element('td', {}, hours(available(totals))),
      element('td', {}, hours(totals.booked)),
      bar(totals),
      element('td', {}, String(totals.appointments)),
      element('td', {}, String(totals.no_show)),
      element('td', {}, String(totals.cancelled)),
      element('td', {}, currency.format(totals.revenue / 100)),
    ))),
  ));
}

function tiles(total) {
  const value = rate(total);
  const items = [
    ['Ocupação', value == null ? '—' : percent.format(value), `${hours(total.booked)} reservadas de ${hours(available(total))} disponíveis`],
    ['Atendimentos', String(total.appointments), `${total.completed} concluídos · ${total.no_show} faltas`],
    ['Cancelados', String(total.cancelled), 'agendamentos cancelados no período'],
    ['Faturado', currency.format(total.revenue / 100), `previsto ${currency.format(total.expected / 100)} (agendados e concluídos)`],
  ];
  return element('div', {class: 'report-tiles'}, items.map(([label, number, hint]) => (
    element('div', {class: 'report-tile'}, element('span', {}, label), element('strong', {}, number), element('small', {}, hint))
  )));
}

const csvCell = (value) => {
  const text = String(value);
  return /[";\n]/.test(text) ? `"${text.replaceAll('"', '""')}"` : text;
};

function exportCsv(report, data, filters, names) {
  const head = ['Data', 'Dia da semana', 'Profissional', 'Horas de expediente', 'Horas bloqueadas', 'Horas disponíveis',
    'Horas reservadas', 'Ocupação (%)', 'Atendimentos', 'Concluídos', 'Faltas', 'Cancelados', 'Faturado (R$)', 'Previsto (R$)'];
  const lines = [head];
  for (const row of data.rows) {
    const totals = add(emptyTotals(), row);
    const value = rate(totals);
    lines.push([
      formatDay(row.day), weekdays[weekdayOf(row.day)], names.get(row.professional_id) ?? 'Profissional removido',
      decimal.format(totals.open / 60), decimal.format(totals.blocked / 60), decimal.format(available(totals) / 60),
      decimal.format(totals.booked / 60), value == null ? '' : decimal.format(value * 100),
      totals.appointments, totals.completed, totals.no_show, totals.cancelled,
      decimal.format(totals.revenue / 100), decimal.format(totals.expected / 100),
    ]);
  }
  // Excel em português: separador ";" e BOM para os acentos.
  const body = '﻿' + lines.map((line) => line.map(csvCell).join(';')).join('\r\n');
  const url = URL.createObjectURL(new Blob([body], {type: 'text/csv;charset=utf-8'}));
  const suffix = filters.professional ? `-${(names.get(filters.professional) ?? '').toLowerCase().replace(/[^a-z0-9]+/g, '-')}` : '';
  const anchor = element('a', {href: url, download: `ocupacao-${report.range_start}-a-${data.last}${suffix}.csv`});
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

export async function renderOccupancy(target, {base, signal, professionals = [], staff = ['Barbeiro', 'barbeiros']}) {
  const options = presets();
  const filters = {preset: 'month', first: options.month[1], last: options.month[2], professional: '', group: 'day'};
  const compareState = {split: 'professional', measure: 'appointments'};
  const presetControl = select([...Object.entries(options).map(([key, [label]]) => [key, label]), ['custom', 'Personalizado']],
    {name: 'preset'}, filters.preset);
  const firstControl = element('input', {type: 'date', name: 'from', value: filters.first, required: true});
  const lastControl = element('input', {type: 'date', name: 'to', value: filters.last, required: true});
  const personControl = select([['', `Todos os ${staff[1]}`], ...professionals.map(({id, name}) => [id, name])],
    {name: 'professional'}, '');
  const groupControl = select([['day', 'Dia'], ['week', 'Semana'], ['month', 'Mês']], {name: 'group'}, 'day');
  const generate = button('Gerar relatório');
  const csv = button('Baixar planilha (CSV)', true);
  const print = button('Imprimir / salvar PDF', true);
  const status = statusMessage();
  const result = element('div', {class: 'stack'});
  let report = null;
  let current = 0;

  presetControl.addEventListener('change', () => {
    const chosen = options[presetControl.value];
    if (chosen) {
      firstControl.value = chosen[1];
      lastControl.value = chosen[2];
      void load();
    }
  });
  for (const control of [firstControl, lastControl]) {
    control.addEventListener('change', () => { presetControl.value = 'custom'; });
  }
  personControl.addEventListener('change', () => { filters.professional = personControl.value; draw(); });
  groupControl.addEventListener('change', () => { filters.group = groupControl.value; draw(); });
  generate.addEventListener('click', () => void load());

  const section = element('section', {class: 'panel occupancy-report'});

  function draw() {
    if (!report) return;
    const data = summarize(report, filters);
    const names = new Map(report.professionals.map(({id, name}) => [id, name]));
    const who = filters.professional ? names.get(filters.professional) ?? '' : `todos os ${staff[1]}`;
    const groupName = {day: 'dia', week: 'semana', month: 'mês'}[filters.group];
    csv.onclick = () => exportCsv(report, data, filters, names);
    print.onclick = () => printReport(section);
    const periodRows = data.periods.length > 120 && filters.group === 'day'
      ? [notice('Período longo: agrupe por semana ou mês para ver a tabela por período.')]
      : [table(`Ocupação por ${groupName}`, filters.group === 'day' ? 'Dia' : filters.group === 'week' ? 'Semana' : 'Mês', data.periods)];
    section.replaceChildren(
      element('h2', {}, 'Relatório de ocupação'),
      muted(`${formatDay(report.range_start)} a ${formatDay(data.last)} · ${who}`),
      tiles(data.total),
      comparison(report, {professional: filters.professional, staff, state: compareState}),
      ...periodRows,
      filters.professional ? null : table(`Ocupação por ${staff[0].toLowerCase()}`, staff[0], data.team),
      table('Ocupação por dia da semana', 'Dia da semana', data.byWeekday),
      muted('Disponível = expediente semanal cadastrado menos bloqueios. Reservado = agendamentos não cancelados (inclui faltas), contados no dia em que começam. O expediente usado é o cadastrado hoje.'),
    );
    result.replaceChildren(section);
  }

  async function load() {
    const first = firstControl.value;
    const last = lastControl.value;
    if (!first || !last || last < first) {
      status.className = 'status-message error';
      status.textContent = 'Escolha um período válido: a data final não pode ser anterior à inicial.';
      return;
    }
    const request = ++current;
    generate.disabled = true;
    status.className = 'status-message';
    status.textContent = 'Carregando…';
    try {
      const query = new URLSearchParams({from: first, to: shift(last, 1)});
      const next = await api(`${base}/occupancy?${query}`, {signal});
      if (signal?.aborted || request !== current) return;
      report = next;
      status.textContent = '';
      draw();
    } catch (error) {
      if (signal?.aborted) return;
      status.className = 'status-message error';
      status.textContent = error?.status === 422 ? 'Escolha um período de até 366 dias.'
        : error instanceof UserMessage ? error.message : 'Não foi possível gerar o relatório.';
    } finally {
      generate.disabled = false;
    }
  }

  target.replaceChildren(
    panel('Ocupação da agenda',
      muted('Veja como a agenda está sendo preenchida em qualquer período e baixe o relatório.'),
      element('div', {class: 'form-grid report-filters'},
        field('Período', presetControl), field('De', firstControl), field('Até', lastControl),
        field(staff[0], personControl), field('Agrupar por', groupControl)),
      element('div', {class: 'form-actions'}, generate, csv, print),
      status),
    result,
  );
  await load();
}
