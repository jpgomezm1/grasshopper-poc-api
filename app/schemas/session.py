from pydantic import BaseModel
from typing import Optional, List, Dict, Any
from datetime import datetime
from uuid import UUID
from enum import Enum


class JourneyStage(str, Enum):
    """Journey stages."""
    LANDING = "LANDING"
    CONTEXT = "CONTEXT"
    INTERESTS = "INTERESTS"
    CONSTRAINTS = "CONSTRAINTS"
    SYNTHESIS = "SYNTHESIS"
    ROUTES = "ROUTES"
    DONE = "DONE"


class ViewType(str, Enum):
    """View types for journey steps."""
    WELCOME = "WELCOME"
    OPEN_TEXT = "OPEN_TEXT"
    SINGLE_CHOICE = "SINGLE_CHOICE"
    MULTI_CHOICE = "MULTI_CHOICE"
    REFLECTION = "REFLECTION"
    PARTIAL_SUMMARY = "PARTIAL_SUMMARY"
    ROUTES_PICKER = "ROUTES_PICKER"
    NEXT_STEP = "NEXT_STEP"
    # JR-2 · invitación a hacer un test a mitad del journey
    TEST_INVITATION = "TEST_INVITATION"


class JourneyAnswers(BaseModel):
    """User journey answers."""
    whyHere: Optional[str] = None
    lifeStage: Optional[str] = None
    timeHorizon: Optional[str] = None
    clarityLevel: Optional[str] = None
    interestType: Optional[List[str]] = None
    weeklyActivities: Optional[str] = None
    dontWant: Optional[str] = None
    declaredAspirations: Optional[str] = None  # B-017 · nueva pregunta del journey (2026-05-21)
    budgetBand: Optional[str] = None
    languageLevel: Optional[str] = None
    geoPreference: Optional[str] = None


class SessionCreate(BaseModel):
    """Schema for creating a new session."""
    pass  # No required fields for creation


class SessionEventCreate(BaseModel):
    """Schema for submitting a journey event."""
    event_type: str  # "answer", "navigation", "selection"
    step_id: str
    payload: Optional[Dict[str, Any]] = None


class ProgressInfo(BaseModel):
    """Progress information."""
    stage: str
    percentage: int


class ProfilePreview(BaseModel):
    """Profile preview for side panel.

    GH-LOCAL-QA-RONDA2 · B-022 · 2026-05-21 · el FE (JourneySidePanel.tsx:42-49)
    lista 6 "profile fields" en camelCase y calcula completion sobre los 6.
    Antes este schema solo emitía 3 en snake_case (life_stage / time_horizon /
    interests). El FE no podía mapearlos por la diferencia de case + faltaban
    3 fields (clarityLevel / languageLevel / budgetBand) → completion siempre
    0/6 aunque la sesión esté DONE.

    Decisión (c) híbrido: alineamos los 6 fields directamente en camelCase
    (matching JourneyAnswers del FE) + mantenemos motivations/constraints
    derivados para análisis.
    """

    lifeStage: Optional[str] = None
    timeHorizon: Optional[str] = None
    interestType: Optional[List[str]] = None
    clarityLevel: Optional[str] = None
    languageLevel: Optional[str] = None
    budgetBand: Optional[str] = None
    # Derived for downstream analysis (motivations/constraints chips).
    motivations: Optional[List[str]] = None
    constraints: Optional[List[str]] = None


class JournalPreviewEntry(BaseModel):
    """Journal entry preview for side panel."""
    id: str
    content: str
    type: str
    timestamp: datetime


class SidePanel(BaseModel):
    """Side panel data."""
    profile_preview: ProfilePreview
    journal_preview: List[JournalPreviewEntry]


class JourneyResponse(BaseModel):
    """Standard journey response contract."""
    session_id: UUID
    stage: JourneyStage
    step_id: str
    view_type: ViewType
    title: Optional[str] = None
    question: Optional[str] = None
    text: Optional[str] = None
    placeholder: Optional[str] = None
    options: Optional[List[str]] = None
    max_select: Optional[int] = None
    helper: Optional[str] = None
    progress: ProgressInfo
    side_panel: SidePanel
    actions: List[str]

    # ¿Este paso se puede contestar hablando, además de con los botones?
    #
    # La decide el backend (`journey_interprete.acepta_texto_libre`: flag +
    # lista de pasos) y el front sólo la lee. Este repo ya se quemó dos veces
    # con dos sitios decidiendo lo mismo y divergiendo (P0-8), así que el front
    # NO reimplementa la condición.
    #
    # Es aditivo y por defecto False: los seis servicios de aguas abajo leen
    # `sessions.answers`, no esta respuesta, y con el flag apagado el contrato
    # es idéntico al de siempre.
    acepta_texto_libre: bool = False
    # 2026-11-29 · abrir Mi proceso no genera IA. Si el paso necesita un texto de
    # Hopper (reflexión, síntesis, rutas) y no está guardado, `contenido_pendiente`
    # le dice al front que ofrezca "Preparar"; si lo guardado es de antes de un
    # cambio (un test nuevo), se sirve igual con `contenido_desactualizado`.
    contenido_pendiente: bool = False
    contenido_desactualizado: bool = False

    # AI-generated content for reflections
    reflection_content: Optional[str] = None
    synthesis_text: Optional[str] = None
    synthesis_chips: Optional[List[Dict[str, str]]] = None
    partial_summary_bullets: Optional[List[str]] = None
    partial_summary_motivation: Optional[str] = None
    suggested_routes: Optional[List[Dict[str, Any]]] = None


class JourneyInterpretacionCreate(BaseModel):
    """Lo que la persona contestó hablando, en el paso donde está."""

    step_id: str
    texto: str


class JourneyInterpretacionResponse(BaseModel):
    """La lectura de esa respuesta · **no se guardó nada todavía**.

    `opcion` es siempre una de las opciones del paso, o None (Hop repregunta).
    Si `necesita_confirmar`, la persona confirma con un clic antes de que se
    guarde. En los tres casos, guardar es el `answer` de siempre — el mismo
    evento que dispara el botón.
    """

    opcion: Optional[str] = None
    confianza: str
    respuesta_de_hop: str
    necesita_confirmar: bool = False


class SessionResponse(BaseModel):
    """Session state response."""
    id: UUID
    created_at: datetime
    updated_at: datetime
    current_step: str
    current_stage: str
    is_paused: bool
    is_completed: bool
    answers: JourneyAnswers
    completed_steps: List[str]
    selected_routes: List[str]

    class Config:
        from_attributes = True
