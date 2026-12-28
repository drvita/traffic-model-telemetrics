from __future__ import annotations

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict

_NON_PROD_ENVS = {"development", "dev", "test", "local"}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    APP_NAME: str = "Rec-Cam Central Server"
    APP_ENV: str = "development"
    HOST: str = "0.0.0.0"
    PORT: int = 8000

    DATABASE_URL: str = "postgresql+asyncpg://reccam:reccam_dev_password@postgres:5432/reccam_central"
    REDIS_URL: str = "redis://redis:6379/0"
    JWT_SECRET_KEY: str = "dev_change_this_secret_key"
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 480

    STORAGE_DIR: str = "/app/storage/events"
    MODELS_DIR: str = "/app/models"
    AUTO_MIGRATE: bool = True

    MAX_FRAME_SIZE_BYTES: int = 5 * 1024 * 1024
    MIN_BURST_FRAMES: int = 15
    MAX_EVENT_FRAMES: int = 120
    REDIS_WORKERS: int = 2
    REDIS_FACE_QUEUE: str = "reccam:queue:face_eval"
    REDIS_OPERATOR_PUBSUB: str = "reccam:pubsub:operator_events"
    LIVE_MAX_TTL_SECONDS: int = 300
    FACE_TRUSTED_SIMILARITY_THRESHOLD: float = 0.65
    FACE_INTRUDER_SIMILARITY_THRESHOLD: float = 0.60
    CORS_ORIGINS: str = "http://localhost:3000,http://127.0.0.1:3000"

    # Servidor MCP de solo lectura (fail-closed si MCP_API_KEY está vacío)
    MCP_ENABLED: bool = True
    MCP_API_KEY: str = ""

    # Seed exclusivo de desarrollo/pruebas (bloqueado en producción)
    SEED_DEV_DATA: bool = True
    SEED_CLIENT_CODE: str = "CLI-DEV-001"
    SEED_CLIENT_NAME: str = "Residencia Demo Desarrollo"
    SEED_EDGE_DEVICE_IDS: str = "dev-mac-webcam-001,rpi5-cliente-001"
    SEED_EDGE_API_KEY: str = "dev-edge-api-key"
    SEED_CAMERA_CHANNELS: str = "1,4,6,7"
    SEED_OPERATOR_EMAIL: str = "admin@reccam.local"
    SEED_OPERATOR_NAME: str = "Operador Admin (Dev)"
    SEED_OPERATOR_PASSWORD: str = "Admin1234!"

    @property
    def is_production(self) -> bool:
        """Retorna True para cualquier entorno distinto de dev/test/local (fail-closed)."""
        return self.APP_ENV.strip().lower() not in _NON_PROD_ENVS

    @property
    def should_seed_dev_data(self) -> bool:
        """El seed de pruebas solo se habilita explícitamente fuera de producción."""
        return (not self.is_production) and bool(self.SEED_DEV_DATA)

    @property
    def worker_count(self) -> int:
        """Acota el pool de workers Redis entre 2 y 8 según arquitectura."""
        return max(2, min(8, int(self.REDIS_WORKERS)))

    @property
    def cors_origins_list(self) -> list[str]:
        return [origin.strip() for origin in self.CORS_ORIGINS.split(",") if origin.strip()]

    @property
    def seed_device_id_list(self) -> list[str]:
        return [d.strip() for d in self.SEED_EDGE_DEVICE_IDS.split(",") if d.strip()]

    @property
    def seed_camera_channel_list(self) -> list[int]:
        channels: list[int] = []
        for raw in self.SEED_CAMERA_CHANNELS.split(","):
            val = raw.strip()
            if val.isdigit() and int(val) >= 1:
                channels.append(int(val))
        return channels

    @property
    def sync_database_url(self) -> str:
        """Convierte DATABASE_URL a driver síncrono psycopg para Alembic y checks de arranque."""
        url = self.DATABASE_URL
        if url.startswith("postgresql+asyncpg://"):
            return url.replace("postgresql+asyncpg://", "postgresql+psycopg://", 1)
        if url.startswith("postgresql://"):
            return url.replace("postgresql://", "postgresql+psycopg://", 1)
        return url


@lru_cache
def get_settings() -> Settings:
    return Settings()
