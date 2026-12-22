"""Chat real de Hop · Fase C pieza C (B-049) · 2026-06-09.

Hasta ahora el FE servía respuestas enlatadas client-side. Este servicio
arma el contexto real del estudiante y llama a Claude:

  - Perfil consolidado CACHEADO (`consolidation_service.get_cached_profile`)
    · NUNCA dispara generación síncrona dentro del chat. Sin cache válido,
    Hop invita a completar journey/tests.
  - Constraints declarados del User (presupuesto · países · inglés CEFR).
  - Oferta opcional (`Program`) por UUID, slug o program_id. Campos
    financieros NULL se presentan como "a confirmar" (migración 048).
  - Historial capado server-side a los últimos 12 turnos.
  - Tracking M-001 vía `record_ai_usage` (best-effort, en éxito y error).
"""
from __future__ import annotations

import logging
import uuid as uuid_mod
from typing import List, Optional, Tuple

from sqlalchemy.orm import Session as DBSession

from app.config import get_settings
from app.core.ai_client import call_claude_chat, load_prompt
from app.db.models import Program, Session, User
from app.schemas.hop_chat import HopChatTurn
from app.services.ai_usage_service import record_ai_usage
from app.services.ai_service import format_onboarding_context
from app.services.consolidation_service import get_cached_profile

logger = logging.getLogger(__name__)
settings = get_settings()

PROMPT_NAME = "hop_chat"
PROMPT_VERSION = "hop_chat_v1"

# Cap server-side del historial · el contrato acepta hasta 20 turnos pero
# solo los últimos 12 viajan a la IA (costo/contexto).
MAX_HISTORY_TURNS = 12

NO_PROFILE_BLOCK = (
    "(El estudiante aún no tiene perfil consolidado — invítalo a completar "
    "su journey y tests)"
)
NO_OFERTA_BLOCK = "(El estudiante no está consultando ninguna oferta específica)"
A_CONFIRMAR = "a confirmar"


# ---------------------------------------------------------------------------
# Bloques de contexto
# ---------------------------------------------------------------------------


def _build_profile_block(db: DBSession, user: User) -> Tuple[str, bool]:
    """Perfil consolidado cacheado · (texto, profile_used).

    Usa SOLO el cache (sin regeneración síncrona). Un cache invalidado o
    vacío cuenta como "sin perfil".
    """
    row = get_cached_profile(db, user.id)
    if row is None or row.invalidated_at is not None or not row.profile_data:
        return NO_PROFILE_BLOCK, False

    data = row.profile_data if isinstance(row.profile_data, dict) else {}
    if not data:
        return NO_PROFILE_BLOCK, False

    lines: List[str] = []
    summary = data.get("summary_narrative")
    if summary:
        lines.append(f"Resumen: {summary}")
    for label, key in (
        ("Fortalezas", "strengths"),
        ("Intereses", "interests"),
        ("Valores", "values"),
        ("Caminos profesionales sugeridos", "suggested_career_paths"),
    ):
        items = data.get(key) or []
        if items:
            lines.append(f"{label}: {', '.join(str(i) for i in items)}")
    for label, key in (
        ("Estilo de aprendizaje", "learning_style"),
        ("Estilo de trabajo", "work_style"),
    ):
        value = data.get(key)
        if value:
            lines.append(f"{label}: {value}")

    if not lines:
        return NO_PROFILE_BLOCK, False
    return "\n".join(lines), True


def _build_constraints_block(user: User) -> str:
    """Constraints declarados en el User · siempre presente (con vacíos explícitos)."""
    budget_parts: List[str] = []
    if user.budget_band:
        budget_parts.append(f"banda {user.budget_band}")
    if user.budget_max_usd:
        budget_parts.append(f"tope {user.budget_max_usd} USD")
    budget = " · ".join(budget_parts) if budget_parts else "(sin información)"

    countries = list(user.preferred_countries or [])
    if not countries:
        # H-4 · Sprint 4 · la columna solo se llena en algunos guardados; lo que
        # dijo en el onboarding está siempre.
        countries = _etiquetas_onboarding(user, "countries")
    countries_txt = ", ".join(countries) if countries else "(sin información)"

    english = user.english_cefr_level or "(sin información)"

    return (
        f"Etapa: {_etapa(user)}\n"
        f"Presupuesto declarado: {budget}\n"
        f"Países preferidos: {countries_txt}\n"
        f"Nivel de inglés (CEFR): {english}"
    )


