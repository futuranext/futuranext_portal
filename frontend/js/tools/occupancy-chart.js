// Comparativo mensal da aba Ocupação: colunas por mês, divididas por profissional ou serviço.
import {element, field, muted, select} from '../ui.js';

const SVG = 'http://www.w3.org/2000/svg';
// Paleta categórica validada (ordem fixa, nunca reciclada); o 7º grupo vira "Outros" em cinza.
const SERIES = ['#257de0', '#f47230', '#00b894', '#f2a600', '#ee7fac', '#008a17'];
const OTHER = '#8a9a93';
const SINGLE = '#087554';
const monthNames = ['jan', 'fev', 'mar', 'abr', 'mai', 'jun', 'jul', 'ago', 'set', 'out', 'nov', 'dez'];
const monthShort = {format: (date) => `${monthNames[date.getUTCMonth()]}/${String(date.getUTCFullYear()).slice(2)}`};
const monthLong = new Intl.DateTimeFormat('pt-BR', {timeZone: 'UTC', month: 'long', year: 'numeric'});
const currency = new Intl.NumberFormat('pt-BR', {style: 'currency', currency: 'BRL', maximumFractionDigits: 0});
const integer = new Intl.NumberFormat('pt-BR', {maximumFractionDigits: 0});
const compact = new Intl.NumberFormat('pt-BR', {notation: 'compact', maximumFractionDigits: 1});

const MEASURES = {
  appointments: {label: 'Atendimentos', value: (row) => row.appointments, format: (v) => integer.format(v), axis: (v) => compact.format(v)},
  expected: {label: 'Faturamento previsto', value: (row) => row.expected_amount_cents / 100, format: (v) => currency.format(v), axis: (v) => `R$ ${compact.format(v)}`},
  completed: {label: 'Faturado (concluídos)', value: (row) => row.completed_amount_cents / 100, format: (v) => currency.format(v), axis: (v) => `R$ ${compact.format(v)}`},
  hours: {label: 'Horas reservadas', value: (row) => row.booked_minutes / 60, format: (v) => `${integer.format(v)}h`, axis: (v) => `${compact.format(v)}h`},
};

function svg(tag, attributes = {}, ...children) {
  const node = document.createElementNS(SVG, tag);
  for (const [name, value] of Object.entries(attributes)) if (value != null) node.setAttribute(name, String(value));
  node.append(...children.filter((child) => child != null));
  return node;
}

function niceMax(value) {
  if (value <= 0) return 1;
  const power = 10 ** Math.floor(Math.log10(value));
  const step = [1, 2, 2.5, 5, 10].find((item) => item * power * 4 >= value) * power;
  return Math.ceil(value / step) * step;
}

// Coluna com topo arredondado (4px) e base reta, crescendo da linha de base.
function column(x, y, width, height, color) {
  const radius = Math.min(4, width / 2, height);
  const bottom = y + height;
  const path = `M${x},${bottom} V${y + radius} Q${x},${y} ${x + radius},${y} H${x + width - radius} Q${x + width},${y} ${x + width},${y + radius} V${bottom} Z`;
  return svg('path', {d: path, fill: color});
}

function months(first, end) {
  const keys = [];
  const cursor = new Date(`${first.slice(0, 7)}-01T00:00:00Z`);
  while (cursor.toISOString().slice(0, 10) < end) {
    keys.push(cursor.toISOString().slice(0, 7));
    cursor.setUTCMonth(cursor.getUTCMonth() + 1);
  }
  return keys;
}

