import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import dotenv_values


@dataclass(frozen=True)
class Config:
    root: Path
    key: str
    base: str
    models: tuple[str, ...]
    public: str
    password: str
    client_id: str
    secret: str
    template: str
    card_key: str
    host: str
    port: int
    data_dir: Path
    log_dir: Path

    @classmethod
    def load(cls) -> "Config":
        root = Path(__file__).resolve().parents[1]
        values = {
            **os.environ,
            **{k: v for k, v in dotenv_values(root / ".env").items() if v is not None},
        }
        models = tuple(
            dict.fromkeys(
                m.strip() for m in values.get("LLM_MODELS", "gpt-4.1-mini").split(",") if m.strip()
            )
        )
        if not models:
            raise ValueError("LLM_MODELS 需要至少一个模型")
        host = os.environ.get("HOST") or values.get("HOST", "127.0.0.1")
        password = values.get("ADMIN_PASSWORD", "")
        if host not in {"localhost", "127.0.0.1", "::1"} and not password:
            raise ValueError("公开监听需要先设置 ADMIN_PASSWORD")
        return cls(
            root,
            values.get("LLM_API_KEY", values.get("OPENAI_API_KEY", "")),
            values.get(
                "LLM_BASE_URL", values.get("OPENAI_BASE_URL", "https://api.openai.com/v1")
            ).rstrip("/"),
            models,
            (
                values.get("PUBLIC_BASE_URL")
                or values.get("RENDER_EXTERNAL_URL")
                or "http://127.0.0.1:8000"
            ).rstrip("/"),
            password,
            values.get("DINGTALK_CLIENT_ID", ""),
            values.get("DINGTALK_CLIENT_SECRET", ""),
            values.get("DINGTALK_CARD_TEMPLATE_ID", ""),
            values.get("DINGTALK_CARD_KEY", "content"),
            host,
            int(values.get("PORT", "8000")),
            Path(values.get("DATA_DIR", root / "data")).expanduser(),
            Path(values.get("LOG_DIR", root / "logs")).expanduser(),
        )
