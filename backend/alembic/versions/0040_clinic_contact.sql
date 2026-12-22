-- Clinic Manager: dados de contato da clínica (pedido de 22/12/2026). Endereço, link do Google Maps, telefone,
-- Instagram, site, e-mail e orientações de chegada, preenchidos pelo administrador em Configurações.
-- Vão na mensagem de confirmação e no lembrete do WhatsApp e no contexto do atendente virtual
-- (dados da empresa, nunca de clientes). O atendente já lê clinic_manager.settings (bot_read, 0027).
SET LOCAL search_path = pg_catalog, extensions, public;

ALTER TABLE clinic_manager.settings
    ADD COLUMN address text NOT NULL DEFAULT '' CHECK (length(address) <= 300),
    ADD COLUMN maps_url text NOT NULL DEFAULT '' CHECK (length(maps_url) <= 500 AND (maps_url = '' OR maps_url ~ '^https://')),
    ADD COLUMN phone text NOT NULL DEFAULT '' CHECK (length(phone) <= 40),
    ADD COLUMN instagram text NOT NULL DEFAULT '' CHECK (length(instagram) <= 100),
    ADD COLUMN website text NOT NULL DEFAULT '' CHECK (length(website) <= 300 AND (website = '' OR website ~ '^https?://')),
    ADD COLUMN email text NOT NULL DEFAULT '' CHECK (length(email) <= 320),
    ADD COLUMN directions text NOT NULL DEFAULT '' CHECK (length(directions) <= 500);

GRANT UPDATE (address, maps_url, phone, instagram, website, email, directions) ON clinic_manager.settings TO fn_app;
