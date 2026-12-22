# Manual do Clinic Manager

O Clinic Manager é a ferramenta da clínica no portal da FuturaNext. As abas ficam no topo da tela. A recepção (usuário da empresa) vê Agenda, Atendimentos, Comandas e caixa, Clientes, Orçamentos, Estoque e WhatsApp. O administrador da clínica vê também Financeiro e altera Procedimentos, Equipe e expediente, Salas e equipamentos e Configurações.

## Agenda
- "Novo agendamento": escolha o cliente (digite nome, celular ou CPF; ou "Cadastrar cliente rápido"), o procedimento, o profissional e o dia; os horários livres aparecem como botões. Clique no horário para agendar.
- "Encaixe": agenda fora do expediente do profissional. Mesmo no encaixe, o sistema não deixa dois atendimentos no mesmo horário do mesmo profissional, sala ou equipamento.
- "Usar sessão de pacote": aparece quando o cliente tem pacote ativo do procedimento; o atendimento sai sem valor.
- Situações: Agendado → Confirmado → Chegou → Concluído. "Falta" e "Concluído" só depois do horário de início. "Cancelar ou remarcar" fica no cartão do atendimento; remarcar volta a situação para Agendado.
- "Bloquear horário": reserva um período do profissional (almoço, reunião, folga).
- O aviso "Anamnese pendente" indica que o procedimento exige ficha de saúde válida e o cliente ainda não tem.
- No painel do atendimento (agendado, confirmado, em andamento ou concluído), o botão "Abrir comanda" abre a comanda dele. Não é preciso registrar a chegada antes. Ao fechar a comanda, o atendimento que já começou fica concluído automaticamente.
- No painel de um atendimento agendado (ainda não confirmado e futuro), "Confirmação pelo WhatsApp" traz a mensagem de confirmação pronta, com emojis, que pode ser editada antes de clicar em "Enviar confirmação". Vale também para clientes sem autorização de WhatsApp no cadastro, mas não para quem respondeu SAIR. A conversa passa para a equipe (etiqueta "Atendimento humano"): a resposta do cliente aparece em WhatsApp › Conversas e a equipe clica em "Confirmar" na agenda. O lembrete automático não é enviado de novo para esse atendimento.
- Dados da clínica (só o administrador): em Configurações, "Dados da clínica" guarda endereço, link do Google Maps (no Maps, abra a clínica, toque em "Compartilhar" e copie o link), como chegar, telefone, Instagram, site e e-mail. O endereço e o link do Maps vão na mensagem de confirmação e no lembrete do WhatsApp, e o atendente virtual usa esses dados para responder aos clientes sobre endereço e contatos.
- Vários procedimentos no mesmo atendimento: depois de agendar, clique em "+ Adicionar outro procedimento a este atendimento" no painel "Novo agendamento". O cliente continua o mesmo; escolha o procedimento e a profissional (pode ser outra). Os horários começam no fim do anterior; marque "Mostrar o dia todo" para outro horário, inclusive ao mesmo tempo com outra profissional. Cada procedimento aparece na agenda da sua profissional, com o selo "N procedimentos", e a comanda é uma só: "Abrir comanda" em qualquer um deles traz todos os procedimentos. Ao fechar a comanda, todos ficam concluídos.

## Clientes
- A lista de clientes tem filtros: busca por nome, celular ou CPF; procedimento (quem fez, agendou ou tem pacote dele); "Só com pacote ativo" (quem ainda tem sessões livres); e "Mostrar" 10 (padrão), 25, 50 ou todos. A coluna Pacote mostra as sessões livres.
- "Abrir" mostra a ficha completa do cliente numa janela na frente da tela (Cadastro e histórico, Prontuário, Pacotes, Saldo, Clube, Orçamentos). Na agenda, o botão "Ficha do cliente" no painel do atendimento abre a mesma janela, sem sair da agenda.
- "Contato autorizado": marque WhatsApp e/ou e-mail só se o cliente autorizou; lembretes e e-mails só vão para quem autorizou.
- Prontuário: só o administrador e profissionais com "Usuário do portal" ligado no cadastro do profissional veem anamnese, evolução, fotos e documentos. A recepção não vê. Evoluções e fichas não são editadas nem apagadas: para corrigir, registre uma nova anotação.
- Fotos e documentos: JPG, PNG, WEBP ou PDF de até 5 MB.