def _etiquetas_onboarding(user: User, hecho_id: str) -> List[str]:
    """Lo que respondió a un hecho del onboarding, en palabras (las del catálogo)."""
    from app.data.onboarding_hechos import HECHOS

    respuestas = user.onboarding_answers if isinstance(user.onboarding_answers, dict) else {}
    valor = respuestas.get(hecho_id)
    if not valor:
        return []
    opciones = next((dict(h.opciones) for h in HECHOS if h.id == hecho_id), {})
    valores = valor if isinstance(valor, list) else [valor]
    return [opciones.get(v, str(v)) for v in valores]


def _etapa(user: User) -> str:
    """H-4 · Sprint 4 · en qué grado o etapa va la persona.

    `format_onboarding_context` deja fuera el grado y la etapa porque en el
    journey viajan por el bloque demográfico, pero el chat no arma ese bloque:
    Hopper le preguntaba "¿en qué etapa estás?" a una estudiante que ya había
    dicho que va en 11°. Mismo cálculo de la ruta que usa toda la plataforma.
    """
    from app.services import permisos_service

    tramo = permisos_service.tramo_de(user)
    if tramo and tramo.startswith("grado_"):
        return f"colegio, {tramo.split('_')[1]}°"
    etiqueta = _etiquetas_onboarding(user, "life_stage")
    return etiqueta[0] if etiqueta else "(sin información)"


def _build_journey_block(db: DBSession, user: User) -> str:
    """R4 · estado del journey + onboarding, para que Hop se adapte a la sesión.

    La clienta: "como que no estuviera inteligente" — Hop ahora sabe en qué
    etapa va la persona y qué contó al registrarse, y puede referenciarlo.
    """
    parts: List[str] = []

    # Auditoría R5 · misma sesión canónica que el resto de endpoints: si un race
    # dejó duplicadas, el chat no debe leer OTRA sesión distinta a la que el
    # front está usando. La regla vive en un solo sitio desde 2026-09-18 — este
    # archivo la cumplía y el perfil consolidado no, que es como Hopper terminaba
    # hablando de un journey distinto del que alimentó su propio perfil.
    from app.services.sesion_canonica import sesion_canonica

    session = sesion_canonica(db, user.id)
    if session is not None:
        stage = getattr(session.current_stage, "value", session.current_stage)
        estado = "completado" if session.is_completed else f"en curso (etapa: {stage})"
        parts.append(f"Journey profesional: {estado}")
        answers = session.answers or {}
        resumen: List[str] = []
        for key, label in (
            ("lifeStage", "etapa de vida"),
            ("timeHorizon", "horizonte"),
            ("clarityLevel", "claridad"),
            ("weeklyActivities", "actividades preferidas"),
            ("dontWant", "quiere evitar"),
            ("declaredAspirations", "aspiraciones declaradas"),
        ):
            v = answers.get(key)
            if isinstance(v, list):
                v = ", ".join(str(x) for x in v)
            if v:
                resumen.append(f"{label}: {v}")
        interest = answers.get("interestType")
        if isinstance(interest, list) and interest:
            resumen.append(f"intereses: {', '.join(interest)}")
        if resumen:
            parts.append("Respuestas del journey: " + " · ".join(resumen))
    else:
        parts.append("Journey profesional: aún no lo ha empezado")

    onboarding_txt = format_onboarding_context(user.onboarding_answers)
    if onboarding_txt != "(sin datos del onboarding)":
        parts.append("Lo que contó al registrarse:\n" + onboarding_txt)

    return "\n".join(parts) if parts else "(sin información de la sesión)"


def _find_program(db: DBSession, oferta_id: str) -> Optional[Program]:
    """Busca por UUID primero; fallback por slug y por program_id."""
    try:
        as_uuid = uuid_mod.UUID(str(oferta_id))
    except (ValueError, AttributeError, TypeError):
        as_uuid = None

    if as_uuid is not None:
        program = db.query(Program).filter(Program.id == as_uuid).first()
        if program is not None:
            return program

    program = db.query(Program).filter(Program.slug == oferta_id).first()
    if program is not None:
        return program

    return db.query(Program).filter(Program.program_id == oferta_id).first()


