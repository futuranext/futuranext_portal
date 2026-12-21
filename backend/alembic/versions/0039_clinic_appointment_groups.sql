-- Clinic Manager: vários procedimentos no mesmo atendimento (pedido de 21/12/2026).
-- Cada procedimento continua sendo um horário na agenda da sua profissional; os horários extras apontam para o
-- primeiro (group_id). O grupo é coalesce(group_id, id) e tem uma comanda só, presa ao primeiro horário.
ALTER TABLE clinic_manager.appointments ADD COLUMN group_id uuid;
ALTER TABLE clinic_manager.appointments ADD CONSTRAINT appointments_group
    FOREIGN KEY (tenant_id, group_id) REFERENCES clinic_manager.appointments (tenant_id, id);
ALTER TABLE clinic_manager.appointments ADD CONSTRAINT appointments_group_not_self CHECK (group_id <> id);
CREATE INDEX appointments_group_idx ON clinic_manager.appointments (tenant_id, group_id) WHERE group_id IS NOT NULL;