## Pacotes e orçamentos
- "Vender pacote" na ficha do cliente: procedimento, quantidade de sessões, valor e validade.
- Orçamento: na ficha do cliente, "Novo orçamento" com procedimentos, sessões, desconto e validade. "Aprovar" cria os pacotes; "Recusar" encerra. Orçamento vencido não pode ser aprovado. "Enviar por e-mail" manda o orçamento ao cliente.
- Pacote com sessão agendada não pode ser cancelado: cancele a sessão antes.

## Comandas e caixa
- Para incluir item na comanda, escolha o tipo e digite parte do nome no campo de busca (ex.: "laser axila"); as palavras podem vir em qualquer ordem e sem acento.
- A comanda do atendimento já vem com o procedimento. Inclua produtos, procedimentos extras ou o pacote do cliente, aplique desconto e registre os pagamentos (dinheiro, Pix, débito, crédito à vista ou parcelado).
- "Fechar comanda" só funciona quando os pagamentos somam o total; produtos vendidos saem do estoque ao fechar. Comanda fechada não muda.
- Não existe abertura nem fechamento de caixa: as comandas podem ser fechadas a qualquer momento. "Caixa do dia" é só o resumo do dia, com recebido, taxas e líquido por forma de pagamento.
- Cliente com pacote: lance o pacote na ficha do cliente (aba Pacotes) antes de abrir a comanda; aí a sessão entra com valor zero e é descontada do pacote. Se a comanda já foi aberta sem o pacote, remova o item do procedimento e inclua de novo com "usar sessão já paga" marcado.
- "Enviar recibo por e-mail" fica na comanda fechada com cliente.

## Estoque
- Produtos de uso, de venda ou ambos, com estoque mínimo. "Lotes" mostra lote, validade e saldo.
- O administrador registra entradas (novo lote), ajustes de contagem e perdas (com motivo). A recepção registra consumo em atendimento.
- A baixa sai sempre do lote que vence primeiro. Avisos "Repor" e "Vence em 30 dias".

## Financeiro (administrador)
- Resultado do período: faturamento, descontos, taxas, receita líquida, comissões, despesas pagas e resultado; comissões por profissional; estoque a repor. (Aniversariantes e clientes sem retorno ficam em Clientes › Relacionamento.)
- Despesas: lançar, marcar como paga ou cancelar.
- Taxas das formas de pagamento: percentual da maquininha; vale para pagamentos registrados depois da alteração.
- Comissão: percentual do profissional (cadastro do profissional) e do produto (cadastro do produto), sobre o valor depois do desconto e das taxas.

## WhatsApp e Atendimentos
- Aba WhatsApp (administrador): aceite por e-mail, QR Code e conexão do número da clínica. Ao conectar, o atendente automático é integrado sozinho. Ali também se liga ou desliga o atendente, os lembretes, o convite a clientes sem retorno, a saudação e as informações da clínica para o atendente.
- Atendimento consultivo: quando o cliente conta uma queixa (por exemplo, gordura localizada), o atendente pergunta a queixa e a região, cita alguns tratamentos sem preço e indica uma avaliação (agenda o procedimento de avaliação, se existir, ou passa para a equipe). Valores só quando o cliente pergunta.
- Etiqueta "Atendimento humano": aparece em WhatsApp › Conversas e em Clientes para quem está com a equipe (o atendente passou a conversa ou alguém assumiu); o número vermelho no menu WhatsApp mostra quantas são. Some ao tocar em "Devolver ao atendente automático".
- Agendamento pelo WhatsApp: o atendente mostra o resumo (procedimento, profissional, dia, hora e valor) e pergunta uma vez se pode confirmar. Com o "sim" do cliente, o agendamento é gravado na hora e o cliente recebe o comprovante; ele aparece na agenda com origem WhatsApp.
- A saudação abre a primeira resposta de toda conversa nova: no primeiro contato, quando o cliente manda só um cumprimento ("Oi", "Bom dia"…) e quando volta a escrever depois de 1 hora sem mensagem da clínica. Pode usar {cliente.nome} (primeiro nome) e {empresa.nome}. Sem saudação preenchida, vai "Olá! Aqui é o atendimento virtual da (nome da clínica).".
- O atendente automático informa procedimentos e preços, mostra horários, agenda, remarca e cancela sempre pedindo o "sim" do cliente. Ele não dá orientações de saúde: nesses casos passa a conversa para a equipe.
- Aba Atendimentos: conversas com a equipe no comando aparecem primeiro. "Assumir a conversa" faz o atendente parar de responder aquele cliente; "Devolver ao atendente automático" volta. Responder pela tela também assume a conversa.
- Se a empresa também usa o Barber Manager, o atendente da clínica não é ligado: cada empresa tem um WhatsApp e um atendente. Fale com o suporte.

