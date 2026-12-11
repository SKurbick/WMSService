"""Конфигурация приложения"""

from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import AliasChoices, Field, SecretStr, model_validator
from yarl import URL
from typing import Literal, Optional


class Settings(BaseSettings):
    """Настройки приложения из переменных окружения"""

    # Приложение
    APP_NAME: str = "WMS Service"
    APP_VERSION: str = "1.0.0"
    DEBUG: bool = False

    # База данных
    DB_HOST: str
    DB_PORT: int = 5432
    DB_USER: str
    DB_PASSWORD: str
    DB_NAME: str

    # API
    API_V1_PREFIX: str = "/api"

    # JWT (для будущего)
    JWT_SECRET_KEY: Optional[str] = None
    JWT_ALGORITHM: str = "HS256"

    # Внешние сервисы
    PRODUCTS_SERVICE_URL: Optional[str] = None

    # RabbitMQ
    RABBITMQ_URL: str = "amqp://guest:guest@localhost:5672/"
    RABBITMQ_USER: Optional[str] = None
    RABBITMQ_PASSWORD: Optional[SecretStr] = None
    FBS_DELIVERED_QUEUE: str = Field(
        default="fbs2.orders.delivered.aggregated",
        validation_alias=AliasChoices("FBS_DELIVERED_QUEUE", "RABBITMQ_QUEUE"),
    )
    # Diagnostic values; queue bindings are managed on the broker.
    FBS_DELIVERED_EXCHANGE: str = "fbs2.orders"
    FBS_DELIVERED_ROUTING_KEY: str = "fbs2.orders.delivered.aggregated"
    STOCK_RESERVATION_QUEUE: str = "fbs2.orders.stock.reservations"
    STOCK_RESERVATION_EXCHANGE: str = "fbs2.orders"
    STOCK_RESERVATION_ROUTING_KEY: str = "fbs2.orders.stock.reservations"
    KIZ_IMPORT_QUEUE: str = "adapter.wms"
    # Diagnostic settings; the consumer opens the existing queue passively.
    KIZ_IMPORT_EXCHANGE: str = "adapter.events"
    KIZ_IMPORT_ROUTING_KEY: str = "events.*"
    KIZ_IMPORT_RECEIPT_LOCATION_CODE: str = "PUSHKINO-ПРИЁМКА"
    CONSUMER_ENABLED: bool = True
    RESERVATION_CONSUMER_ENABLED: bool = True
    KIZ_IMPORT_CONSUMER_ENABLED: bool = False
    # Configure real topology before enabling. This consumer never creates bindings.
    KIZ_ACTIVATION_CONSUMER_ENABLED: bool = False
    KIZ_ACTIVATION_QUEUE: str = ""
    KIZ_ACTIVATION_EXCHANGE: str = ""
    KIZ_ACTIVATION_ROUTING_KEY: str = ""
    # Deprecated compatibility setting; WMS task idempotency is always enforced.
    FBS_VALIDATE_ASSEMBLY_TASKS: bool = True
    # legacy keeps the previous all-or-nothing behavior. task_level skips
    # confirmed duplicates and writes off only newly claimed assembly tasks.
    FBS_TASK_PROCESSING_MODE: Literal["legacy", "task_level"] = "legacy"

    # Локации
    FBS_LOCATION_CODE: str = "PUSHKINO-ФБС"

    # Настройки Pydantic v2
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", case_sensitive=True, extra="ignore"
    )

    @model_validator(mode="after")
    def apply_rabbitmq_credentials(self) -> "Settings":
        """Allow raw credentials in env without manual URL escaping."""
        if self.RABBITMQ_USER is not None or self.RABBITMQ_PASSWORD is not None:
            url = URL(self.RABBITMQ_URL)
            if self.RABBITMQ_USER is not None:
                url = url.with_user(self.RABBITMQ_USER)
            if self.RABBITMQ_PASSWORD is not None:
                url = url.with_password(self.RABBITMQ_PASSWORD.get_secret_value())
            self.RABBITMQ_URL = str(url)
        return self

    @property
    def database_url(self) -> str:
        """Формирует URL для подключения к БД"""
        return f"postgresql://{self.DB_USER}:{self.DB_PASSWORD}@{self.DB_HOST}:{self.DB_PORT}/{self.DB_NAME}"


settings = Settings()