def _build_oferta_block(db: DBSession, oferta_id: Optional[str]) -> Tuple[str, bool]:
    """Bloque slim de la oferta · (texto, oferta_context_used)."""
    if not oferta_id:
        return NO_OFERTA_BLOCK, False

    program = _find_program(db, oferta_id)
    if program is None:
        logger.info("hop_chat oferta_id not found", extra={"oferta_id": oferta_id})
        return NO_OFERTA_BLOCK, False

    place = program.country or ""
    if program.city:
        place = f"{program.city}, {place}" if place else program.city

    if program.duration_months:
        duration = f"{program.duration_months} meses"
    else:
        duration = A_CONFIRMAR

    if program.cost_total:
        cost = f"{program.cost_total} {program.currency or 'USD'}"
    else:
        cost = A_CONFIRMAR

    language = program.language_requirement or A_CONFIRMAR

    if program.scholarships_for_latam is True:
        beca = "sí"
    elif program.scholarships_for_latam is False:
        beca = "no"
    else:
        beca = "sin curar"

    lines = [
        f"Programa: {program.name}",
        f"Institución: {program.institution}",
        f"Ubicación: {place or A_CONFIRMAR}",
        f"Tipo: {program.type}",
        f"Duración: {duration}",
        f"Costo total: {cost}",
        f"Requisito de idioma: {language}",
        f"Beca para estudiantes LatAm: {beca}",
    ]
    highlights = program.highlights or []
    if highlights:
        lines.append(
            "Highlights: " + ", ".join(str(h) for h in highlights if h)
        )

    return "\n".join(lines), True


def _build_sesion_block(db: DBSession, user: User) -> str:
    """QA 2026-12-21 #26 · Hopper mandaba a "agendar con un asesor" en casi todas sus
    respuestas, y la sesión 1:1 es del plan VIP: a los demás los mandaba a una puerta
    cerrada. Ahora sabe si la tiene."""
    from app.services import permisos_service

    try:
        tiene = permisos_service.permisos(db, user).funciones["sesion_1a1"].permitido
    except Exception:  # noqa: BLE001 · sin el dato, lo prudente es no ofrecerla
        tiene = False
    if tiene:
        return "Su plan incluye una sesión 1:1 con un asesor: puedes proponerla cuando un humano ayude más que tú."
    return (
        "Su plan NO incluye sesión con un asesor: no le propongas agendar una. Si te falta un "
        "dato, dile qué puede revisar en la plataforma (Programas, sus tests, su perfil)."
    )


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------


def run_hop_chat(
    db: DBSession,
    user: User,
    message: str,
    history: List[HopChatTurn],
    oferta_id: Optional[str] = None,
) -> Tuple[Optional[str], bool, bool]:
    """Ejecuta un turno del chat de Hop.

    Returns:
        (reply, profile_used, oferta_context_used). ``reply`` es None cuando
        la IA no respondió (el router lo traduce a 503 con el detail del
        contrato).
    """
    profile_block, profile_used = _build_profile_block(db, user)
    constraints_block = _build_constraints_block(user)
    oferta_block, oferta_used = _build_oferta_block(db, oferta_id)
    journey_block = _build_journey_block(db, user)
    sesion_block = _build_sesion_block(db, user)

    template = load_prompt(PROMPT_NAME)
    system = (
        template.replace("{profile_block}", profile_block)
        .replace("{constraints_block}", constraints_block)
        .replace("{oferta_block}", oferta_block)
        .replace("{journey_block}", journey_block)
        .replace("{sesion_block}", sesion_block)
    )

    # Cap server-side ANTES de armar messages (últimos N turnos).
    trimmed = list(history or [])[-MAX_HISTORY_TURNS:]
    messages = [{"role": t.role, "content": t.content} for t in trimmed]
    messages.append({"role": "user", "content": message})

    reply, metadata = call_claude_chat(
        messages,
        system=system,
        session_id=str(user.id),
        feature="hop_chat",
    )

    # Tracking M-001 · best-effort (record_ai_usage nunca lanza). Se registra
    # también el intento fallido (tokens None) para que el panel vea errores.
    record_ai_usage(
        db,
        provider="anthropic",
        model=metadata.get("model") or settings.ai_model,
        feature="hop_chat",
        tokens_input=metadata.get("tokens_input"),
        tokens_output=metadata.get("tokens_output"),
        latency_ms=metadata.get("latency_ms"),
        user_id=user.id,
    )

    return reply, profile_used, oferta_used
