// Fase 3 do Clinic Manager: comandas e caixa, estoque com lotes, despesas, taxas e relatórios.
import {api, ApiError, resource} from '../../client.js';
import {
  actionForm, button, checkField, combobox, definitionList, element, field, inputField, panel, runAction, select, statusMessage, UserMessage,
} from '../../ui.js';
import {invoicePanel} from './growth.js';
import {activeOnly, badge, centsInput, clinicDialog, dateLabel, formatPhone, hour, localSearch, money, options, percent, shiftDate, table, toCents, today} from './common.js';

export const methodLabel = {dinheiro: 'Dinheiro', pix: 'Pix', debito: 'Cartão de débito', credito: 'Cartão de crédito',
  credito_parcelado: 'Crédito parcelado', outro: 'Outro', saldo_cliente: 'Saldo do cliente', vale_presente: 'Vale-presente'};
// Formas com taxa configurável (saldo do cliente e vale-presente não têm taxa).
const methods = Object.entries(methodLabel).filter(([key]) => key !== 'saldo_cliente' && key !== 'vale_presente');
const unitLabel = {un: 'unidade', ml: 'ml', g: 'g', cx: 'caixa', fr: 'frasco'};
const usageLabel = {use: 'Uso nos atendimentos', sale: 'Venda', both: 'Uso e venda'};
const movementLabel = {entry: 'Entrada', use: 'Consumo', sale: 'Venda', adjust: 'Ajuste', loss: 'Perda'};
const categories = [['aluguel', 'Aluguel'], ['pessoal', 'Pessoal'], ['produtos', 'Produtos'], ['equipamentos', 'Equipamentos'],
  ['marketing', 'Marketing'], ['impostos', 'Impostos'], ['servicos', 'Serviços'], ['outros', 'Outros']];
const categoryLabel = Object.fromEntries(categories);
const isoDay = (value) => (value ? dateLabel(`${value}T12:00:00Z`) : '—');

// Mensagens específicas para os conflitos de cada ação (o cliente HTTP só devolve o código).
async function attempt(action, messages) {
  try {
    return await action();
  } catch (error) {
    if (error instanceof ApiError && messages[error.status]) throw new UserMessage(messages[error.status]);
    throw error;
  }
}

// --- Comandas ----------------------------------------------------------------------------------

