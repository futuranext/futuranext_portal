"""Etiquetas do WhatsApp Business e documentos de saída no serviço WhatsApp."""

from pathlib import Path

from alembic import op

revision = "0015_whatsapp_labels"
down_revision = "0014_commercial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    # Remove somente os objetos desta revisão (sem CASCADE). Eventos de etiqueta ainda não
    # processados saem antes de restaurar a restrição original.
    op.execute("""
        DROP TABLE whatsapp.message_media;
        DROP TABLE whatsapp.chat_aliases;
        DROP TABLE whatsapp.chat_labels;
        DROP TABLE whatsapp.labels;
        DELETE FROM whatsapp.messages WHERE kind <> 'text';
        ALTER TABLE whatsapp.messages DROP COLUMN kind;
        DELETE FROM whatsapp.gateway_events WHERE type IN ('labels.edit', 'labels.association');
        ALTER TABLE whatsapp.gateway_events DROP CONSTRAINT gateway_events_type_check;
        ALTER TABLE whatsapp.gateway_events ADD CONSTRAINT gateway_events_type_check CHECK (type IN (
            'connection.update', 'messages.upsert', 'messages.update'));
    """)
