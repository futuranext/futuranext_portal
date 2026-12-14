import {api, resource} from '../client.js';
import {requireMfa} from '../mfa.js';
import {
  actionForm, button, checkField, dateTime, definitionList, element, field, inputField, muted,
  notice, panel, runAction, select, statusMessage, UserMessage,
} from '../ui.js';

const CERTIFICATE_LIMIT = 128 * 1024;
const environments = [['restrita', 'Produção restrita (testes)'], ['producao', 'Produção']];
const certificateLabels = {
  ausente: 'Nenhum certificado cadastrado',
  vigente: 'Vigente',
  a_vencer: 'Vence em breve',
  vencido: 'Vencido',
  a_vigorar: 'Validade ainda não iniciada',
};

function environmentField(value) {
  return field('Ambiente previsto', select(environments, {name: 'environment'}, value || 'restrita'));
}

function formatCnpj(cnpj) {
  return cnpj.replace(/^(.{2})(.{3})(.{3})(.{4})(.{2})$/, '$1.$2.$3/$4-$5');
}

function certificateBadge(current) {
  const tone = {vigente: 'ok', a_vencer: 'warn', vencido: 'bad', a_vigorar: 'info', ausente: 'off'}[current.status];
  let label = certificateLabels[current.status];
  if (current.status === 'vigente' || current.status === 'a_vencer') label = `Válido (${current.days_remaining} dias)`;
  return element('span', {class: 'nfse-badge ' + tone}, label);
}

function certificateTable(current, removeButton) {
  if (current.status === 'ausente') {
    return element('p', {class: 'muted nfse-empty'}, 'Nenhum certificado cadastrado. Envie o arquivo A1 ao lado.');
  }
  const date = (value) => value ? new Date(value).toLocaleDateString('pt-BR') : '—';
  const item = (label, ...value) => element('div', {class: 'nfse-cert-item'}, element('dt', {}, label), element('dd', {}, ...value));
  return element('div', {class: 'nfse-cert'},
    element('dl', {class: 'nfse-cert-grid'},
      element('div', {class: 'nfse-cert-item nfse-cert-holder'}, element('dt', {}, 'Titular'),
        element('dd', {}, element('strong', {}, current.holder || 'Titular não identificado'),
          current.holder ? null : element('small', {class: 'muted nfse-block'}, 'Reenvie o arquivo para exibir o titular.'))),
      item('CNPJ', element('span', {class: 'nfse-mono'}, current.holder_cnpj ? formatCnpj(current.holder_cnpj) : '—')),
      item('Validade', date(current.not_after)),
      item('Situação', certificateBadge(current)),
      item('Enviado em', current.updated_at ? dateTime(current.updated_at) : '—')),
    removeButton ? element('div', {class: 'nfse-cert-actions'}, removeButton) : null);
}

async function fileBase64(file) {
  const bytes = new Uint8Array(await file.arrayBuffer());
  let content = '';
  for (let offset = 0; offset < bytes.length; offset += 0x4000) {
    content += String.fromCharCode(...bytes.subarray(offset, offset + 0x4000));
  }
  return btoa(content);
}
export {fileBase64, formatCnpj};

export function certificatePanel(base, state, canEdit, signal, onChange) {
  const listing = element('div', {});
  const remove = canEdit && state.mfa_verified ? button('Remover', true) : null;
  const removeStatus = statusMessage();
  const show = (certificate) => {
    state.certificate = certificate;
    listing.replaceChildren(certificateTable(certificate, certificate.status === 'ausente' ? null : remove));
    onChange?.(certificate);
  };
  show(state.certificate);
  const registered = element('section', {class: 'panel nfse-card'}, element('h2', {}, 'Certificado cadastrado'), listing, removeStatus,
    muted('O Emissor Nacional aceita o e-CNPJ A1 do prestador. Você recebe o aviso "Vence em breve" 30 dias antes do vencimento.'));
  if (!canEdit) {
    return element('div', {class: 'nfse-split'}, registered);
  }
  remove?.addEventListener('click', runAction(remove, removeStatus, async () => {
    if (!window.confirm('Remover o certificado? Sem ele, novas notas não podem ser emitidas.')) return;
    await api(base + '/certificate', {method: 'DELETE', signal, detail: true});
    show({status: 'ausente'});
    return 'Certificado removido.';
  }));

  let sender;
  if (!state.encryption_configured) {
    sender = notice('O armazenamento seguro de certificados precisa ser ativado pela FuturaNext.');
  } else if (!state.mfa_verified) {
    const stepUp = button('Verificar em duas etapas', true);
    const status = statusMessage();
    const stepUpTarget = element('div', {class: 'stack'});
    stepUp.addEventListener('click', runAction(stepUp, status, () => requireMfa(stepUpTarget), {singleUse: true}));
    sender = element('div', {class: 'stack compact'},
      muted('Por segurança, enviar ou remover o certificado exige a verificação em duas etapas.'), stepUp, status, stepUpTarget);
  } else {
    sender = actionForm([
      inputField('Arquivo do certificado', 'certificate', {type: 'file', accept: '.pfx,.p12', required: true}),
      inputField('Senha do certificado', 'password', {type: 'password', autocomplete: 'off', maxlength: 1024}),
    ], 'Validar e salvar', async (data, form) => {
      const file = data.get('certificate');
      if (!file?.name || !/\.(?:pfx|p12)$/i.test(file.name) || file.size > CERTIFICATE_LIMIT) {
        throw new UserMessage('Selecione um arquivo .pfx ou .p12 de até 128 KiB.');
      }
      try {
        const certificate = await api(base + '/certificate', {
          method: 'PUT',
          body: {content_base64: await fileBase64(file), password: data.get('password')},
          signal,
          detail: true,
        });
        show(certificate);
        form.reset();
        return 'Certificado validado e salvo.';
      } finally {
        form.elements.namedItem('password').value = '';
      }
    });
  }
  const upload = element('section', {class: 'panel nfse-card'},
    element('h2', {}, 'Enviar certificado A1'),
    muted('Arquivo .pfx ou .p12 do e-CNPJ. O arquivo e a senha ficam cifrados no servidor e nunca são exibidos novamente.'),
    sender,
    element('small', {class: 'muted'}, 'Ao salvar, o certificado anterior desta ferramenta é substituído.'));
  return element('div', {class: 'nfse-split'}, upload, registered);
}