async function saleEditor(base, sale, model, products, signal, refresh) {
  const path = `${base}/sales/${resource(sale.id)}`;
  const open = sale.status === 'open';
  const status = statusMessage();
  const change = (suffix, method, body, message, messages = {}) => attempt(async () => {
    await api(`${path}${suffix}`, {method, body, signal});
    await refresh(sale.id);
    return message;
  }, messages);

  const items = table(['Item', 'Profissional', 'Qtd.', 'Valor', ''], sale.items.map((item) => {
    const remove = button('Remover', true);
    remove.addEventListener('click', runAction(remove, status, () => change(`/items/${resource(item.id)}`, 'DELETE', undefined, null)));
    const later = item.prepaid_sessions ? ` · ${item.prepaid_sessions} para depois (pré-venda)` : '';
    return [`${item.description}${later}`, item.professional || '—', String(item.quantity), money(item.quantity * item.unit_price_cents), open ? remove : ''];
  }), 'Nenhum item.');
  const payments = table(['Forma', 'Parcelas', 'Valor', ''], sale.payments.map((payment) => {
    const remove = button('Remover', true);
    remove.addEventListener('click', runAction(remove, status, () => change(`/payments/${resource(payment.id)}`, 'DELETE', undefined, null)));
    return [methodLabel[payment.method], String(payment.installments), money(payment.amount_cents), open ? remove : ''];
  }), 'Nenhum pagamento.');

  const content = [
    definitionList([['Cliente', sale.client_name || 'Sem cliente'], ['Aberta em', `${dateLabel(sale.created_at)} ${hour(sale.created_at)}`],
      ['Subtotal', money(sale.gross_cents)], ['Desconto', money(sale.discount_cents)], ['Total', money(sale.total_cents)],
      ['Pago', money(sale.paid_cents)], ['Em aberto', money(sale.due_cents)],
      ...(sale.client_balance_cents ? [['Saldo do cliente', sale.client_balance_cents > 0
        ? `${money(sale.client_balance_cents)} de crédito` : `${money(-sale.client_balance_cents)} em dívida`]] : [])]),
    element('h3', {}, 'Itens'), items,
  ];
  if (open) {
    const kind = select([['procedure', 'Procedimento'], ['product', 'Produto'], ['package', 'Pacote do cliente'],
      ...(sale.client_id ? [['subscription', 'Mensalidade do clube']] : []), ['gift_card', 'Vale-presente']], {'aria-label': 'Tipo do item'}, 'procedure');
    // Vale-presente: valor, para quem e validade (opcional).
    const giftAmount = element('input', {inputmode: 'decimal', placeholder: 'Valor (R$)', 'aria-label': 'Valor do vale-presente', class: 'clinic-qty'});
    const giftRecipient = element('input', {maxlength: 120, placeholder: 'Para quem (opcional)', 'aria-label': 'Nome do presenteado'});
    const giftExpires = element('input', {type: 'date', 'aria-label': 'Validade do vale (opcional)', title: 'Validade (opcional)'});
    const giftFields = element('span', {class: 'clinic-inline'}, giftAmount, giftRecipient, giftExpires);
    let subscriptions = null;
    const target = select([], {'aria-label': 'Item'});
    // Busca digitável do procedimento, produto, pacote ou mensalidade (sem rolar a lista inteira).
    let itemList = [];
    const targetBox = combobox(target, {placeholder: 'Digite para buscar o item', minLength: 1, source: localSearch(() => itemList)});
    targetBox.classList.add('clinic-pick');
    const professional = select([['', 'Sem profissional'], ...options(activeOnly(model.professionals))], {'aria-label': 'Profissional'});
    const quantity = element('input', {type: 'number', min: 1, max: 1000, value: 1, 'aria-label': 'Quantidade', class: 'clinic-qty'});
    // Pré-venda: das sessões compradas, quantas ficam pagas para depois (viram crédito de sessões ao fechar).
    const later = element('input', {type: 'number', min: 0, max: 60, value: 0, 'aria-label': 'Sessões para depois (pré-venda)'});
    const laterLabel = element('label', {class: 'clinic-later', title: 'Pré-venda: ficam pagas e são baixadas quando o cliente voltar'}, 'das quais para depois (pré-venda):', later);
    // Sessão já paga (pacote ou pré-venda) do cliente para este procedimento: baixa automática.
    const usePaid = element('input', {type: 'checkbox', checked: true});
    const usePaidLabel = element('label', {class: 'check'}, usePaid, '');
    let paidSessions = null;
    let packages = [];
    let clientPackages = null;
    async function paidFor() {
      paidSessions = null;
      if (kind.value === 'procedure' && sale.client_id && target.value) {
        clientPackages ??= await api(`${base}/clients/${resource(sale.client_id)}/packages`, {signal}).catch(() => []);
        const today = new Date().toISOString().slice(0, 10);
        paidSessions = clientPackages.filter((item) => item.status === 'active' && item.sessions_left > 0
          && item.procedure_id === target.value && (!item.expires_on || item.expires_on >= today))
          .sort((a, b) => (a.expires_on ?? '9999').localeCompare(b.expires_on ?? '9999'))[0] ?? null;
      }
      usePaidLabel.hidden = !paidSessions;
      if (paidSessions) {
        usePaid.checked = true;
        usePaidLabel.lastChild.textContent = ` usar sessão já paga (${paidSessions.sessions_left} livre${paidSessions.sessions_left > 1 ? 's' : ''}${paidSessions.sale_id ? ', pré-venda' : ', pacote'})`;
      }
      laterLabel.hidden = kind.value !== 'procedure' || !sale.client_id || (paidSessions && usePaid.checked);
    }
    usePaid.addEventListener('change', () => { laterLabel.hidden = usePaid.checked; });
    const fill = () => {
      const list = kind.value === 'gift_card' ? [] : kind.value === 'subscription'
        ? (subscriptions ?? []).filter((item) => item.status === 'active').map((item) => [item.id,
          `${item.plan} · ${money(item.price_cents)}${item.paid_this_month ? ' · mês já pago' : ''}`])
        : kind.value === 'procedure' ? options(activeOnly(model.procedures), (item) => `${item.name} · ${money(item.price_cents)}`)
        : kind.value === 'product' ? options(products.filter((item) => item.active && item.usage !== 'use'), (item) => `${item.name} · ${money(item.sale_price_cents)} · estoque ${item.stock}`)
          : packages.filter((item) => item.status === 'active').map((item) => [item.id, `${item.procedure} · ${item.sessions_total} sessões · ${money(item.price_cents)}`]);
      itemList = list;
      target.replaceChildren(...[['', list.length ? 'Selecione' : 'Nada disponível'], ...list].map(([value, label]) => element('option', {value}, label)));
      target.value = '';
      quantity.hidden = !['procedure', 'product'].includes(kind.value);
      targetBox.hidden = kind.value === 'gift_card';
      giftFields.hidden = kind.value !== 'gift_card';
      professional.hidden = kind.value === 'gift_card' || kind.value === 'subscription';
      void paidFor();
    };
    target.addEventListener('change', () => void paidFor());
    kind.addEventListener('change', async () => {
      if (kind.value === 'package' && sale.client_id && !packages.length) {
        packages = await api(`${base}/clients/${resource(sale.client_id)}/packages`, {signal}).catch(() => []);
      }
      if (kind.value === 'subscription' && subscriptions === null) {
        subscriptions = await api(`${base}/clients/${resource(sale.client_id)}/subscriptions`, {signal}).catch(() => []);
      }
      fill();
    });
    fill();
    const add = button('Incluir item');
    add.addEventListener('click', runAction(add, status, () => {
      if (kind.value === 'gift_card') {
        if (toCents(giftAmount.value) < 100) throw new UserMessage('Informe o valor do vale (a partir de R$ 1,00).');
        return change('/items', 'POST', {kind: 'gift_card', gift_amount_cents: toCents(giftAmount.value),
          recipient_name: giftRecipient.value.trim(), gift_expires_on: giftExpires.value || null}, null,
        {422: 'Confira o valor e a validade do vale-presente (a validade precisa ser futura).'});
      }
      if (!target.value) throw new UserMessage('Escolha o item.');
      if (kind.value === 'subscription') {
        return change('/items', 'POST', {kind: 'subscription', subscription_id: target.value}, null,
          {409: 'A mensalidade deste mês já foi cobrada ou a assinatura não está ativa.'});
      }
      const id = {procedure: 'procedure_id', product: 'product_id', package: 'package_id'}[kind.value];
      const usingPaid = kind.value === 'procedure' && paidSessions && usePaid.checked;
      const prepaid = kind.value === 'procedure' && !usingPaid ? Number(later.value) || 0 : 0;
      if (prepaid > Number(quantity.value)) throw new UserMessage('As sessões para depois não podem passar da quantidade.');
      clientPackages = null;
      return change('/items', 'POST', {kind: kind.value, [id]: target.value, professional_id: professional.value || null,
        quantity: kind.value === 'package' ? 1 : Number(quantity.value), prepaid_sessions: prepaid,
        session_package_id: usingPaid ? paidSessions.id : null}, null,
      {409: 'Item indisponível: produto fora de venda, pacote já cobrado, de outro cliente ou sem sessões livres.'});
    }));
    content.push(element('div', {class: 'form-actions'}, kind, targetBox, giftFields, quantity, laterLabel, usePaidLabel, professional, add));

    const discount = element('input', {inputmode: 'decimal', value: centsInput(sale.discount_cents), 'aria-label': 'Desconto em reais', class: 'clinic-qty'});
    const applyDiscount = button('Aplicar desconto', true);
    applyDiscount.addEventListener('click', runAction(applyDiscount, status, () => change('/discount', 'PUT',
      {discount_cents: toCents(discount.value), notes: sale.notes}, 'Desconto aplicado.', {422: 'O desconto não pode passar do subtotal.'})));
    content.push(element('div', {class: 'form-actions'}, element('span', {}, 'Desconto (R$)'), discount, applyDiscount));
  }
  content.push(element('h3', {}, 'Pagamentos'), payments);
  if (open) {
    const creditUsed = sale.payments.filter((item) => item.method === 'saldo_cliente').reduce((total, item) => total + item.amount_cents, 0);
    const creditLeft = (sale.client_balance_cents ?? 0) - creditUsed;
    const choices = [...methods, ['vale_presente', 'Vale-presente'], ...(creditLeft > 0 ? [['saldo_cliente', `Saldo do cliente (${money(creditLeft)})`]] : [])];
    const method = select(choices, {'aria-label': 'Forma de pagamento'}, 'pix');
    const amount = element('input', {inputmode: 'decimal', value: centsInput(Math.max(sale.due_cents, 0)), 'aria-label': 'Valor', class: 'clinic-qty'});
    const parcels = element('input', {type: 'number', min: 1, max: 24, value: 1, 'aria-label': 'Parcelas', class: 'clinic-qty'});
    const parcelsLabel = element('label', {class: 'check'}, parcels, 'parcela(s)');
    const code = element('input', {maxlength: 8, placeholder: 'Código do vale', 'aria-label': 'Código do vale-presente', class: 'clinic-code'});
    const toggle = () => { parcelsLabel.hidden = !method.value.startsWith('credito'); code.hidden = method.value !== 'vale_presente'; };
    method.addEventListener('change', toggle);
    toggle();
    const pay = button('Registrar pagamento');
    pay.addEventListener('click', runAction(pay, status, () => {
      if (method.value === 'vale_presente' && code.value.trim().length !== 8) throw new UserMessage('Informe o código de 8 letras e números do vale.');
      return change('/payments', 'POST', {method: method.value, amount_cents: toCents(amount.value),
        installments: method.value.startsWith('credito') ? Number(parcels.value) : 1,
        ...(method.value === 'vale_presente' ? {gift_card_code: code.value.trim().toUpperCase()} : {})}, null,
      {404: 'Vale-presente não encontrado.', 409: 'Este vale está cancelado, vencido ou ainda não foi liberado.',
        422: method.value === 'saldo_cliente' ? 'O valor passa do crédito do cliente ou do que falta pagar.'
          : method.value === 'vale_presente' ? 'O valor passa do saldo do vale ou do que falta pagar.' : 'O valor passa do que falta pagar.'});
    }));
    const close = button('Fechar comanda');
    close.addEventListener('click', runAction(close, status, () => change('/close', 'POST', undefined, 'Comanda fechada.',
      {409: 'Para fechar, inclua itens e registre pagamentos que somem o total. Confira também o estoque dos produtos.'})));
    const cancel = button('Cancelar comanda', true);
    cancel.addEventListener('click', runAction(cancel, status, () => {
      if (!window.confirm('Cancelar esta comanda? Itens e pagamentos lançados deixam de valer.')) return null;
      return change('/cancel', 'POST', undefined, 'Comanda cancelada.');
    }));
    content.push(element('div', {class: 'form-actions'}, method, code, amount, parcelsLabel, pay),
      element('div', {class: 'form-actions'}, close, cancel));
  }
  if (sale.status === 'closed' && sale.client_id) {
    const mail = button('Enviar recibo por e-mail', true);
    mail.addEventListener('click', runAction(mail, status, async () => {
      const result = await api(`${path}/email`, {method: 'POST', signal});
      return result.queued ? 'Recibo na fila de envio (vai só se o cliente autorizou e-mail).' : 'Recibo já enviado hoje.';
    }));
    content.push(element('div', {class: 'form-actions'}, mail));
  }
  if (sale.status === 'closed') content.push(await invoicePanel(base, sale, signal));
  content.push(status);
  const title = sale.status === 'open' ? 'Comanda aberta' : sale.status === 'closed' ? 'Comanda fechada' : 'Comanda cancelada';
  return panel(`${title}${sale.client_name ? ` · ${sale.client_name}` : ''}`, ...content);
}

