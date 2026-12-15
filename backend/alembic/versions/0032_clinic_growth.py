"""Clinic Manager: clube de assinatura, vale-presente, cashback, campanhas e junção de cadastros."""

from pathlib import Path

from alembic import op

revision = "0032_clinic_growth"
down_revision = "0031_clinic_prepaid"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    # Apaga assinaturas, vales e campanhas; cashback lançado vira ajuste para o saldo do cliente não mudar.
    op.execute("""
        DROP FUNCTION clinic_manager.merge_clients(uuid, uuid, uuid);
        DROP TABLE clinic_manager.campaign_recipients, clinic_manager.campaigns;
        DROP INDEX clinic_manager.packages_subscription_cycle;
        DROP INDEX clinic_manager.packages_sale_item;
        UPDATE clinic_manager.packages SET subscription_id = NULL WHERE subscription_id IS NOT NULL;
        ALTER TABLE clinic_manager.packages DROP COLUMN subscription_id;
        CREATE UNIQUE INDEX packages_sale_item ON clinic_manager.packages (tenant_id, sale_id, procedure_id)
            WHERE sale_id IS NOT NULL;
        DELETE FROM clinic_manager.sale_payments WHERE method = 'vale_presente';
        ALTER TABLE clinic_manager.sale_payments DROP CONSTRAINT sale_payments_gift_card_check;
        ALTER TABLE clinic_manager.sale_payments DROP COLUMN gift_card_id;
        ALTER TABLE clinic_manager.sale_payments DROP CONSTRAINT sale_payments_method_check;
        ALTER TABLE clinic_manager.sale_payments ADD CONSTRAINT sale_payments_method_check
            CHECK (method IN ('dinheiro', 'pix', 'debito', 'credito', 'credito_parcelado', 'outro', 'saldo_cliente'));
        DELETE FROM clinic_manager.sale_items WHERE kind IN ('subscription', 'gift_card');
        ALTER TABLE clinic_manager.sale_items DROP CONSTRAINT sale_items_check;
        ALTER TABLE clinic_manager.sale_items DROP CONSTRAINT sale_items_kind_check;
        ALTER TABLE clinic_manager.sale_items DROP COLUMN subscription_id, DROP COLUMN cycle_start,
            DROP COLUMN gift_card_id;
        ALTER TABLE clinic_manager.sale_items ADD CONSTRAINT sale_items_kind_check
            CHECK (kind IN ('procedure', 'product', 'package'));
        ALTER TABLE clinic_manager.sale_items ADD CONSTRAINT sale_items_check CHECK (
            (kind = 'procedure') = (procedure_id IS NOT NULL) AND (kind = 'product') = (product_id IS NOT NULL)
            AND (kind = 'package') = (package_id IS NOT NULL));
        DROP TABLE clinic_manager.gift_cards, clinic_manager.client_subscriptions,
            clinic_manager.subscription_plan_items, clinic_manager.subscription_plans;
        DROP POLICY clinic_insert ON clinic_manager.client_credits;
        CREATE POLICY clinic_insert ON clinic_manager.client_credits FOR INSERT TO fn_app
            WITH CHECK (clinic_manager.can_admin(tenant_id)
                        OR (kind = 'comanda' AND amount_cents < 0 AND clinic_manager.can_read(tenant_id)));
        DROP INDEX clinic_manager.client_credits_sale;
        UPDATE clinic_manager.client_credits SET kind = 'ajuste', sale_id = NULL WHERE kind = 'cashback';
        ALTER TABLE clinic_manager.client_credits DROP CONSTRAINT client_credits_check;
        ALTER TABLE clinic_manager.client_credits DROP CONSTRAINT client_credits_kind_check;
        ALTER TABLE clinic_manager.client_credits ADD CONSTRAINT client_credits_kind_check
            CHECK (kind IN ('importacao', 'ajuste', 'comanda'));
        ALTER TABLE clinic_manager.client_credits ADD CONSTRAINT client_credits_check
            CHECK ((kind = 'comanda') = (sale_id IS NOT NULL));
        CREATE UNIQUE INDEX client_credits_sale ON clinic_manager.client_credits (tenant_id, sale_id)
            WHERE sale_id IS NOT NULL;
        ALTER TABLE clinic_manager.settings DROP COLUMN cashback_bp, DROP COLUMN cashback_min_cents;
    """)