## Cadastros e configurações (administrador)
- Procedimentos: duração, preço, sala obrigatória, equipamento, sessões recomendadas, intervalo, exigência de anamnese, preparo e cuidados, e se aparece no agendamento pelo WhatsApp. A lista tem busca por nome ou categoria e mostra 10 por página (25, 50 ou todos), com Anterior/Próxima. No novo agendamento, digite parte do nome do procedimento para achá-lo.
- Equipe e expediente: profissionais (especialidade, registro no conselho, comissão, usuário do portal) e horários por dia da semana.
- Salas e equipamentos: unidades, salas e equipamentos com próxima manutenção.
- Configurações: antecedência mínima, horizonte da agenda, prazo de cancelamento, intervalo entre horários, dados da clínica (endereço, Google Maps, contatos), modelos de anamnese e e-mails enviados.

## Cadastrar ou agendar pelo chat (administrador)
- No chat de ajuda, o administrador escolhe "Cadastrar ou agendar" e escreve, grava um áudio ou envia uma foto. O chat prepara formulários (profissional, procedimento, produto, cliente, agendamento ou cancelamento) e só grava ao clicar em "Confirmar".
- Não envie fotos de anamnese, prontuário ou do corpo do cliente.

## Importar dados de outro sistema (Avec)

Em "Importar dados" (só administrador), envie os relatórios do Avec em Excel: 0004 (clientes), 0051 (agendamentos), 0067 (pacotes ativos), 0006 (créditos e dívidas) e a lista de serviços. Clique em "Conferir arquivos": nada é gravado nessa etapa. Escolha o procedimento correspondente aos serviços que aparecem na agenda sem cadastro e o profissional de cada nome da agenda, e clique em "Importar agora". Importar de novo os mesmos arquivos não duplica. Os clientes entram sem autorização de WhatsApp e e-mail: marque na ficha quando o cliente autorizar. Pacotes entram só com as sessões que faltam e valor zero.

## Saldo do cliente (crédito ou dívida)

Na ficha do cliente, aba "Saldo", aparece o saldo atual e os lançamentos. O administrador pode lançar crédito, dívida ou quitação de dívida, sempre com motivo. Na comanda, quando o cliente tem crédito, a forma de pagamento "Saldo do cliente" fica disponível; o valor usado sai do saldo ao fechar a comanda.

## Encaixe e atendimentos no mesmo horário

Em Agenda, "Encaixe (fora do expediente ou no mesmo horário)" permite marcar um atendimento fora do expediente ou no mesmo horário de outro do mesmo profissional. Só a equipe faz encaixes: o atendente do WhatsApp agenda apenas em horários livres e nunca sobre um encaixe. Sala e equipamento não podem ser usados por dois atendimentos ao mesmo tempo.

## Pré-venda de sessões (sessões pagas para depois)

Quando o cliente compra mais sessões do que faz no dia (ex.: comprou 2 limpezas de pele e fez 1), inclua o procedimento na comanda com quantidade 2 e preencha "das quais para depois (pré-venda)" com 1. Ao fechar a comanda, a sessão fica como crédito do cliente (ficha do cliente, aba Pacotes, marcada "Pré-venda"). Na próxima vez, ao agendar ou ao lançar o procedimento na comanda, a sessão já paga é usada automaticamente, com valor zero. Para cobrar normalmente, desmarque "usar sessão já paga".

## Navegação e agenda

