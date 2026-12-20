"""FastAPI application entry point."""

from contextlib import asynccontextmanager

from fastapi import FastAPI, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse

from app.config import get_settings
from app.core.logging_config import configure_logging, get_logger
from app.core.rate_limiter import (
    RateLimitExceeded,
    SlowAPIMiddleware,
    limiter,
    rate_limit_exceeded_handler,
)
from app.core.security_headers import SecurityHeadersMiddleware
from app.core.error_logging_middleware import ErrorLoggingMiddleware
from app.core.sentry_init import init_sentry
from app.core.json_utc import UTCJSONResponse
from app.db.database import engine, Base
from app.core.alembic_guard import verify_alembic_head
from app.api.v1 import (
    aplicaciones,
    entrevista,
    estilo_de_vida,
    org_tablero,
    sessions,
    profile,
    journal,
    routes,
    snapshots,
    advisor,
    auth,
    transcription,
    english_test,
    vocational_tests,
    study_preferences,
    busqueda,
    asesoria,
    fichas,
    onboarding_chat,
    ofertas,
    lead_profile,
    bot,
    bot_gratuito,
    prospectos,
    plan,
    admin_planes,
    pagos,
    outreach,
    schools,
    external_test_uploads,
    recommendations,
    reports,
    licenses,
    programs,
    admin,
    admin_stats_advanced,
    school_panel,
    programas_colegio,
    bitrix,
    privacy,
    gh_team,
    crm,
    notifications,
    tasks,
    commercial,
    clinical,
    school_admin,
    school_equipo,
    equipo_clinico,
    admin_equipo,
    parent_panel,
    me as me_router,
    users_admin,
    admin_search,
    admin_observability,
    admin_settings,
    admin_ai_audit,
    extracurriculars,
    parental_consent,
    cv as cv_router,
    lugares as lugares_router,
    institutions,
    human_intervention,
    hop_chat,
    career_gap,
    year_checkin,
    electives,
    journey_chat,
    tools,
    exam_prep,
    academic_profile,
    family_budget,
    counselor_sync,
    videos,
    logros,
)

# Configure logging early · structlog + PII masking (GH-S11)
configure_logging()
logger = get_logger(__name__)

# Sentry · no-op when SENTRY_DSN_BACKEND empty (GH-S11-INFRA-01)
sentry_active = init_sentry()
if sentry_active:
    logger.info("sentry.activated")
else:
    logger.info("sentry.no_op", reason="dsn_empty")

settings = get_settings()


