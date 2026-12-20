from pydantic_settings import BaseSettings
from pydantic import computed_field, model_validator
from functools import lru_cache
import os

# Default CORS origins for development
DEFAULT_CORS_ORIGINS = [
    "http://localhost:5173",
    "http://localhost:5174",
    "http://localhost:5175",
    "http://localhost:3000",
    "http://localhost:3001",
    "http://localhost:8080",
    "http://localhost:8081",
    "http://127.0.0.1:5173",
    "http://127.0.0.1:5174",
    "http://127.0.0.1:5175",
    "http://127.0.0.1:3000",
    "http://127.0.0.1:3001",
    "http://127.0.0.1:8080",
    "http://127.0.0.1:8081",
]


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

    # Database
    database_url: str = "postgresql://localhost/grasshopper"

    # Anthropic API
    anthropic_api_key: str = ""

    # OpenAI API (for Whisper transcription)
    openai_api_key: str = ""

    # Environment
    environment: str = "development"

    # CORS - comma-separated string from env var
    cors_origins_str: str = ""

    @computed_field
    @property
    def cors_origins(self) -> list[str]:
        """Parse CORS origins from comma-separated string."""
        if self.cors_origins_str:
            return [origin.strip() for origin in self.cors_origins_str.split(',') if origin.strip()]
        return DEFAULT_CORS_ORIGINS

    # AI Settings
    # Fase C2 (2026-06-12) · upgrade a claude-sonnet-4-6: mismo precio que
    # 4-5 ($3/$15 MTok), mejor calidad. Verificado contra la guía de
    # migración: el backend no usa prefills de assistant (lo único que 4.6
    # rechaza de nuestro uso) y solo enviamos temperature (no top_p).
    # .env puede seguir sobreescribiendo AI_MODEL para experimentación.
    ai_model: str = "claude-sonnet-4-6"
    # H-3 · Sprint 4 · modelo para EXTRAER puntajes de un reporte externo (PDF de
    # iStrong, MBTI, Big 5, RIASEC) a JSON. Es una tarea mecánica: no necesita el
    # modelo de redacción, y con reportes largos ese era el cuello de botella
    # ("cuando le subo reportes de exámenes se demora mucho"). Se adoptó porque
    # acierta lo mismo que el anterior en las 12 muestras de
    # `samples/external-tests/golden_expected.json` (ver el test).
    ai_model_extraccion: str = "claude-haiku-5-5"
    ai_max_tokens: int = 1024
    ai_temperature: float = 0.7

    # JWT Authentication
    jwt_secret_key: str = "grasshopper-poc-secret-key-change-in-production"
    jwt_algorithm: str = "HS256"
    jwt_access_token_expire_minutes: int = 60 * 24 * 7  # 7 days

    # Storage (GH-S3-INFRA-04 · D-010 Supabase Storage)
    # In S3 these stay empty so storage_service.py uses the stub backend.
    # Real values land in S12 alongside Heroku/Netlify cutover.
    storage_backend: str = ""  # "supabase" | "stub" · auto if empty
    supabase_url: str = ""
    supabase_service_key: str = ""
    supabase_storage_bucket: str = "grasshopper-uploads"

    # Email transactional (GH-S7 · D-016 Resend default + stub fallback)
    # In S7 these stay empty so email_service.py uses the stub backend.
    # Real provisioning (Resend API key + DKIM/SPF + verified domain) lands in S12.
    resend_api_key: str = ""
    # S5-09 (2026-11-27) · el remitente por defecto era hola@grasshopper.co, un
    # dominio que NO está verificado en Resend: todos los correos (contraseña,
    # consentimiento parental, informe) se rechazaban. Producción tenía
    # RESEND_FROM_EMAIL con un dominio verificado, pero el código solo leía
    # EMAIL_FROM. Ahora: EMAIL_FROM → RESEND_FROM_EMAIL → el remitente verificado.
    # Para cambiar al dominio de Mentoring, primero verificarlo en resend.com/domains.
    email_from: str = ""
    resend_from_email: str = ""

    # Bitrix CRM integration (GH-S10 · D-020 stub default · activation in S12)
    # If BITRIX_WEBHOOK_URL is empty → bitrix_client operates in stub mode
    # (logs payloads, returns synthetic IDs, marks provider=stub in sync log).
    # BITRIX_INBOUND_SECRET is the HMAC secret for /webhooks/bitrix/inbound.
    # BITRIX_INBOUND_ENABLED gates the inbound webhook (501 when disabled).
    # BITRIX_NOTIFY_EMAIL receives failure notifications after N retries.
    # BITRIX_RATE_LIMIT_RPS caps outbound calls (Bitrix REST default ~2 r/s).
    bitrix_webhook_url: str = ""
    bitrix_user_token: str = ""
    bitrix_inbound_secret: str = ""
    bitrix_inbound_enabled: bool = False
    # Bitrix24 official webhooks send `application_token` in form-data body
    # (apidocs.bitrix24.com/api-reference/events). When this is set we accept
    # form-urlencoded inbound and validate against application_token instead
    # of the legacy HMAC `X-Hopper-Signature` (kept for proxy/test flows).
    bitrix_application_token: str = ""
    bitrix_notify_email: str = ""
    bitrix_rate_limit_rps: float = 2.0
    bitrix_max_attempts: int = 4
    # Allow tests to short-circuit retries (seconds) · production keeps tenacity defaults.
    bitrix_retry_min_wait_s: float = 2.0
    bitrix_retry_max_wait_s: float = 128.0

    # Sentry (GH-S11-INFRA-01 · DSN empty → no-op SDK)
    sentry_dsn_backend: str = ""
    sentry_environment: str = "development"
    sentry_traces_sample_rate: float = 0.05
    sentry_release: str = ""

    # Intérprete de la búsqueda (`interprete_busqueda.py`) · vacío = su `MODELO`.
    # Existe para que el próximo retiro de un modelo de OpenAI se arregle sin desplegar.
    interprete_modelo: str = ""

    # MCP de las asesoras (`/v1/asesoria`) · token compartido con Vercel.
    # Vacío = el router responde 503: apagado por defecto (2026-12-07).
    mcp_service_token: str = ""

    # Escritura de fichas verificadas (`PUT /v1/asesoria/.../ficha`, `/visas/...`) ·
    # la usa el agente de investigación de la app de leads. Es OTRO token a
    # propósito: el MCP solo lee, y si su token se filtra no debe poder cambiar
    # lo que se le dice a una familia. Vacío = la escritura responde 503.
    fichas_service_token: str = ""

    # Rate limiting (GH-S11-INFRA-04 · slowapi · per-IP defaults)
    rate_limit_enabled: bool = True
    rate_limit_login: str = "5/minute"
    rate_limit_register: str = "3/minute"
    rate_limit_invitations_accept: str = "10/minute"
    rate_limit_programs_import: str = "5/hour"
    rate_limit_programs_review: str = "30/hour"
    rate_limit_external_test_upload: str = "10/hour"
    rate_limit_reports_send: str = "5/hour"
    rate_limit_parental_consent: str = "10/hour"  # M-006 · envío de email + firma
    rate_limit_lead_submit: str = "10/minute"  # quiz público de leads · inserta en DB
    # Bot perfilador · público Y con llamada de IA en cada turno. Más estricto
    # que el quiz a propósito: aquí cada request cuesta tokens, no solo un INSERT.
    rate_limit_bot_turn: str = "20/minute"
    rate_limit_default: str = "120/minute"

    # ---- RM-1 · acompañamiento periódico ----
    # APAGADO POR DEFECTO Y A PROPÓSITO. Permite desplegar el motor a producción
    # y correrlo de verdad —con datos reales, con el scheduler puesto— sin que
    # le llegue nada a nadie. Se prende cuando la clienta apruebe la cadencia y
    # quién firma los mensajes, que son decisiones suyas.
    outreach_enabled: bool = False
    # Secreto compartido con Heroku Scheduler. Sin valor, el endpoint responde
    # 503: es preferible que el cron falle a que quede una URL pública capaz de
    # disparar correos a toda la base.
    outreach_cron_secret: str = ""
    # Tope por corrida · red de seguridad contra un error de detección que
    # intente escribirle a la base entera de golpe.
    outreach_max_por_corrida: int = 50
    # Tope por IP de /outreach/run y /outreach/preview. En `run` complementa al
    # secreto: sin tope, probar secretos por fuerza bruta es viable.
    rate_limit_outreach: str = "10/minute"

    # Security headers (GH-S11-INFRA-05 · HSTS · CSP · X-Frame-Options · etc.)
    security_headers_enabled: bool = True
    # comma-separated extra connect-src hosts (e.g. "https://api.openai.com")
    csp_extra_connect_src: str = ""

    # Webhook replay protection (GH-S11 · hardening S10)
    webhook_timestamp_tolerance_s: int = 300  # 5 min
    webhook_nonce_ttl_s: int = 600  # 10 min

    # Bitrix inbound webhook payload cap (GH-S11.5-BE-10 · DoS mitigation)
    # Real Bitrix event payloads are well under 50 KB; 1 MB is a generous ceiling.
    # Set to 0 to disable the cap (not recommended in production).
    bitrix_max_payload_kb: int = 1024  # 1 MB default

    # Structured logging (GH-S11 · structlog)
    log_format: str = "json"  # "json" | "console"
    log_level: str = "INFO"

    # Application version (GH-S11 · health check + Sentry release)
    app_version: str = "1.0.0"

    # Clinical PDF generation (GH-LOCAL-QA-RONDA2 · B-014)
    # WeasyPrint depends on GTK runtime (cairo · pango · gdk-pixbuf · libgobject)
    # which is not available out of the box on Windows. On environments where
    # the GTK shared libs are missing, set CLINICAL_PDF_ENABLED=false in .env
    # to short-circuit the endpoint with a clean 503 instead of crashing with
    # `OSError: cannot load library 'libgobject-2.0-0'`.
    # Default True · production (Heroku w/ apt buildpack) keeps it on.
    clinical_pdf_enabled: bool = True

    # Enlace público de la hoja de vida · APAGADO por defecto, y así se queda
    # hasta que la clienta lo autorice. Los usuarios de esta plataforma son
    # menores: publicar nombre y colegio en una URL sin autenticación no es una
    # decisión de ingeniería. El código existe y está probado; encenderlo es
    # poner CV_PUBLIC_LINK_ENABLED=true, y esa es una decisión de negocio.
    cv_public_link_enabled: bool = False

    # Habeas Data · privacy policy versioning (GH-S11.5-BE-07 · D-026)
    # Bump when policy text changes materially → forces re-acceptance.
    privacy_policy_version: str = "1.0.0"
    privacy_dpo_email: str = "privacidad@grasshopper.co"

    # SLA thresholds (GH-COMMPROD-B4 · gh_commercial productivity sprint)
    # `pending` for >N hours → breach · `contacted` for >N days → breach ·
    # `qualified` for >N days → breach. UI warning at ~70% of threshold.
    sla_pending_breach_hours: int = 24
    sla_contacted_breach_days: int = 7
    sla_qualified_breach_days: int = 14

    # Web Push (GH-COMMPROD-A2)
    # Generate VAPID keys with `npx web-push generate-vapid-keys` ·
    # empty disables push fan-out (in-app notifications still work).
    vapid_public_key: str = ""
    vapid_private_key: str = ""
    vapid_subject: str = "mailto:ops@grasshopper.app"

    # Origin validation for invitation accept-URL generation (GH-F1-SECURITY · Tarea 3)
    # Comma-separated list of allowed origins.
    # Used by _build_accept_url in school_panel.py to prevent open-redirect /
    # phishing via forged Origin headers in invitation emails.
    # Default: production Netlify URL + local dev origins.
    allowed_origins_str: str = (
        "https://grasshopper-app.netlify.app,"
        "http://localhost:5173,"
        "http://localhost:5174,"
        "http://127.0.0.1:5173"
    )

    @computed_field
    @property
    def allowed_origins_set(self) -> set:
        """Parse allowed_origins_str into a set for O(1) lookup."""
        return {o.strip().rstrip("/") for o in self.allowed_origins_str.split(",") if o.strip()}

    # Canonical frontend base URL (used as ultimate fallback in _build_accept_url).
    frontend_base_url: str = "https://grasshopper-app.netlify.app"

    # G-4 · Sprint 4 · a dónde va el aviso de prospecto caliente y el resumen de
    # tibios. Vacío (por defecto) = a cada usuario con rol comercial activo. Con
    # valor (una o varias direcciones separadas por coma) = solo ahí. Decidido
    # por JP el 2026-10-31.
    aviso_prospectos_email: str = ""
    # S5-18 · Sprint 5 · a dónde va el aviso de "un estudiante pidió consultor".
    # Misma regla que la de arriba (vacío = a los comerciales activos; con valor,
    # una o varias direcciones separadas por coma = solo ahí), pero aparte: así
    # cambiar a quién llegan las solicitudes no desvía los avisos de prospectos.
    # JP pidió el 2026-11-27 que por ahora llegue a su correo (config de Heroku).
    aviso_solicitudes_email: str = ""

    @model_validator(mode="after")
    def _assert_production_secrets(self) -> "Settings":
        """GH-F1-SECURITY · Tarea 2 · fail fast on boot when secrets are insecure.

        Rules (only enforced when environment == 'production'):
          - JWT_SECRET_KEY must NOT be the default POC placeholder and must NOT
            be empty.
          - FIELD_ENCRYPTION_KEY must NOT be empty (checked in crypto.py at
            import time, but also validated here for early boot failure).

        TODO (JP · Heroku):
          Before merging to main / deploying to Heroku run:
            heroku config:set JWT_SECRET_KEY=$(python -c "import secrets; print(secrets.token_urlsafe(64))") -a grasshopper-api
          Verify with:
            heroku config:get JWT_SECRET_KEY -a grasshopper-api
        """
        _POC_PREFIX = "grasshopper-poc-secret-key"
        if self.environment == "production":
            if (
                not self.jwt_secret_key
                or self.jwt_secret_key.startswith(_POC_PREFIX)
            ):
                raise RuntimeError(
                    "JWT_SECRET_KEY must be set to a strong secret in production. "
                    "The default POC placeholder is NOT safe. "
                    "Run: python -c \"import secrets; print(secrets.token_urlsafe(64))\""
                    " and set it as JWT_SECRET_KEY in Heroku config vars."
                )
        return self

    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"


@lru_cache()
def get_settings() -> Settings:
    """Get cached settings instance."""
    return Settings()
