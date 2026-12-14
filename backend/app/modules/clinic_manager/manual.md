# Manual do Clinic Manager

O Clinic Manager é a ferramenta da clínica no portal da FuturaNext. As abas ficam no topo da tela. A recepção (usuário da empresa) vê Agenda, Atendimentos, Comandas e caixa, Clientes, Orçamentos, Estoque e WhatsApp. O administrador da clínica vê também Financeiro e altera Procedimentos, Equipe e expediente, Salas e equipamentos e Configurações.

## Agenda
- "Novo agendamento": escolha o cliente (digite nome, celular ou CPF; ou "Cadastrar cliente rápido"), o procedimento, o profissional e o dia; os horários livres aparecem como botões. Clique no horário para agendar.
- "Encaixe": agenda fora do expediente do profissional. Mesmo no encaixe, o sistema não deixa dois atendimentos no mesmo horário do mesmo profissional, sala ou equipamento.
- "Usar sessão de pacote": aparece quando o cliente tem pacote ativo do procedimento; o atendimento sai sem valor.
- Situações: Agendado → Confirmado → Chegou → Concluído. "Falta" e "Concluído" só depois do horário de início. "Cancelar ou remarcar" fica no cartão do atendimento; remarcar volta a situação para Agendado.
- "Bloquear horário": reserva um período do profissional (almoço, reunião, folga).
- O aviso "Anamnese pendente" indica que o procedimento exige ficha de saúde válida e o cliente ainda não tem.
- O botão "Comanda" aparece no atendimento em andamento ou concluído e abre a comanda dele.

## Clientes
- Busque por nome, celular ou CPF. "Abrir" mostra o cadastro com as abas "Cadastro e histórico", "Prontuário", "Pacotes" e "Orçamentos".
- "Contato autorizado": marque WhatsApp e/ou e-mail só se o cliente autorizou; lembretes e e-mails só vão para quem autorizou.
- Prontuário: só o administrador e profissionais com "Usuário do portal" ligado no cadastro do profissional veem anamnese, evolução, fotos e documentos. A recepção não vê. Evoluções e fichas não são editadas nem apagadas: para corrigir, registre uma nova anotação.
- Fotos e documentos: JPG, PNG, WEBP ou PDF de até 5 MB.

## Pacotes e orçamentos
- "Vender pacote" na ficha do cliente: procedimento, quantidade de sessões, valor e validade.
- Orçamento: na ficha do cliente, "Novo orçamento" com procedimentos, sessões, desconto e validade. "Aprovar" cria os pacotes; "Recusar" encerra. Orçamento vencido não pode ser aprovado. "Enviar por e-mail" manda o orçamento ao cliente.
- Pacote com sessão agendada não pode ser cancelado: cancele a sessão antes.

## Comandas e caixa
- A comanda do atendimento já vem com o procedimento. Inclua produtos, procedimentos extras ou o pacote do cliente, aplique desconto e registre os pagamentos (dinheiro, Pix, débito, crédito à vista ou parcelado).
- "Fechar comanda" só funciona quando os pagamentos somam o total; produtos vendidos saem do estoque ao fechar. Comanda fechada não muda.
- "Caixa do dia" mostra recebido, taxas e líquido por forma de pagamento.
- "Enviar recibo por e-mail" fica na comanda fechada com cliente.

## Estoque
- Produtos de uso, de venda ou ambos, com estoque mínimo. "Lotes" mostra lote, validade e saldo.
- O administrador registra entradas (novo lote), ajustes de contagem e perdas (com motivo). A recepção registra consumo em atendimento.
- A baixa sai sempre do lote que vence primeiro. Avisos "Repor" e "Vence em 30 dias".

## Financeiro (administrador)
- Resultado do período: faturamento, descontos, taxas, receita líquida, comissões, despesas pagas e resultado; comissões por profissional; aniversariantes; clientes sem retorno; estoque a repor.
- Despesas: lançar, marcar como paga ou cancelar.
- Taxas das formas de pagamento: percentual da maquininha; vale para pagamentos registrados depois da alteração.
- Comissão: percentual do profissional (cadastro do profissional) e do produto (cadastro do produto), sobre o valor depois do desconto e das taxas.

## WhatsApp e Atendimentos
- Aba WhatsApp (administrador): aceite por e-mail, QR Code e conexão do número da clínica. Ao conectar, o atendente automático é integrado sozinho. Ali também se liga ou desliga o atendente, os lembretes, o convite a clientes sem retorno, a saudação e as informações da clínica para o atendente.
- O atendente automático informa procedimentos e preços, mostra horários, agenda, remarca e cancela sempre pedindo o "sim" do cliente. Ele não dá orientações de saúde: nesses casos passa a conversa para a equipe.
- Aba Atendimentos: conversas com a equipe no comando aparecem primeiro. "Assumir a conversa" faz o atendente parar de responder aquele cliente; "Devolver ao atendente automático" volta. Responder pela tela também assume a conversa.
- Se a empresa também usa o Barber Manager, o atendente da clínica não é ligado: cada empresa tem um WhatsApp e um atendente. Fale com o suporte.

## Cadastros e configurações (administrador)
- Procedimentos: duração, preço, sala obrigatória, equipamento, sessões recomendadas, intervalo, exigência de anamnese, preparo e cuidados, e se aparece no agendamento pelo WhatsApp.
- Equipe e expediente: profissionais (especialidade, registro no conselho, comissão, usuário do portal) e horários por dia da semana.
- Salas e equipamentos: unidades, salas e equipamentos com próxima manutenção.
- Configurações: antecedência mínima, horizonte da agenda, prazo de cancelamento, intervalo entre horários, modelos de anamnese e e-mails enviados.

## Cadastrar ou agendar pelo chat (administrador)
- No chat de ajuda, o administrador escolhe "Cadastrar ou agendar" e escreve, grava um áudio ou envia uma foto. O chat prepara formulários (profissional, procedimento, produto, cliente, agendamento ou cancelamento) e só grava ao clicar em "Confirmar".
- Não envie fotos de anamnese, prontuário ou do corpo do cliente.