function cashPanel(cash) {
  return panel(`Caixa de ${isoDay(cash.day)}`,
    element('div', {class: 'clinic-tiles'},
      tile('Recebido', money(cash.gross_cents)), tile('Taxas', money(cash.fees_cents)), tile('Líquido', money(cash.net_cents)),
      tile('Comandas fechadas', String(cash.sales)), tile('Comandas abertas', String(cash.open_sales))),
    table(['Forma', 'Comandas', 'Recebido', 'Taxas'], cash.methods.map((row) => [methodLabel[row.method], String(row.sales),
      money(row.amount), money(row.fees)]), 'Nenhum recebimento no dia.'));
}

function tile(label, value) {
  return element('div', {class: 'clinic-tile'}, element('span', {class: 'muted'}, label), element('strong', {}, value));
}

// Comanda do atendimento em janela, aberta pela agenda; ao fechar a janela a agenda é recarregada.
export async function openSaleDialog(base, appointmentId, {model, signal, onClose}) {
  const {dialog, title, body} = clinicDialog('Comanda', onClose);
  const show = (node) => {
    const heading = node.querySelector(':scope > h2');
    if (heading) { title.textContent = heading.textContent; heading.remove(); }
    node.classList.add('clinic-dialog-panel');
    body.replaceChildren(node);
  };
  try {
    const [products, sale] = await Promise.all([api(`${base}/products`, {signal}),
      attempt(() => api(`${base}/sales`, {method: 'POST', signal, body: {appointment_id: appointmentId}}),
        {409: 'Este atendimento foi cancelado ou marcado como falta.'})]);
    const refresh = async (id) => {
      const current = await api(`${base}/sales/${resource(id)}`, {signal});
      if (signal?.aborted || !dialog.open) return;
      show(await saleEditor(base, current, model, products, signal, refresh));
    };
    if (dialog.open) show(await saleEditor(base, sale, model, products, signal, refresh));
  } catch (error) {
    body.replaceChildren(element('p', {class: 'notice error', role: 'alert'},
      error instanceof UserMessage ? error.message : 'Não foi possível abrir a comanda.'));
  }
}