// Monta {meses, séries, valores[série][mês]}: até 6 séries pelo total; o restante vira "Outros".
function dataset(report, professional, split, measure) {
  const keys = months(report.range_start, report.range_end);
  const pick = MEASURES[measure].value;
  const names = split === 'service'
    ? new Map((report.services ?? []).map(({id, name}) => [id, name]))
    : new Map(report.professionals.map(({id, name}) => [id, name]));
  const totals = new Map();
  const cells = new Map();
  for (const row of report.service_rows ?? []) {
    if (professional && row.professional_id !== professional) continue;
    const id = split === 'total' ? 'total' : split === 'service' ? row.service_id : row.professional_id;
    const month = row.day.slice(0, 7);
    const value = pick(row);
    totals.set(id, (totals.get(id) ?? 0) + value);
    const key = `${id}|${month}`;
    cells.set(key, (cells.get(key) ?? 0) + value);
  }
  const ranked = [...totals.entries()].sort((a, b) => b[1] - a[1]).map(([id]) => id);
  const shown = ranked.length > SERIES.length + 1 ? ranked.slice(0, SERIES.length) : ranked;
  const rest = ranked.filter((id) => !shown.includes(id));
  // A cor segue a entidade pela ordem do cadastro, não pelo ranking: filtrar não repinta.
  const order = [...names.keys()];
  const colorOf = (id) => {
    if (split === 'total') return SINGLE;
    const index = order.indexOf(id);
    return SERIES[(index < 0 ? order.length : index) % SERIES.length];
  };
  const series = shown.map((id) => ({
    id, name: split === 'total' ? 'Total' : names.get(id) ?? (split === 'service' ? 'Serviço removido' : 'Profissional removido'),
    color: colorOf(id), values: keys.map((month) => cells.get(`${id}|${month}`) ?? 0),
  }));
  if (rest.length) {
    series.push({id: 'other', name: `Outros (${rest.length})`, color: OTHER,
      values: keys.map((month) => rest.reduce((sum, id) => sum + (cells.get(`${id}|${month}`) ?? 0), 0))});
  }
  return {keys, series};
}

function chart(data, measure, tooltip) {
  const {keys, series} = data;
  const spec = MEASURES[measure];
  const width = 960;
  const height = 320;
  const left = 64;
  const right = 12;
  const top = 24;
  const bottom = 36;
  const plotW = width - left - right;
  const plotH = height - top - bottom;
  const max = niceMax(Math.max(0, ...series.flatMap(({values}) => values)));
  const scale = (value) => (value / max) * plotH;
  const band = plotW / Math.max(keys.length, 1);
  const gap = 2;
  const barW = Math.max(3, Math.min(24, (band * 0.7) / series.length - gap));
  const groupW = series.length * barW + (series.length - 1) * gap;
  const root = svg('svg', {viewBox: `0 0 ${width} ${height}`, class: 'compare-chart', role: 'img',
    'aria-label': `${spec.label} por mês`});

  for (let step = 0; step <= 4; step += 1) {
    const value = (max / 4) * step;
    const y = top + plotH - scale(value);
    root.append(svg('line', {x1: left, x2: width - right, y1: y, y2: y, class: step ? 'grid' : 'baseline'}));
    root.append(svg('text', {x: left - 8, y: y + 4, 'text-anchor': 'end', class: 'tick'}, spec.axis(value)));
  }
  keys.forEach((month, index) => {
    const center = left + band * index + band / 2;
    const date = new Date(`${month}-01T00:00:00Z`);
    root.append(svg('text', {x: center, y: height - 12, 'text-anchor': 'middle', class: 'tick'}, monthShort.format(date)));
    series.forEach((item, position) => {
      const value = item.values[index];
      const x = center - groupW / 2 + position * (barW + gap);
      const barH = scale(value);
      const mark = value > 0 ? column(x, top + plotH - barH, barW, barH, item.color) : null;
      // Área de toque maior que a coluna, com dica ao passar o mouse ou focar.
      const hit = svg('rect', {x: x - gap / 2, y: top, width: barW + gap, height: plotH, class: 'hit', tabindex: 0,
        'aria-label': `${item.name}, ${monthLong.format(date)}: ${spec.format(value)}`});
      const show = () => tooltip.show(hit, `${monthLong.format(date)}`, item.name, spec.format(value), item.color);
      hit.addEventListener('mouseenter', show);
      hit.addEventListener('focus', show);
      hit.addEventListener('mouseleave', tooltip.hide);
      hit.addEventListener('blur', tooltip.hide);
      root.append(svg('g', {}, mark, hit));
      // Rótulo direto só com uma série (o total de cada mês).
      if (series.length === 1 && value > 0 && keys.length <= 13) {
        root.append(svg('text', {x: x + barW / 2, y: top + plotH - barH - 6, 'text-anchor': 'middle', class: 'value'}, spec.axis(value)));
      }
    });
  });
  return root;
}

