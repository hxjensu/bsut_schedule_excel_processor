from pydantic_settings import BaseSettings

from src.secret_env import load_secret_environment

load_secret_environment()


class Settings(BaseSettings):
    DATABASE_URL: str = ""
    REDIS_HOST: str = ""
    REDIS_PORT: int = 6379
    REDIS_PASSWORD: str
    REDIS_CHANNEL: str = "file_events"
    
    MINIO_ENDPOINT: str = ""
    MINIO_ACCESS_KEY: str
    MINIO_SECRET_KEY: str
    MINIO_BUCKET: str = "excel-files"
    MINIO_SECURE: bool = False
    EXCEL_STRUCTURES_CONFIG_PATH: str | None = None
    # When true, worker will wait for DB tables to exist before starting.
    DB_WAIT_TABLES: str | None = None  # comma-separated table names to wait for
    DB_WAIT_TIMEOUT: int = 300
    DB_WAIT_INTERVAL: int = 2

    class Config:
        env_file = ".env.local"


settings = Settings()
