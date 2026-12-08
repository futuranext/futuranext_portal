"""Atendente de IA do Barber Manager pelo WhatsApp.

- `worker`: busca a fila de mensagens recebidas (webhook do WhatsApp) e processa cliente a cliente.
- `engine`: monta o contexto (fluxo da empresa, cadastros, histórico) e conversa com a IA.
- `tools`: as únicas ações que a IA pode pedir; mudanças na agenda exigem confirmação do cliente.
- `store`: acesso ao banco no contexto restrito do bot (futuranext.bot_scope).
- `routes`: tela "Atendimentos" do portal (acompanhar, assumir, responder e devolver ao bot).
"""