export async function salesView(base, model, view, signal) {
  const holder = element('div', {class: 'stack'});
  const products = await api(`${base}/products`, {signal});
  const refresh = async (focusId = null) => {
    const [open, cash] = await Promise.all([api(`${base}/sales?status=open`, {signal}), api(`${base}/cash`, {signal})]);
    if (signal?.aborted) return;
    const current = focusId ? await api(`${base}/sales/${resource(focusId)}`, {signal}) : null;
    const list = table(['Aberta em', 'Cliente', 'Total', 'Em aberto', ''], open.map((sale) => {
      const show = button('Abrir', true);
      show.addEventListener('click', () => void refresh(sale.id));
      return [`${dateLabel(sale.created_at)} ${hour(sale.created_at)}`, sale.client_name || 'Sem cliente', money(sale.total_cents), money(sale.due_cents), show];
    }), 'Nenhuma comanda aberta.');
    const search = element('input', {type: 'search', placeholder: 'Nome, celular ou CPF do cliente (opcional)', 'aria-label': 'Cliente da comanda'});
    const pick = select([['', 'Sem cliente (venda avulsa)']], {'aria-label': 'Cliente'});
    search.addEventListener('change', async () => {
      const found = search.value.trim().length >= 2 ? await api(`${base}/clients?${new URLSearchParams({search: search.value.trim()})}`, {signal}) : [];
      pick.replaceChildren(...[['', found.length ? 'Selecione o cliente' : 'Sem cliente (venda avulsa)'],
        ...found.map((item) => [item.id, `${item.full_name}${item.phone ? ` · ${formatPhone(item.phone)}` : ''}`])].map(([value, label]) => element('option', {value}, label)));
    });
    const create = button('Abrir comanda');
    const status = statusMessage();
    create.addEventListener('click', runAction(create, status, async () => {
      const sale = await api(`${base}/sales`, {method: 'POST', signal, body: {client_id: pick.value || null}});
      await refresh(sale.id);
      return null;
    }));
    holder.replaceChildren(...[
      cashPanel(cash),
      current ? await saleEditor(base, current, model, products, signal, refresh) : null,
      panel('Comandas abertas',
        element('p', {class: 'muted'}, 'A comanda de um atendimento é aberta pelo botão "Abrir comanda" no atendimento da agenda. Para venda de produto ou pacote sem atendimento, abra uma comanda avulsa.'),
        list,
        element('details', {class: 'clinic-disclosure'}, element('summary', {}, 'Nova comanda avulsa'),
          element('div', {class: 'form-actions'}, search, pick, create), status)),
    ].filter(Boolean));
  };
  await refresh();
  return holder;
}

