from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=BASE_DIR / ".env", extra="ignore")

    database_url: str = "postgresql+psycopg://portal:portal@localhost:5432/portal"
    session_ttl_hours: int = 24 * 7
    session_cookie_name: str = "portal_session"
    cookie_secure: bool = False  # set True behind HTTPS
    upload_dir: Path = BASE_DIR / "uploads"
    max_upload_mb: int = 25
    # Per-file cap for task submissions sent to the connected Google Drive
    # (CAD assemblies) — the browser uploads straight to Google, so this can
    # be far above max_upload_mb without touching the server's memory.
    drive_max_upload_mb: int = 4096
    # The portal frontend (5173) plus the public marketing website, which reads
    # the /api/public/* Hall of Fame endpoint. The website's production origins
    # are included so a browser-side fetch is allowed; server-side fetches from
    # Next.js aren't subject to CORS but cost nothing to permit.
    cors_origins: list[str] = [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:3000",
    ]
    # The public marketing site reads the /api/public/* Hall of Fame endpoint
    # from the browser. These origins are ALWAYS allowed, unioned in on top of
    # cors_origins — so a deploy-time CORS_ORIGINS override (which sets the
    # portal frontend's own origins and would otherwise drop these) can never
    # break the public site's read. Public, PII-free data only.
    public_site_origins: list[str] = [
        "https://mindtechrobotics.com",
        "https://www.mindtechrobotics.com",
    ]
    frontend_url: str = "http://localhost:5173"
    # Salt for hashing a website applicant's IP (used only to rate-limit the
    # public join form). Set a random value per deploy.
    application_ip_salt: str = "mtr-applications"

    @property
    def all_cors_origins(self) -> list[str]:
        """cors_origins (possibly overridden per-deploy) unioned with the public
        marketing-site origins, de-duplicated, order preserved."""
        return list(dict.fromkeys([*self.cors_origins, *self.public_site_origins]))

    # Google SSO (optional). Create OAuth credentials in Google Cloud Console
    # and register google_redirect_uri as an authorized redirect URI.
    google_client_id: str = ""
    google_client_secret: str = ""
    google_redirect_uri: str = "http://localhost:8000/api/auth/google/callback"
    # Domain allowlist for Google sign-in: comma-separated, checked against the
    # Workspace `hd` claim, or the email's own domain for personal accounts
    # (Gmail has no `hd`). Empty = no restriction. Set explicitly to lock down
    # to your org's Workspace domain, and add e.g. "gmail.com" to permit
    # personal accounts deliberately rather than by accident.
    google_allowed_domains: str = ""

    # Outbound mail (see app/core/mail.py). `disabled` | `cloudflare` | `smtp`.
    mail_backend: str = "disabled"
    mail_from_address: str = "portal@mindtechrobotics.com"
    mail_from_name: str = "MindTech Robotics"
    mail_reply_to: str = "support@mindtechrobotics.com"
    # Dues mail (collection notices, receipts, late reminders) goes out from
    # this alias of the mail account; empty = the default sender above.
    mail_finance_address: str = "finance@mindtechrobotics.com"
    mail_finance_name: str = "MTR Finance"
    # The daily dues mail job (finance/dues_jobs.py). Each season must also
    # turn its own mails on; this switch stops the job for a whole server.
    dues_jobs_enabled: bool = True
    cloudflare_account_id: str = ""
    cloudflare_api_token: str = ""  # needs Email Sending permission
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_ssl: bool = False  # True = implicit TLS (port 465); False = STARTTLS

    # AI assistant. `ai_provider`: "disabled" | "claude_code" (spawns the local
    # `claude` CLI on the developer's own logged-in subscription — local only,
    # refused when cookie_secure is on, i.e. behind real HTTPS in prod) |
    # "chain" (free-tier hosted models, tried in order; see providers/chain.py).
    ai_provider: str = "disabled"
    # "provider:model" links, first that answers wins; a link whose provider
    # has no key below is skipped. Providers: gemini, groq, openrouter,
    # cerebras, mistral (all OpenAI-compatible).
    ai_chain: str = "gemini:gemini-3.5-flash-lite,gemini:gemini-3.1-flash-lite,groq:openai/gpt-oss-120b"
    gemini_api_key: str = ""
    groq_api_key: str = ""
    openrouter_api_key: str = ""
    cerebras_api_key: str = ""
    mistral_api_key: str = ""
    ai_max_tool_rounds: int = 15
    claude_cli_path: str = "claude"
    ai_model_assistant: str = "sonnet"
    ai_model_bulk: str = "haiku"  # one-off batch jobs (inventory aliases)
    ai_model_planner: str = "opus"
    ai_run_timeout_s: int = 600
    # Where the spawned MCP server reaches this backend.
    ai_portal_url: str = "http://127.0.0.1:8000"
    ai_token_ttl_hours: int = 12
    # Semantic search: "fastembed" (local ONNX model) or "hash" (no semantics).
    ai_embedder: str = "fastembed"
    ai_embed_model: str = "BAAI/bge-small-en-v1.5"

    @property
    def google_allowed_domains_list(self) -> list[str]:
        return [d.strip().lower() for d in self.google_allowed_domains.split(",") if d.strip()]


settings = Settings()