function environmentLabel(value) {
  return environments.find(([id]) => id === value)?.[1];
}

function consultationPanel(base, settings, canEdit, signal) {
  const companies = settings?.companies ?? [];
  if (!canEdit) {
    const fields = companies.map(({cnpj, name, active}) => [
      name || 'CNPJ', formatCnpj(cnpj) + (active ? '' : ' · Inativo'),
    ]);
    return panel('CNPJs para consulta',
      settings ? definitionList([['Ambiente previsto', environmentLabel(settings.environment)]]) : null,
      fields.length ? definitionList(fields) : muted('Nenhum CNPJ cadastrado.'));
  }
  const rows = element('div', {class: 'stack compact'});
  const add = button('Adicionar CNPJ', true);
  function appendCompany(company) {
    const remove = button('Remover este CNPJ', true);
    const row = element('fieldset', {class: 'stack compact'},
      element('legend', {}, 'Empresa consultada'),
      inputField('CNPJ', 'cnpj', {type: 'text', value: formatCnpj(company.cnpj), maxlength: 24, required: true}),
      inputField('Nome de referência', 'company_name', {type: 'text', value: company.name, maxlength: 100}),
      checkField('Ativo', 'company_active', company.active),
      remove,
    );
    rows.append(row);
    add.disabled = rows.children.length >= 100;
    remove.addEventListener('click', () => {
      row.remove();
      add.disabled = false;
      add.focus();
    });
    return row;
  }
  for (const company of companies) appendCompany(company);
  add.addEventListener('click', () => {
    appendCompany({cnpj: '', name: '', active: true}).querySelector('input').focus();
  });

  const editor = actionForm([
    environmentField(settings?.environment), rows, add,
  ], 'Salvar CNPJs e ambiente', async (data) => {
    const companySettings = Array.from(rows.children, (row) => ({
      cnpj: row.querySelector('[name="cnpj"]').value,
      name: row.querySelector('[name="company_name"]').value,
      active: row.querySelector('[name="company_active"]').checked,
    }));
    await api(base + '/settings', {
      method: 'PUT', body: {environment: data.get('environment'), companies: companySettings}, signal,
    });
    return 'CNPJs e ambiente salvos.';
  });
  return panel('CNPJs para consulta', editor);
}

export async function renderFiscal(target, {tenant, tool, signal, canEdit}) {
  const base = '/tenants/' + resource(tenant.id) + '/tools/' + resource(tool.slug) + '/fiscal';
  const state = await api(base, {signal});
  if (signal?.aborted) return;
  if (tool.slug === 'nfse') {
    const {renderEmissor} = await import('./nfse.js');
    if (!signal?.aborted) renderEmissor(target, {base, state, tool, signal, canEdit: canEdit ?? state.can_edit});
    return;
  }
  const pending = 'A consulta de notas emitidas depende de homologação do acesso ao ADN para os CNPJs cadastrados.';
  target.replaceChildren(
    notice(pending),
    consultationPanel(base, state.settings, canEdit, signal),
    certificatePanel(base, state, canEdit, signal),
    element('a', {
      href: 'https://www.gov.br/nfse/pt-br/biblioteca/documentacao-tecnica/documentacao-atual',
      target: '_blank', rel: 'noopener noreferrer',
    }, 'Documentação oficial do Sistema Nacional NFS-e'),
  );
}
