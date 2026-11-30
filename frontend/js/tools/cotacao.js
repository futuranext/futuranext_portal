import {element, muted, panel} from '../ui.js';

// O portal de cotações (bot, conversas, cotações, FAQ, horário e regras SwissRe) é uma página
// própria da FuturaNext. Abre na mesma aba para usar a mesma sessão (login e MFA).
export async function renderCotacao(target, {tenant, signal}) {
  if (signal.aborted) return;
  const href = `/portal/cotacao-seguros?empresa=${encodeURIComponent(tenant.id)}`;
  target.replaceChildren(panel('Cotação de Seguros Equinos',
    muted('Conversas do WhatsApp com as etiquetas do número, cotações, PDFs, FAQ, horário do bot e regras SwissRe.'),
    element('a', {class: 'button', href}, 'Abrir portal de cotações')));
}