// --- Estoque -----------------------------------------------------------------------------------

function productFields(item) {
  return [
    inputField('Nome', 'name', {required: true, maxlength: 120, value: item?.name ?? ''}),
    field('Uso', select(Object.entries(usageLabel), {name: 'usage'}, item?.usage ?? 'both')),
    field('Unidade', select(Object.entries(unitLabel), {name: 'unit'}, item?.unit ?? 'un')),
    inputField('Preço de venda (R$)', 'sale_price', {inputmode: 'decimal', value: centsInput(item?.sale_price_cents)}),
    inputField('Estoque mínimo', 'min_stock', {type: 'number', min: 0, value: item?.min_stock ?? 0}, 'Abaixo disso o produto aparece em "repor".'),
    inputField('Comissão na venda (%)', 'commission', {inputmode: 'decimal', value: String((item?.commission_bp ?? 0) / 100).replace('.', ',')}),
    checkField('Ativo', 'active', item?.active ?? true),
  ];
}

function productBody(data) {
  return {name: String(data.get('name')).trim(), usage: data.get('usage'), unit: data.get('unit'), sale_price_cents: toCents(data.get('sale_price')),
    min_stock: Number(data.get('min_stock') || 0), commission_bp: toCents(data.get('commission')), active: data.get('active') === 'on'};
}