async def _nonce_cleanup_loop() -> None:  # pragma: no cover
    """Background task: borra nonces expirados cada hora.

    GH-S11.5-BE-11: alternativa liviana a Heroku Scheduler para el cleanup
    de webhook_nonces. Corre dentro del proceso FastAPI como asyncio task.

    Decisión: se prefirió in-process sobre Heroku Scheduler porque:
      1. No requiere provisionar el add-on Scheduler.
      2. Cada dyno corre su propio loop pero la DELETE es idempotente.
      3. La tabla es pequena (TTL 10 min) por lo que el overhead es minimo.
    Si el volumen justifica un job centralizado, deshabilitar este loop
    via env var y activar Heroku Scheduler apuntando a:
      ``python -c "from app.core.webhook_replay import delete_expired_nonces; ..."``
    """
    import asyncio

    from app.db.database import SessionLocal
    from app.core.webhook_replay import delete_expired_nonces

    while True:
        await asyncio.sleep(3600)
        try:
            db = SessionLocal()
            try:
                delete_expired_nonces(db)
            finally:
                db.close()
        except Exception as exc:
            logger.warning("nonce_cleanup.error", error=str(exc))


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Lifespan handler · replaces deprecated @app.on_event (S11-BUG-04 · S12).

    F2-AUDIT-004: create_all() removed — Alembic is the single source of truth
    for schema. verify_alembic_head() runs at boot:
      - production  → RuntimeError if DB is not at head (fail-fast)
      - development/test → warning only (allows working without running migrations)
    """
    import asyncio

    logger.info(
        "startup",
        environment=settings.environment,
        version=settings.app_version,
        sentry_active=sentry_active,
        rate_limit_enabled=settings.rate_limit_enabled,
    )
    # F2-AUDIT-004: test env uses Base.metadata.create_all() internally (SQLite
    # in-memory + Alembic UUID incompatibility); all other envs check Alembic head.
    if settings.environment == "test":
        Base.metadata.create_all(bind=engine)
        logger.info("db.tables_ready", mode="create_all_test")
    else:
        verify_alembic_head(engine, settings.environment)
        logger.info("db.alembic_verified")

    # GH-S11.5-BE-11: nonce cleanup background task
    cleanup_task = asyncio.create_task(_nonce_cleanup_loop())
    logger.info("nonce_cleanup.started")

    yield

    cleanup_task.cancel()
    try:
        await cleanup_task
    except asyncio.CancelledError:
        pass
    logger.info("shutdown")


# Create FastAPI app
app = FastAPI(
    title="Mentoring API",
    description="Backend API for Mentoring · vocational orientation platform",
    version=settings.app_version,
    lifespan=lifespan,
    # Toda fecha-hora sale con zona UTC (`...Z`): la base las guarda sin zona
    # y el navegador las leía como hora local · ver app/core/json_utc.py.
    default_response_class=UTCJSONResponse,
)

# B-051 · gzip de respuestas grandes. Heroku no comprime por nosotros y la
# lista de /ofertas (2.511 programas) son ~2.8 MB de JSON sin comprimir.
app.add_middleware(GZipMiddleware, minimum_size=1024)

# Rate limiter (GH-S11-INFRA-04) registered before CORS
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, rate_limit_exceeded_handler)
app.add_middleware(SlowAPIMiddleware)

# Security headers (GH-S11-INFRA-05)
app.add_middleware(SecurityHeadersMiddleware)

# Error logging middleware (GH-SUPERADMIN-EXPERIENCE · Bloque K · 2026-05-05)
# Captures all unhandled exceptions and 5xx responses into the error_log table.
app.add_middleware(ErrorLoggingMiddleware)

# CORS — last in stack so its headers wrap everything below
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-Requested-With"],
    expose_headers=["X-Request-Id", "X-RateLimit-Limit", "X-RateLimit-Remaining"],
    max_age=600,
)

# Include routers
app.include_router(auth.router, prefix="/api/v1")
app.include_router(sessions.router, prefix="/api/v1")
app.include_router(profile.router, prefix="/api/v1")
app.include_router(journal.router, prefix="/api/v1")
app.include_router(routes.router, prefix="/api/v1")
app.include_router(snapshots.router, prefix="/api/v1")
app.include_router(advisor.router, prefix="/api/v1")
app.include_router(transcription.router, prefix="/api/v1")
app.include_router(english_test.router, prefix="/api/v1")
app.include_router(vocational_tests.router, prefix="/api/v1")
app.include_router(study_preferences.router, prefix="/api/v1")
app.include_router(ofertas.router, prefix="/api/v1")
app.include_router(busqueda.router, prefix="/api/v1")
app.include_router(asesoria.router, prefix="/api/v1")
app.include_router(fichas.router, prefix="/api/v1")
# Los lugares · el eje comun con el que Programas cruza los dos catalogos
# (instituciones autorizadas + programas investigados) para la lista y el mapa.
app.include_router(lugares_router.router, prefix="/api/v1")
app.include_router(onboarding_chat.router, prefix="/api/v1")
app.include_router(lead_profile.router, prefix="/api/v1")
app.include_router(bot.router, prefix="/api/v1")
app.include_router(bot_gratuito.router, prefix="/api/v1")
# G-1 · Sprint 4 · panel de prospectos (bot gratuito + perfilador + quiz).
app.include_router(prospectos.router, prefix="/api/v1")
app.include_router(plan.router, prefix="/api/v1")
# E-4 · Sprint 4 · el kit de aplicación de 12°.
app.include_router(aplicaciones.router, prefix="/api/v1")
# E-4 · Sprint 4 · el simulador de entrevista de admisión.
app.include_router(entrevista.router, prefix="/api/v1")
# E-3 · Sprint 4 · el cuestionario de estilo de vida y presupuesto de 11°.
app.include_router(estilo_de_vida.router, prefix="/api/v1")
# F-2 / F-4 · Sprint 4 · el tablero agregado y anónimo de una organización.
app.include_router(org_tablero.router, prefix="/api/v1")
app.include_router(admin_planes.router, prefix="/api/v1")
# Pantalla de pago (2026-11-29) · pasarela simulada por ahora.
app.include_router(pagos.router, prefix="/api/v1")
app.include_router(outreach.router, prefix="/api/v1")
app.include_router(schools.router, prefix="/api/v1")
app.include_router(external_test_uploads.router, prefix="/api/v1")
app.include_router(recommendations.router, prefix="/api/v1")
app.include_router(reports.router, prefix="/api/v1")
app.include_router(licenses.router, prefix="/api/v1")
app.include_router(programs.router, prefix="/api/v1")
app.include_router(admin.router, prefix="/api/v1")
# Bloque C · Sprint super_admin fixes 2026-05-03 · funnel/timeseries/cohorts/exports
app.include_router(admin_stats_advanced.router, prefix="/api/v1")
app.include_router(school_panel.router, prefix="/api/v1")
app.include_router(school_panel.public_router, prefix="/api/v1")
# 29-11 · la consulta de programas de la psicóloga y el admin del colegio: solo
# campos públicos, filtros SQL, sin IA ni plan (ver el docstring del módulo).
app.include_router(programas_colegio.router, prefix="/api/v1")
# Bitrix CRM Sync (GH-S10 · D-020 stub default · activation in S12)
app.include_router(bitrix.admin_router, prefix="/api/v1")
app.include_router(bitrix.webhook_router, prefix="/api/v1")
# Habeas Data privacy endpoints (GH-S11.5-BE-07 · D-026 · Ley 1581/2012)
app.include_router(privacy.router, prefix="/api/v1")
# GH internal team contact-request flow (GH-ROLES-001)
app.include_router(gh_team.students_router, prefix="/api/v1")
app.include_router(gh_team.gh_router, prefix="/api/v1")
# CRM enriched (GH-CRM-001 · 2026-05-03 · super_admin + gh_commercial)
app.include_router(crm.router, prefix="/api/v1")

# GH-COMMPROD · gh_commercial productivity sprint 2026-05-03
app.include_router(notifications.router, prefix="/api/v1")
app.include_router(tasks.router, prefix="/api/v1")
app.include_router(commercial.router, prefix="/api/v1")

# GH-ADVISOR-CLINICAL · gh_advisor clinical toolkit sprint 2026-05-04
app.include_router(clinical.router, prefix="/api/v1")
app.include_router(equipo_clinico.router, prefix="/api/v1")

# GH-SCHOOL-ADMIN · school_admin extended sprint 2026-05-04
app.include_router(school_admin.router, prefix="/api/v1")
app.include_router(school_equipo.router, prefix="/api/v1")
app.include_router(parent_panel.router, prefix="/api/v1")

# GH-STUDENT-EXPERIENCE · student-facing sprint 2026-05-05
app.include_router(me_router.router, prefix="/api/v1")

# GH-SUPERADMIN-EXPERIENCE · super_admin uplift sprint 2026-05-05
# Bloque A·B·E·F (users_admin) + C (search) + D·I·J·K·L (observability) +
# M·N·O·P (settings).
app.include_router(users_admin.router, prefix="/api/v1")
app.include_router(admin_equipo.router, prefix="/api/v1")
app.include_router(admin_search.router, prefix="/api/v1")
app.include_router(admin_observability.router, prefix="/api/v1")
app.include_router(admin_settings.router, prefix="/api/v1")
# M-001 · 2026-05-21 · panel auditoría IA (cliente request)
app.include_router(admin_ai_audit.router, prefix="/api/v1")
# F-001 · 2026-05-21 · actividades extracurriculares (cliente Fase 1 · etapa 1)
app.include_router(extracurriculars.router_me, prefix="/api/v1")
app.include_router(extracurriculars.router_gh, prefix="/api/v1")
app.include_router(parental_consent.router_me, prefix="/api/v1")
app.include_router(parental_consent.router_public, prefix="/api/v1")
app.include_router(parental_consent.router_admin, prefix="/api/v1")
app.include_router(cv_router.router_me, prefix="/api/v1")
app.include_router(cv_router.router_foto, prefix="/api/v1")
# Ruta ABIERTA (sin auth) · sirve el CV compartido. Su guardia no es un
# `Depends` de autenticación sino el flag `cv_public_link_enabled`, apagado por
# defecto: ver la cabecera de esa sección en `cv.py`.
app.include_router(cv_router.router_publico, prefix="/api/v1")
# GH-LOCAL-CLIENT-CATALOG · 2026-05-28 · catálogo instituciones (xlsx cliente)
app.include_router(institutions.router, prefix="/api/v1")
# F-006 · 2026-05-28 · notas privadas de Intervención Humana (advisor-only)
app.include_router(human_intervention.router, prefix="/api/v1")
# Fase C pieza C · 2026-06-09 · chat real de Hop (B-049)
app.include_router(hop_chat.router, prefix="/api/v1")
# Ruta del adulto profesional · auditoría de trayectoria + análisis de brecha
app.include_router(career_gap.router, prefix="/api/v1")
# Adaptador de sólo lectura sobre el mismo análisis, en el shape que ya
# consume `journey-compass/src/lib/professionalApi.ts` — ver el docstring del
# router en `career_gap.py` para el porqué de la fidelidad de datos.
app.include_router(career_gap.router_professional, prefix="/api/v1")
# Malla completa · fase 2 (memoria entre años) · qué dijo el año pasado vs hoy
# + check-in de evolución cuando vuelve en un grado nuevo
app.include_router(year_checkin.router, prefix="/api/v1")
# Reunión clienta 2026-08-24 · materias electivas recomendadas según el área
# de estudio ya declarada (y el colegio, si ya cargó qué ofrece)
app.include_router(electives.router, prefix="/api/v1")

# JR-JOURNEY-CHAT · el Journey como chat continuo (JP, reunión 24-08) ·
# aditivo y detrás de un flag propio (`journey_chat.FLAG`) · el wizard de
# siempre (`sessions.router`) no se toca.
app.include_router(journey_chat.router, prefix="/api/v1")

# Reunión clienta/JP 2026-08-24 (13:48) · la sección "Herramientas": las tres
# mini apps (Statement of Purpose · copy de postulación a un trabajo · hoja de
# vida por país). La tercera no tiene endpoints propios: es el selector de
# destino del CV, que ya vive en `cv.py`.
app.include_router(tools.router, prefix="/api/v1")

# Reunión clienta 2026-08-24 (40:22) · práctica para SAT e IELTS · material
# propio, NO el examen: *"yo lo que necesito es pasar el test, no que nadie me
# certifique"*. El encuadre legal completo está en `app/data/exam_prep.py`.
app.include_router(exam_prep.router, prefix="/api/v1")

# Reunión clienta 2026-08-24 (19:52) · videos de orientación · *"hay unas
# partes donde me gustaria irles poniendo como videos que yo tengo"*. Una sola
# tabla alimenta las dos superficies: esta galería y el ofrecimiento dentro del
# chat del Journey (ver `app/data/journey_videos.py`).
app.include_router(videos.router, prefix="/api/v1")

# Logros · AH 2026-08-28. Lee lo que el estudiante escribe ("soy el capitan del
# equipo de futbol") o el diploma que sube, y devuelve una ficha PARA CONFIRMAR.
# No guarda: eso sigue siendo de `POST /me/activities`, que ya existia.
app.include_router(logros.router, prefix="/api/v1")

# Counselor Sync (P2 de la revision Sprint 2) · "un reporte ejecutivo de
# progreso que el estudiante envia a su consejera antes de su reunion". Sin
# prefijo propio: monta rutas bajo /me y bajo /school, cada una con su control
# de acceso — ver la cabecera del router.
app.include_router(counselor_sync.router, prefix="/api/v1")

# Ficha academica (P3) · GPA, SAT, AP e IB. AH eligio que viva en "Mi perfil"
# como algo que el estudiante actualiza, no que se congele en el onboarding.
app.include_router(academic_profile.router, prefix="/api/v1")

# Calculadora financiera del acudiente (P8) · "modulo PRIVADO para ingresar
# presupuesto disponible para la educacion de su hijo". Privado de verdad: no
# toca las columnas de presupuesto del estudiante ni su recomendador.
app.include_router(family_budget.router, prefix="/api/v1")


@app.get("/health", tags=["Infra"])
async def health_check():
    """Readiness probe (GH-S11-INFRA-02).

    Returns 200 when DB connectivity is OK, 503 otherwise. Anthropic +
    Storage are reported as booleans without short-circuiting so
    monitoring can distinguish soft degradation from hard outage.
    """
    from sqlalchemy import text

    db_ok = True
    db_error: str | None = None
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as e:  # pragma: no cover · best effort
        db_ok = False
        db_error = str(e)[:200]

    anthropic_ok = bool(settings.anthropic_api_key)
    storage_ok = bool(settings.supabase_url and settings.supabase_service_key) or (
        settings.storage_backend == "stub"
    )

    payload = {
        "status": "healthy" if db_ok else "degraded",
        "version": settings.app_version,
        "environment": settings.environment,
        "checks": {
            "db_connected": db_ok,
            "anthropic_reachable": anthropic_ok,
            "storage_reachable": storage_ok,
            "sentry_active": sentry_active,
            "rate_limit_enabled": settings.rate_limit_enabled,
        },
    }
    if db_error:
        payload["db_error"] = db_error

    if not db_ok:
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, content=payload
        )
    return payload


@app.get("/health/live", tags=["Infra"])
async def liveness_probe():
    """Bare liveness · always 200 if process is up."""
    return {"status": "alive", "version": settings.app_version}


@app.get("/", tags=["Infra"])
async def root():
    """Root endpoint."""
    return {
        "message": "Welcome to Mentoring API",
        "docs": "/docs",
        "health": "/health",
    }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8000)
