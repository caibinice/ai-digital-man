from __future__ import annotations

import configparser
import os
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote_plus

SERVER_DIR = Path(__file__).resolve().parents[2]
REPO_ROOT = SERVER_DIR.parent
DATA_DIR = REPO_ROOT / "data"
PERSONAS_DIR = REPO_ROOT / "personas"
WEB_DIST_DIR = REPO_ROOT / "web" / "dist"
CREDENTIALS_MD_PATH = REPO_ROOT / "credentials.md"


def _load_dotenv_file(dotenv_path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not dotenv_path.exists():
        return values
    for raw_line in dotenv_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        values[k.strip()] = v.strip().strip('"').strip("'")
    return values


def _parse_local_credentials_md(md_path: Path) -> configparser.ConfigParser:
    parser = configparser.ConfigParser()
    if not md_path.exists():
        return parser
    text = md_path.read_text(encoding="utf-8")
    match = re.search(r"```ini\s*(.*?)\s*```", text, flags=re.DOTALL)
    ini_body = match.group(1) if match else text
    try:
        parser.read_string(ini_body)
    except configparser.Error:
        pass
    return parser


@dataclass(slots=True)
class Settings:
    app_env: str
    app_host: str
    app_port: int
    database_url: str
    bootstrap_admin_username: str
    bootstrap_admin_password: str
    default_model_provider: str
    deepseek_base_url: str
    deepseek_model: str
    deepseek_api_key: str
    qq_bot_app_id: str
    qq_bot_app_secret: str
    bocha_api_key: str = ""
    tavily_api_key: str = ""
    pgvector_enabled: bool = False
    session_cookie_name: str = "adm_session"
    session_ttl_days: int = 30
    allowed_origins: tuple[str, ...] = (
        "http://127.0.0.1:8000",
        "http://localhost:8000",
        "http://127.0.0.1:5173",
        "http://localhost:5173",
    )

    @property
    def is_production(self) -> bool:
        return self.app_env.lower() == "production"


def load_settings() -> Settings:
    dotenv_vals = {
        **_load_dotenv_file(REPO_ROOT / ".env"),
        **_load_dotenv_file(SERVER_DIR / ".env"),
    }

    def get_val(key: str, default: str = "") -> str:
        if key in os.environ and os.environ[key] != "":
            return os.environ[key]
        return dotenv_vals.get(key, default)

    app_env = get_val("APP_ENV", "local")
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    default_sqlite_url = f"sqlite+aiosqlite:///{(DATA_DIR / 'digital_man.db').as_posix()}"
    explicit_db_url = get_val("DATABASE_URL", "")
    database_url = explicit_db_url or default_sqlite_url
    pgvector_enabled = get_val("PGVECTOR_ENABLED", "false").lower() in ("1", "true", "yes")

    admin_user = get_val("BOOTSTRAP_ADMIN_USERNAME", "admin")
    default_admin_pwd = "" if app_env.lower() == "production" else "abcd1234!"
    admin_pwd = get_val("BOOTSTRAP_ADMIN_PASSWORD", default_admin_pwd)
    if app_env.lower() == "production" and not admin_pwd:
        raise RuntimeError("BOOTSTRAP_ADMIN_PASSWORD must be explicitly configured in production.")

    deepseek_base = get_val("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
    deepseek_model = get_val("DEEPSEEK_MODEL", "deepseek-flash")
    deepseek_key = get_val("DEEPSEEK_API_KEY", "")
    qq_app_id = get_val("QQ_BOT_APP_ID", "")
    qq_app_secret = get_val("QQ_BOT_APP_SECRET", "")
    bocha_key = get_val("BOCHA_API_KEY", "")
    tavily_key = get_val("TAVILY_API_KEY", "")

    if app_env.lower() == "local":
        creds = _parse_local_credentials_md(CREDENTIALS_MD_PATH)
        if creds.has_section("deepseek.api"):
            if not deepseek_key:
                deepseek_key = creds.get("deepseek.api", "api-key", fallback="")
            if not os.environ.get("DEEPSEEK_BASE_URL"):
                deepseek_base = creds.get("deepseek.api", "base-url", fallback=deepseek_base)
            if not os.environ.get("DEEPSEEK_MODEL"):
                raw_model = creds.get("deepseek.api", "model", fallback=deepseek_model)
                deepseek_model = "deepseek-flash" if raw_model == "deepseek-v4-flash" else raw_model
        if creds.has_section("qq.bot.zhixia"):
            if not qq_app_id:
                qq_app_id = creds.get("qq.bot.zhixia", "app-id", fallback="")
            if not qq_app_secret:
                qq_app_secret = creds.get("qq.bot.zhixia", "app-secret", fallback="")
        if creds.has_section("web.search"):
            if not bocha_key:
                bocha_key = creds.get("web.search", "bocha-api-key", fallback="")
            if not tavily_key:
                tavily_key = creds.get("web.search", "tavily-api-key", fallback="")
        if not explicit_db_url and creds.has_section("postgres.local"):
            pg_host = creds.get("postgres.local", "host", fallback="127.0.0.1")
            pg_port = creds.get("postgres.local", "port", fallback="5432")
            pg_db = creds.get("postgres.local", "database", fallback="ai_digital_man")
            pg_user = creds.get("postgres.local", "user", fallback="postgres")
            pg_pwd = creds.get("postgres.local", "password", fallback="")
            database_url = (
                f"postgresql+asyncpg://{quote_plus(pg_user)}:{quote_plus(pg_pwd)}"
                f"@{pg_host}:{pg_port}/{pg_db}"
            )

    default_provider = get_val(
        "DEFAULT_MODEL_PROVIDER",
        "deepseek" if deepseek_key else "mock",
    )

    return Settings(
        app_env=app_env,
        app_host=get_val("APP_HOST", "127.0.0.1"),
        app_port=int(get_val("APP_PORT", "8000")),
        database_url=database_url,
        bootstrap_admin_username=admin_user,
        bootstrap_admin_password=admin_pwd,
        default_model_provider=default_provider,
        deepseek_base_url=deepseek_base.rstrip("/"),
        deepseek_model=deepseek_model,
        deepseek_api_key=deepseek_key,
        qq_bot_app_id=qq_app_id,
        qq_bot_app_secret=qq_app_secret,
        bocha_api_key=bocha_key,
        tavily_api_key=tavily_key,
        pgvector_enabled=pgvector_enabled,
    )


settings = load_settings()