async function productDetail(base, item, canEdit, signal, refresh) {
  const lots = await api(`${base}/products/${resource(item.id)}/lots`, {signal});
  const parts = [table(['Lote', 'Validade', 'Custo unit.', 'Saldo'], lots.map((lot) => [lot.lot_code || '—', isoDay(lot.expires_on),
    money(lot.unit_cost_cents), String(lot.quantity)]), 'Nenhum lote.')];
  if (canEdit) {
    parts.push(
      element('details', {class: 'clinic-disclosure'}, element('summary', {}, 'Registrar entrada (novo lote)'), actionForm([
        inputField('Quantidade', 'quantity', {type: 'number', min: 1, required: true}),
        inputField('Lote', 'lot_code', {maxlength: 60}), inputField('Validade', 'expires_on', {type: 'date'}),
        inputField('Custo unitário (R$)', 'unit_cost', {inputmode: 'decimal', value: '0,00'}),
      ], 'Registrar entrada', async (data) => {
        await api(`${base}/products/${resource(item.id)}/entries`, {method: 'POST', signal, body: {quantity: Number(data.get('quantity')),
          lot_code: String(data.get('lot_code')).trim(), expires_on: data.get('expires_on') || null, unit_cost_cents: toCents(data.get('unit_cost'))}});
        await refresh();
        return 'Entrada registrada.';
      })),
      lots.length ? element('details', {class: 'clinic-disclosure'}, element('summary', {}, 'Ajuste de contagem ou perda'), actionForm([
        field('Lote', select(lots.map((lot) => [lot.id, `${lot.lot_code || 'sem código'} · saldo ${lot.quantity}`]), {name: 'lot_id'}, lots[0]?.id ?? '')),
        field('Tipo', select([['adjust', 'Contagem (informar o saldo correto)'], ['loss', 'Perda (informar a quantidade perdida)']], {name: 'kind'}, 'adjust')),
        inputField('Quantidade', 'quantity', {type: 'number', min: 0, required: true}),
        inputField('Motivo', 'reason', {required: true, minlength: 2, maxlength: 200}),
      ], 'Registrar', (data) => attempt(async () => {
        await api(`${base}/products/${resource(item.id)}/adjust`, {method: 'POST', signal, body: {lot_id: data.get('lot_id'),
          kind: data.get('kind'), quantity: Number(data.get('quantity')), reason: String(data.get('reason')).trim()}});
        await refresh();
        return 'Estoque ajustado.';
      }, {409: 'A perda é maior que o saldo do lote.', 422: 'O saldo informado é igual ao atual.'}))) : null,
      element('details', {class: 'clinic-disclosure'}, element('summary', {}, 'Editar produto'), actionForm(productFields(item), 'Salvar produto', async (data) => {
        await api(`${base}/products/${resource(item.id)}`, {method: 'PUT', signal, body: productBody(data)});
        await refresh();
        return 'Produto salvo.';
      })));
  }
  return element('div', {class: 'stack compact'}, ...parts);
}

export async function stockView(base, model, canEdit, signal) {
  const holder = element('div', {class: 'stack'});
  const detail = element('div', {class: 'stack'});
  const refresh = async (openId = null) => {
    const [products, movements] = await Promise.all([api(`${base}/products`, {signal}), api(`${base}/stock/movements?limit=30`, {signal})]);
    if (signal?.aborted) return;
    const rows = products.map((item) => {
      const show = button('Lotes', true);
      show.addEventListener('click', async () => detail.replaceChildren(panel(item.name, await productDetail(base, item, canEdit, signal, () => refresh(item.id)))));
      const flags = [item.low_stock ? badge('Repor', 'warn') : null, item.expiring ? badge('Vence em 30 dias', 'warn') : null,
        item.active ? null : badge('Inativo', 'off')].filter(Boolean);
      return [element('strong', {}, item.name), usageLabel[item.usage], `${item.stock} ${unitLabel[item.unit]}`, isoDay(item.next_expiry),
        item.usage === 'use' ? '—' : money(item.sale_price_cents), element('span', {class: 'clinic-inline'}, ...flags), show];
    });
    const usable = products.filter((item) => item.active && item.usage !== 'sale');
    const use = actionForm([
      field('Produto', select([['', 'Selecione'], ...options(usable, (item) => `${item.name} · estoque ${item.stock} ${unitLabel[item.unit]}`)], {name: 'product_id', required: true})),
      inputField('Quantidade', 'quantity', {type: 'number', min: 1, required: true, value: 1}),
      inputField('Observação', 'reason', {maxlength: 200, placeholder: 'Ex.: sessão de Maria, 14h'}),
    ], 'Registrar consumo', (data) => attempt(async () => {
      await api(`${base}/stock/use`, {method: 'POST', signal, body: {product_id: data.get('product_id'), quantity: Number(data.get('quantity')),
        reason: String(data.get('reason')).trim()}});
      await refresh();
      return 'Consumo registrado.';
    }, {409: 'Estoque insuficiente para esta baixa.'}));
    holder.replaceChildren(
      panel('Estoque',
        element('p', {class: 'muted'}, 'O saldo sai sempre do lote que vence primeiro. Produtos vendidos na comanda baixam ao fechar a comanda.'),
        table(['Produto', 'Uso', 'Saldo', 'Próx. validade', 'Preço', 'Avisos', ''], rows, 'Nenhum produto cadastrado.'),
        canEdit ? element('details', {class: 'clinic-disclosure'}, element('summary', {}, 'Cadastrar produto'),
          actionForm(productFields(null), 'Cadastrar produto', async (data) => {
            await api(`${base}/products`, {method: 'POST', signal, body: productBody(data)});
            await refresh();
            return 'Produto cadastrado.';
          })) : null,
        element('details', {class: 'clinic-disclosure'}, element('summary', {}, 'Registrar consumo em atendimento'), use)),
      detail,
      panel('Últimas movimentações', table(['Data', 'Produto', 'Lote', 'Tipo', 'Qtd.', 'Motivo'], movements.map((row) => [
        `${dateLabel(row.created_at)} ${hour(row.created_at)}`, row.product, row.lot_code || '—', movementLabel[row.kind], String(row.quantity), row.reason || '—',
      ]), 'Nenhuma movimentação.')));
    if (openId) {
      const item = products.find((product) => product.id === openId);
      if (item) detail.replaceChildren(panel(item.name, await productDetail(base, item, canEdit, signal, () => refresh(item.id))));
    }
  };
  await refresh();
  return holder;
}

