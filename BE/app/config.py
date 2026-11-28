from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str
    test_database_url: str = ""
    session_secret: str = Field(min_length=32)
    cookie_secure: bool = False
    app_base_url: str = "http://localhost:5173"
    seed_staff_password: str = ""
    gemini_api_key: str = ""
    gemini_lite_model: str = "gemini-3.5-flash-lite"
    gemini_fast_model: str = "gemini-3.8-flash"
    gemini_strong_model: str = "gemini-4-neon"
    decision_model: str = "gemini-decision-1"
    tavily_api_key: str = ""
    gradium_api_key: str = ""
    gradium_voice_id_en: str = "Bla6SbVMczYnOhfK"
    gradium_voice_id_de: str = "Bla6SbVMczYnOhfK"
    smtp_host: str = "localhost"
    smtp_port: int = 1025
    mail_from: str = "arbiter@arbiter.test"
    playbook_path: str = "playbook/playbook.yaml"
    arbio_data_dir: str = "data/arbio"
    demo_mode: bool = False
    scheduler_tick_s: int = 30


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