function makeTooltip(holder) {
  const box = element('div', {class: 'compare-tooltip', role: 'status', hidden: true});
  holder.append(box);
  return {
    show(target, title, name, value, color) {
      box.replaceChildren(element('strong', {}, title),
        element('span', {}, element('i', {style: `background:${color}`}), `${name}: ${value}`));
      box.hidden = false;
      const area = holder.getBoundingClientRect();
      const mark = target.getBoundingClientRect();
      const x = Math.min(Math.max(mark.left - area.left + mark.width / 2, 80), area.width - 80);
      box.style.left = `${x}px`;
      box.style.top = `${Math.max(mark.top - area.top, 0)}px`;
    },
    hide() { box.hidden = true; },
  };
}

function legend(series) {
  if (series.length < 2) return null;
  return element('ul', {class: 'compare-legend'}, series.map(({name, color}) => (
    element('li', {}, element('i', {style: `background:${color}`, 'aria-hidden': 'true'}), name)
  )));
}

function dataTable(data, measure) {
  const spec = MEASURES[measure];
  const head = ['', ...data.keys.map((month) => monthShort.format(new Date(`${month}-01T00:00:00Z`))), 'Total'];
  return element('details', {class: 'compare-table'}, element('summary', {}, 'Ver os números do gráfico'),
    element('div', {class: 'report-scroll'}, element('table', {class: 'report-table'},
      element('thead', {}, element('tr', {}, head.map((name) => element('th', {scope: 'col'}, name)))),
      element('tbody', {}, data.series.map(({name, values}) => element('tr', {},
        element('th', {scope: 'row'}, name),
        values.map((value) => element('td', {}, spec.format(value))),
        element('td', {}, spec.format(values.reduce((sum, value) => sum + value, 0))),
      ))))));
}

export function comparison(report, {professional = '', staff = ['Barbeiro', 'barbeiros'], state}) {
  const splitControl = select([['total', 'Total do mês'], ['professional', `Por ${staff[0].toLowerCase()}`], ['service', 'Por serviço']],
    {name: 'split'}, state.split);
  const measureControl = select(Object.entries(MEASURES).map(([key, {label}]) => [key, label]), {name: 'measure'}, state.measure);
  const body = element('div', {class: 'compare-body'});
  const section = element('div', {class: 'stack compare'},
    element('h3', {}, 'Comparativo por mês'),
    element('div', {class: 'form-grid report-filters'}, field('Comparar', splitControl), field('Medida', measureControl)),
    body);

  function draw() {
    const data = dataset(report, professional, state.split, state.measure);
    const holder = element('div', {class: 'compare-plot'});
    const tooltip = makeTooltip(holder);
    holder.prepend(chart(data, state.measure, tooltip));
    const few = data.keys.length < 2
      ? muted('Para comparar meses, escolha um período maior, como "Últimos 6 meses" ou "Este ano".') : null;
    const empty = data.series.length ? null : muted('Nenhum atendimento no período.');
    body.replaceChildren(...[few, empty, legend(data.series), holder, data.series.length ? dataTable(data, state.measure) : null].filter(Boolean));
  }
  splitControl.addEventListener('change', () => { state.split = splitControl.value; draw(); });
  measureControl.addEventListener('change', () => { state.measure = measureControl.value; draw(); });
  draw();
  return section;
}
