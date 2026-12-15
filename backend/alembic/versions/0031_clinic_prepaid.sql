-- Clinic Manager: pré-venda de sessões avulsas (pedido da LK, 15/12/2026).
-- Na comanda, parte das sessões de um procedimento pode ficar paga para depois: ao fechar a comanda vira um
-- crédito de sessões do cliente (um pacote com sale_id). Depois, a sessão é baixada pelo agendamento
-- (appointments.package_id, já existente) ou direto na comanda (sale_items.session_package_id).

ALTER TABLE clinic_manager.packages ADD COLUMN sale_id uuid;
ALTER TABLE clinic_manager.packages ADD CONSTRAINT packages_sale
    FOREIGN KEY (tenant_id, sale_id) REFERENCES clinic_manager.sales (tenant_id, id);
CREATE UNIQUE INDEX packages_sale_item ON clinic_manager.packages (tenant_id, sale_id, procedure_id)
    WHERE sale_id IS NOT NULL;

ALTER TABLE clinic_manager.sale_items ADD COLUMN prepaid_sessions integer NOT NULL DEFAULT 0;
ALTER TABLE clinic_manager.sale_items ADD COLUMN session_package_id uuid;
ALTER TABLE clinic_manager.sale_items ADD CONSTRAINT sale_items_session_package
    FOREIGN KEY (tenant_id, session_package_id) REFERENCES clinic_manager.packages (tenant_id, id);
ALTER TABLE clinic_manager.sale_items ADD CONSTRAINT sale_items_prepaid_check CHECK (
    prepaid_sessions BETWEEN 0 AND 60 AND prepaid_sessions <= quantity
    AND (prepaid_sessions = 0 OR (kind = 'procedure' AND session_package_id IS NULL))
    AND (session_package_id IS NULL OR (kind = 'procedure' AND unit_price_cents = 0))
);
CREATE INDEX sale_items_session_package ON clinic_manager.sale_items (tenant_id, session_package_id)
    WHERE session_package_id IS NOT NULL;
