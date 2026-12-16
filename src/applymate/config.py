from functools import lru_cache

from pydantic import Field, computed_field
from pydantic_settings import BaseSettings, SettingsConfigDict


DEFAULT_HIRING_PLATFORMS = (
    "linkedin.com,naukri.com,unstop.com,internshala.com,lever.co,greenhouse.io,"
    "myworkdayjobs.com,smartrecruiters.com"
)
DEFAULT_SHORTENERS = "bit.ly,tinyurl.com,t.co,goo.gl,cutt.ly,rb.gy"

DEFAULT_BRANCH_EQUIVALENTS: dict[str, list[str]] = {
    "cse": [
        "cse",
        "cs",
        "computer science",
        "computer science engineering",
        "computer science and engineering",
        "csen",
    ],
    "it": ["it", "information technology"],
    "ece": ["ece", "electronics", "electronics and communication", "electronics and communication engineering"],
    "ee": ["ee", "electrical", "electrical engineering"],
    "me": ["me", "mechanical", "mechanical engineering"],
}


def _csv(value: str) -> list[str]:
    return [part.strip().lower() for part in value.split(",") if part.strip()]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    secret_key: str = Field(default="dev-only-change-me", validation_alias="APPLYMATE_SECRET_KEY")
    database_url: str = Field(
        default="sqlite:///./applymate.db", validation_alias="APPLYMATE_DATABASE_URL"
    )
    demo_mode: bool = Field(default=False, validation_alias="APPLYMATE_DEMO_MODE")
    timezone: str = Field(default="Asia/Kolkata", validation_alias="APPLYMATE_TIMEZONE")
    public_base_url: str = Field(
        default="http://localhost:8000", validation_alias="APPLYMATE_PUBLIC_BASE_URL"
    )

    llm_backend: str = Field(default="gemini", validation_alias="APPLYMATE_LLM")
    gemini_api_key: str = Field(default="", validation_alias="GEMINI_API_KEY")
    gemini_model: str = Field(default="gemini-2.5-flash", validation_alias="GEMINI_MODEL")
    gemini_calls_per_minute: int = Field(default=10, validation_alias="GEMINI_CALLS_PER_MINUTE")
    groq_api_key: str = Field(default="", validation_alias="GROQ_API_KEY")

    google_client_id: str = Field(default="", validation_alias="GOOGLE_CLIENT_ID")
    google_client_secret: str = Field(default="", validation_alias="GOOGLE_CLIENT_SECRET")
    google_redirect_uri: str = Field(
        default="http://localhost:8000/gmail/callback",
        validation_alias="GOOGLE_REDIRECT_URI",
    )
    gmail_token_path: str = Field(
        default="./tokens/gmail_token.json", validation_alias="GMAIL_TOKEN_PATH"
    )

    twilio_account_sid: str = Field(default="", validation_alias="TWILIO_ACCOUNT_SID")
    twilio_auth_token: str = Field(default="", validation_alias="TWILIO_AUTH_TOKEN")
    twilio_whatsapp_from: str = Field(default="", validation_alias="TWILIO_WHATSAPP_FROM")
    twilio_voice_from: str = Field(default="", validation_alias="TWILIO_VOICE_FROM")
    twilio_webhook_base_url: str = Field(default="", validation_alias="TWILIO_WEBHOOK_BASE_URL")

    smtp_host: str = Field(default="", validation_alias="SMTP_HOST")
    smtp_port: int = Field(default=587, validation_alias="SMTP_PORT")
    smtp_user: str = Field(default="", validation_alias="SMTP_USER")
    smtp_password: str = Field(default="", validation_alias="SMTP_PASSWORD")
    smtp_from: str = Field(default="", validation_alias="SMTP_FROM")
    notify_email_enabled: bool = Field(default=False, validation_alias="NOTIFY_EMAIL_ENABLED")
    notify_whatsapp_enabled: bool = Field(default=False, validation_alias="NOTIFY_WHATSAPP_ENABLED")
    notifier_backend: str = Field(default="real", validation_alias="APPLYMATE_NOTIFIER")

    notify_hours_before_csv: str = Field(
        default="24,6", validation_alias="REMINDER_NOTIFY_OFFSETS_HOURS"
    )
    call_hours_before: int = Field(default=2, validation_alias="REMINDER_CALL_OFFSET_HOURS")
    call_retry_minutes: int = Field(default=15, validation_alias="APPLYMATE_CALL_RETRY_MINUTES")
    max_call_attempts: int = Field(default=2, validation_alias="APPLYMATE_MAX_CALL_ATTEMPTS")

    fetch_timeout_seconds: int = Field(default=10, validation_alias="FETCH_TIMEOUT_SECONDS")
    fetch_max_bytes: int = Field(default=2_000_000, validation_alias="FETCH_MAX_BYTES")
    fetch_max_redirects: int = Field(default=3, validation_alias="FETCH_MAX_REDIRECTS")
    fetch_max_links_per_message: int = Field(default=5, validation_alias="FETCH_MAX_LINKS_PER_MESSAGE")
    fetch_max_depth: int = Field(default=2, validation_alias="FETCH_MAX_DEPTH")
    fetch_max_pages_per_message: int = Field(default=5, validation_alias="FETCH_MAX_PAGES_PER_MESSAGE")

    known_hiring_platforms_csv: str = Field(
        default=DEFAULT_HIRING_PLATFORMS, validation_alias="KNOWN_HIRING_PLATFORMS"
    )
    url_shortener_domains_csv: str = Field(
        default=DEFAULT_SHORTENERS, validation_alias="URL_SHORTENER_DOMAINS"
    )

    credibility_weight_trusted_sender: int = Field(
        default=50, validation_alias="CREDIBILITY_WEIGHT_TRUSTED_SENDER"
    )
    credibility_weight_known_platform: int = Field(
        default=30, validation_alias="CREDIBILITY_WEIGHT_KNOWN_PLATFORM"
    )
    credibility_weight_company_domain: int = Field(
        default=30, validation_alias="CREDIBILITY_WEIGHT_COMPANY_DOMAIN"
    )
    credibility_verified_threshold: int = Field(
        default=60, validation_alias="CREDIBILITY_VERIFIED_THRESHOLD"
    )
    dedupe_fuzzy_threshold: int = Field(default=88, validation_alias="DEDUPE_FUZZY_THRESHOLD")

    branch_equivalents: dict[str, list[str]] = Field(
        default_factory=lambda: {k: list(v) for k, v in DEFAULT_BRANCH_EQUIVALENTS.items()}
    )

    @computed_field
    @property
    def notify_hours_before(self) -> list[int]:
        return [int(part.strip()) for part in self.notify_hours_before_csv.split(",") if part.strip()]

    @computed_field
    @property
    def reminder_call_offset_hours(self) -> int:
        return self.call_hours_before

    @computed_field
    @property
    def known_hiring_platforms(self) -> list[str]:
        return _csv(self.known_hiring_platforms_csv)

    @computed_field
    @property
    def url_shortener_domains(self) -> list[str]:
        return _csv(self.url_shortener_domains_csv)


@lru_cache
def get_settings() -> Settings:
    return Settings()