// --- Financeiro (administrador) ---------------------------------------------------------------

function expenseFields(item) {
  return [
    field('Categoria', select(categories, {name: 'category'}, item?.category ?? 'outros')),
    inputField('Descrição', 'description', {required: true, minlength: 2, maxlength: 160, value: item?.description ?? ''}),
    inputField('Fornecedor', 'supplier', {maxlength: 120, value: item?.supplier ?? ''}),
    inputField('Valor (R$)', 'amount', {inputmode: 'decimal', required: true, value: centsInput(item?.amount_cents)}),
    inputField('Vencimento', 'due_on', {type: 'date', required: true, value: item?.due_on ?? today()}),
    inputField('Pago em', 'paid_on', {type: 'date', value: item?.paid_on ?? ''}, 'Deixe em branco enquanto não for pago.'),
    checkField('Cancelada', 'cancelled', item?.cancelled ?? false),
  ];
}

function expenseBody(data) {
  return {category: data.get('category'), description: String(data.get('description')).trim(), supplier: String(data.get('supplier')).trim(),
    amount_cents: toCents(data.get('amount')), due_on: data.get('due_on'), paid_on: data.get('paid_on') || null, cancelled: data.get('cancelled') === 'on'};
}

function reportPanel(report) {
  const agenda = report.agenda;
  return element('div', {class: 'stack'},
    element('div', {class: 'clinic-tiles'},
      tile('Faturamento bruto', money(report.gross_cents)), tile('Descontos', money(report.discount_cents)),
      tile('Taxas de pagamento', money(report.fees_cents)), tile('Receita líquida', money(report.net_cents)),
      tile('Comissões', money(report.commissions_cents)), tile('Despesas pagas', money(report.expenses_paid_cents)),
      tile('Resultado', money(report.result_cents)), tile('Comandas fechadas', String(report.sales))),
    element('p', {class: 'muted'}, `Agenda no período: ${agenda.total} atendimento(s), ${agenda.completed} concluído(s), ${agenda.cancelled} cancelado(s), `
      + `${agenda.no_show} falta(s) (${percent(Math.round(report.no_show_rate * 10000))}). Produtos vendidos: ${money(report.products_cents)}.`),
    element('h3', {}, 'Comissões por profissional'),
    table(['Profissional', 'Itens', 'Base (após desconto e taxas)', 'Comissão'], report.by_professional.map((row) => [row.professional, String(row.items),
      money(row.base_cents), money(row.commission_cents)]), 'Nenhuma comissão no período.'),
    element('h3', {}, 'Faturamento por procedimento'),
    table(['Procedimento', 'Valor'], report.by_procedure.map((row) => [row.procedure, money(row.cents)]), 'Nenhum procedimento cobrado.'),
    element('h3', {}, 'Recebimentos por forma'),
    table(['Forma', 'Valor'], Object.entries(report.by_method).map(([key, value]) => [methodLabel[key], money(value)]), 'Nenhum recebimento.'),
    element('h3', {}, 'Estoque para repor ou perto do vencimento'),
    table(['Produto', 'Saldo', 'Mínimo', 'Próx. validade'], [...new Map([...report.low_stock, ...report.expiring_stock].map((item) => [item.id, item])).values()]
      .map((item) => [item.name, String(item.stock), String(item.min_stock), isoDay(item.next_expiry)]), 'Nada a repor.'),
    element('p', {class: 'muted'}, 'Aniversariantes, clientes sem retorno, taxa de retorno, horários e origem dos clientes ficam em Clientes › Relacionamento.'));
}

