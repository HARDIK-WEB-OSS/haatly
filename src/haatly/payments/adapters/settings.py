from enum import StrEnum
from typing import Self

from pydantic import SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class ProviderKind(StrEnum):
    RAZORPAY = "razorpay"
    FAKE = "fake"


class InsecurePaymentSettingsError(ValueError):
    pass


class PaymentSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="HAATLY_", env_file=".env", extra="ignore", hide_input_in_errors=True
    )

    environment: str = "development"
    payments_provider: ProviderKind = ProviderKind.FAKE
    razorpay_key_id: SecretStr = SecretStr("")
    razorpay_key_secret: SecretStr = SecretStr("")
    razorpay_webhook_secret: SecretStr = SecretStr("")
    razorpay_base_url: str = "https://api.razorpay.com"
    razorpay_timeout_seconds: float = 10.0
    order_hold_seconds: int = 600
    payments_poll_every_seconds: float = 60.0
    orders_expire_every_seconds: float = 30.0

    @model_validator(mode="after")
    def refuse_fake_or_missing_keys_in_production(self) -> Self:
        if self.environment != "production":
            return self
        if self.payments_provider is not ProviderKind.RAZORPAY:
            raise InsecurePaymentSettingsError("production must use Razorpay")
        secrets = (self.razorpay_key_id, self.razorpay_key_secret, self.razorpay_webhook_secret)
        if not all(secret.get_secret_value() for secret in secrets):
            raise InsecurePaymentSettingsError("production needs the three Razorpay secrets")
        if not self.razorpay_base_url.startswith("https://"):
            raise InsecurePaymentSettingsError("the Razorpay URL must be https")
        if not 1 <= self.order_hold_seconds <= 3600:
            raise InsecurePaymentSettingsError("the order hold must be 1 to 3600 seconds")
        return self
