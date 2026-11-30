"""Configuração do serviço Cotação de Seguros (variáveis de ambiente COTACAO_*).

As credenciais da SwissRe, da OpenAI e os códigos de produto continuam com os nomes do projeto de
origem (CLIENT_ID, CLIENT_SECRET, OPENAI_API_KEY, CPF, SUCCPD, ...) e são lidas pelos módulos do bot.
"""
from uuid import UUID

from pydantic import AliasChoices, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings


def postgres_dsn(value: str) -> str:
    """Aceita a mesma URL do portal (postgresql+psycopg://) e devolve a forma libpq."""
    for prefix in ('postgresql+psycopg://', 'postgres://'):
        if value.startswith(prefix):
            return 'postgresql://' + value[len(prefix):]
    if not value.startswith('postgresql://'):
        raise ValueError('COTACAO_DATABASE_URL precisa ser uma URL PostgreSQL.')
    return value


class Settings(BaseSettings):
    database_url: SecretStr = Field(validation_alias=AliasChoices('COTACAO_DATABASE_URL'))
    database_pool_size: int = Field(default=4, ge=1, le=10, validation_alias=AliasChoices('COTACAO_DATABASE_POOL_SIZE'))
    # Empresa atendida por esta instalação (UUID de futuranext.organizations da Equinos Seguros).
    tenant_id: UUID = Field(validation_alias=AliasChoices('COTACAO_TENANT_ID'))
    # Token compartilhado com a API do portal (FN_COTACAO_SERVICE_TOKEN).
    service_token: SecretStr = Field(validation_alias=AliasChoices('COTACAO_SERVICE_TOKEN'))
    # WhatsApp FuturaNext: rede interna do Droplet, chave wp_... e segredo whsec_... do webhook,
    # ambos emitidos no portal em Ferramentas > WhatsApp da própria empresa.
    whatsapp_api_url: str = Field(default='http://whatsapp-api:8000',
                                  validation_alias=AliasChoices('COTACAO_WHATSAPP_API_URL'))
    whatsapp_api_key: SecretStr = Field(default=SecretStr(''), validation_alias=AliasChoices('COTACAO_WHATSAPP_API_KEY'))
    whatsapp_webhook_secret: SecretStr = Field(default=SecretStr(''),
                                               validation_alias=AliasChoices('COTACAO_WHATSAPP_WEBHOOK_SECRET'))
    worker_threads: int = Field(default=4, ge=1, le=16, validation_alias=AliasChoices('COTACAO_WORKER_THREADS'))

    @field_validator('service_token')
    @classmethod
    def strong_token(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value()) < 32:
            raise ValueError('COTACAO_SERVICE_TOKEN precisa ter ao menos 32 caracteres.')
        return value

    @field_validator('whatsapp_api_url')
    @classmethod
    def http_url(cls, value: str) -> str:
        if not value.startswith(('http://', 'https://')):
            raise ValueError('COTACAO_WHATSAPP_API_URL precisa ser HTTP(S).')
        return value.rstrip('/')