export async function financeView(base, signal) {
  const holder = element('div', {class: 'stack'});
  const period = {from: `${today().slice(0, 8)}01`, to: null};
  const refresh = async () => {
    const to = period.to ?? shiftDate(`${period.from.slice(0, 7)}-28`, 4).slice(0, 8) + '01';
    const query = new URLSearchParams({from: period.from, to});
    const [report, expenses, fees] = await Promise.all([
      attempt(() => api(`${base}/reports?${query}`, {signal}), {422: 'Escolha um período de 1 a 366 dias.'}),
      api(`${base}/expenses?${query}`, {signal}), api(`${base}/finance/fees`, {signal})]);
    if (signal?.aborted) return;
    const first = element('input', {type: 'date', value: period.from, 'aria-label': 'Início'});
    const last = element('input', {type: 'date', value: to, 'aria-label': 'Fim (exclusivo)'});
    const apply = button('Ver período', true);
    apply.addEventListener('click', () => { period.from = first.value; period.to = last.value; void refresh(); });
    const expenseRows = expenses.map((item) => {
      const state = item.cancelled ? badge('Cancelada', 'off') : item.paid_on ? badge(`Paga ${isoDay(item.paid_on)}`, 'ok')
        : item.due_on < today() ? badge('Vencida', 'warn') : badge('A pagar');
      return [isoDay(item.due_on), categoryLabel[item.category], item.description, item.supplier || '—', money(item.amount_cents), state,
        element('details', {class: 'clinic-disclosure'}, element('summary', {}, 'Editar'), actionForm(expenseFields(item), 'Salvar despesa', async (data) => {
          await api(`${base}/expenses/${resource(item.id)}`, {method: 'PUT', signal, body: expenseBody(data)});
          await refresh();
          return 'Despesa salva.';
        }))];
    });
    holder.replaceChildren(
      panel('Resultado do período', element('div', {class: 'form-actions'}, first, element('span', {}, 'até'), last, apply), reportPanel(report)),
      panel('Despesas',
        element('p', {class: 'muted'}, 'Mostra as do período e as vencidas ainda não pagas. O resultado considera as despesas pagas no período.'),
        table(['Vencimento', 'Categoria', 'Descrição', 'Fornecedor', 'Valor', 'Situação', ''], expenseRows, 'Nenhuma despesa.'),
        element('details', {class: 'clinic-disclosure'}, element('summary', {}, 'Lançar despesa'), actionForm(expenseFields(null), 'Lançar despesa', async (data, form) => {
          await api(`${base}/expenses`, {method: 'POST', signal, body: expenseBody(data)});
          form.reset();
          await refresh();
          return 'Despesa lançada.';
        }))),
      panel('Taxas das formas de pagamento',
        element('p', {class: 'muted'}, 'Percentual cobrado pela maquininha ou banco. Vale para os pagamentos registrados depois da alteração e é descontado da base de comissão.'),
        actionForm(methods.map(([key, label]) => inputField(`${label} (%)`, key, {inputmode: 'decimal', value: String(fees[key] / 100).replace('.', ',')})),
          'Salvar taxas', async (data) => {
            await api(`${base}/finance/fees`, {method: 'PUT', signal, body: methods.map(([key]) => ({method: key, fee_bp: toCents(data.get(key))}))});
            await refresh();
            return 'Taxas salvas.';
          })));
  };
  await refresh();
  return holder;
}

// --- E-mails e consumo de IA (Configurações, administrador) -----------------------------------

const emailKind = {confirmation: 'Confirmação', reminder: 'Lembrete', cancellation: 'Cancelamento', budget: 'Orçamento',
  receipt: 'Recibo', package_expiry: 'Vencimento de pacote'};
const emailStatus = {pending: ['Na fila', ''], sent: ['Enviado', 'ok'], skipped: ['Não enviado', 'off'], failed: ['Falhou', 'warn']};
const skipReason = {NO_CONSENT: 'cliente sem e-mail autorizado', NOT_ACTIVE: 'atendimento não está ativo', NOT_FOUND: 'registro removido',
  NOT_CANCELLED: 'atendimento não está cancelado', NOT_CLOSED: 'comanda não fechada', NOT_DUE: 'pacote sem sessões a vencer', DELIVERY: 'falha no envio'};

export async function communicationsPanel(base, signal) {
  const [emails, usage] = await Promise.all([api(`${base}/emails`, {signal}), api(`${base}/ai-usage`, {signal})]);
  const names = {whatsapp: 'Atendente do WhatsApp', portal: 'Assistente do portal'};
  return element('div', {class: 'stack'},
    panel('E-mails para clientes',
      element('p', {class: 'muted'}, 'Confirmação, lembrete (24 h antes), cancelamento, orçamento, recibo e vencimento de pacote. Só vão para clientes com e-mail autorizado no cadastro e nunca levam dados de saúde.'),
      table(['Data', 'Tipo', 'Situação'], emails.map((item) => {
        const [label, tone] = emailStatus[item.status];
        return [`${dateLabel(item.created_at)} ${hour(item.created_at)}`, emailKind[item.kind],
          element('span', {}, badge(label, tone), item.last_error ? ` ${skipReason[item.last_error] ?? ''}` : '')];
      }), 'Nenhum e-mail ainda.')),
    panel('Uso da inteligência artificial neste mês',
      table(['Assistente', 'Respostas', 'Falhas', 'Tokens de entrada', 'Tokens de saída'], usage.map((row) => [names[row.assistant],
        String(row.calls), String(row.failures), row.input_tokens.toLocaleString('pt-BR'), row.output_tokens.toLocaleString('pt-BR')]),
      'Nenhum uso neste mês.')));
}