O menu tem grupos no alto (Agenda, Clientes, Caixa e estoque, WhatsApp, Cadastros, Configurações) e as seções do grupo logo abaixo. A agenda tem visão de Dia, Semana e Mês: no dia, cada profissional é uma coluna com o expediente em branco; atendimentos no mesmo horário (encaixes) aparecem lado a lado. Clique num atendimento para abrir os detalhes e as ações no painel lateral; na semana e no mês, clique no dia para abri-lo.

## Clube de assinatura
Em Marketing › Clube de assinatura o administrador cria planos (mensalidade e sessões por mês de cada procedimento). A recepção assina o cliente ali mesmo ("Nova assinatura") ou vê na ficha, aba Clube. A mensalidade é cobrada na comanda: tipo de item "Mensalidade do clube". Ao fechar a comanda, as sessões do mês entram no crédito de sessões do cliente (selo "Clube") e valem até o fim do mês. A lista mostra quem já pagou o mês e quem está em aberto. Pausar ou cancelar não apaga sessões já pagas.

## Vale-presente
Venda: na comanda, tipo de item "Vale-presente", informe valor, para quem (opcional) e validade (opcional). O código de 8 letras/números aparece na descrição do item e passa a valer quando a comanda fecha. Uso: na comanda de quem vai usar, forma de pagamento "Vale-presente" e o código; o valor é abatido do saldo do vale. Consulte códigos e saldos em Marketing › Vale-presente.

## Fidelidade (cashback)
Em Marketing › Fidelidade o administrador define o percentual (ex.: 5%) e o valor mínimo da comanda. Ao fechar a comanda, o cliente ganha esse percentual do que pagou como crédito no Saldo dele (não conta o que foi pago com saldo ou vale). O crédito é usado na comanda como "Saldo do cliente". Use 0% para desligar.

## Campanhas pelo WhatsApp (administrador)
Em Marketing › Campanhas, combine filtros (ex.: fez Drenagem e nunca fez Limpeza; último atendimento há mais de 60 dias; aniversariantes do mês; como conheceu), clique em "Ver quem recebe", escreva a mensagem (use {nome}) e "Criar e enviar". Só recebem clientes que autorizaram WhatsApp e não pediram para sair; o envio é gradual pelo atendente do WhatsApp e pode ser cancelado.

## Cadastros repetidos (administrador)
Em Clientes › Cadastros repetidos aparecem clientes com o mesmo celular ou nome. Escolha qual cadastro manter e clique em "Juntar": agenda, prontuário, comandas, pacotes, saldo e assinaturas passam para ele, os dados em branco são completados e o repetido fica inativo. Não dá para desfazer.

## Nota fiscal (NFS-e)
Em Configurações › Nota fiscal o administrador envia o certificado digital A1 (exige verificação em duas etapas) e preenche os parâmetros com a contabilidade; comece em produção restrita. Na comanda fechada, clique em "Emitir nota fiscal": entram só os serviços (procedimentos, pacotes e mensalidades), com o desconto rateado; produtos e vale-presente ficam fora. O tomador é o cliente da comanda (precisa de CPF no cadastro) ou outro CPF/CNPJ informado na hora. Se o Emissor Nacional não responder, clique de novo depois: a nota é consultada antes de reenviar. O XML fica disponível para baixar.

## Relacionamento: aniversariantes, retorno, horários e origem
Em Clientes › Relacionamento (também para a recepção, sem valores): aniversariantes do mês, clientes sem retorno há mais de 90 dias, taxa de retorno (atendidos que voltaram ou já marcaram), mapa de calor com os horários mais procurados e a origem dos novos clientes ("como conheceu").

## Tela cheia (TV, totem ou tablet)
- O botão "Tela cheia", no alto do Clinic Manager, mostra a ferramenta inteira sem o restante do portal, com um relógio grande. Todas as abas e os detalhes do atendimento continuam funcionando. Use "Sair da tela cheia" ou a tecla Esc para voltar.
- No iPhone, o navegador não permite tela cheia de verdade: a ferramenta passa a ocupar toda a janela do navegador (a barra de endereço do Safari pode continuar visível). Use "Sair da tela cheia" para voltar.
- Em tela cheia, a agenda se atualiza sozinha a cada minuto (menos quando os detalhes de um atendimento estão abertos ou alguém está preenchendo um campo) e a tela do tablet fica ligada quando o navegador permite.

