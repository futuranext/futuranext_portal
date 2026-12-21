-- Clinic Manager: mensagem de confirmação enviada pela equipe a partir do atendimento (pedido de 21/12/2026).
-- A equipe pode abrir a conversa de um cliente que ainda não escreveu no WhatsApp (antes só o atendente
-- automático criava o contato). A mensagem continua sendo gravada como autor 'equipe'.
CREATE POLICY clinic_insert ON clinic_manager.wa_contacts FOR INSERT TO fn_app
    WITH CHECK (clinic_manager.can_read(tenant_id));
