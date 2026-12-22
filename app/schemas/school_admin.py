"""Pydantic schemas for the extended school_admin panel · GH-SCHOOL-ADMIN.

Sprint school_admin · 2026-05-04. Covers 23 features grouped in 11 categories
(see docs/BITACORA_TESTING.md "## 4 · SCHOOL_ADMIN").

All shapes are scoped to the caller's school via JWT. No school_id ever
appears in path or body of mutating endpoints.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, EmailStr


# ============================================================================
# Cohorts (Categoría B · feature 4)
# ============================================================================


class CohortBase(BaseModel):
    key: str = Field(..., min_length=1, max_length=40)
    label: str = Field(..., min_length=1, max_length=120)
    grade: Optional[str] = Field(None, max_length=20)
    academic_year: Optional[int] = None
    color: Optional[str] = Field(None, max_length=20)


class CohortCreate(CohortBase):
    pass


class CohortUpdate(BaseModel):
    label: Optional[str] = Field(None, max_length=120)
    grade: Optional[str] = Field(None, max_length=20)
    academic_year: Optional[int] = None
    color: Optional[str] = Field(None, max_length=20)
    is_active: Optional[bool] = None


class CohortPersona(BaseModel):
    id: UUID
    name: Optional[str] = None


class CohortResponse(CohortBase):
    psychologists: List[CohortPersona] = Field(default_factory=list)
    # None = grupo sin estudiantes · no es lo mismo que 0 % de avance.
    avg_progress_pct: Optional[int] = None
    by_status: Dict[str, int] = Field(default_factory=dict)
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    school_id: UUID
    is_active: bool
    created_at: datetime
    archived_at: Optional[datetime] = None
    students_count: int = 0
    psychologists_count: int = 0


class CohortListResponse(BaseModel):
    items: List[CohortResponse]
    total: int


class CohortKpis(BaseModel):
    cohort_id: UUID
    cohort_label: str
    students_total: int
    completed_pct: float
    in_progress_pct: float
    inactive_pct: float
    decided_pct: float
    health_score: float
    avg_journey_days: Optional[float] = None


class CohortAssignmentRequest(BaseModel):
    student_user_ids: List[UUID]


class CohortPsyAssignmentRequest(BaseModel):
    psychologist_user_ids: List[UUID]


# ============================================================================
# Advanced student search + saved searches (Categoría C · feature 5)
# ============================================================================


class StudentAdvancedFilter(BaseModel):
    cohort_id: Optional[UUID] = None
    status: Optional[str] = None
    pct_min: Optional[float] = None
    pct_max: Optional[float] = None
    tests_min: Optional[int] = None
    tests_max: Optional[int] = None
    has_alert: Optional[bool] = None
    has_parents: Optional[bool] = None
    inactive_days: Optional[int] = None
    search: Optional[str] = None


class SavedSearchCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    filters: StudentAdvancedFilter


class SavedSearchResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    name: str
    filters: Dict[str, Any]
    created_at: datetime


# ============================================================================
# Bulk actions (Categoría C · feature 6)
# ============================================================================


class BulkInviteRow(BaseModel):
    email: EmailStr
    name: Optional[str] = None
    cohort_key: Optional[str] = None


class BulkInviteRequest(BaseModel):
    rows: List[BulkInviteRow] = Field(..., max_length=1000)
    expires_in_days: int = Field(14, ge=1, le=90)


class BulkInvitePreviewRow(BaseModel):
    """Igual que la fila real pero con el correo sin validar: la vista previa
    existe justo para decir cuáles están mal, no para rechazar el lote entero."""
    email: str = Field("", max_length=320)
    name: Optional[str] = None
    cohort_key: Optional[str] = None


class BulkInvitePreviewRequest(BaseModel):
    rows: List[BulkInvitePreviewRow] = Field(..., max_length=1000)


class BulkInviteResult(BaseModel):
    created: int
    skipped: int
    errors: List[Dict[str, str]]
    # Los correos salen en segundo plano. Sin proveedor no sale ninguno y la
    # pantalla tiene que decirlo: queda el enlace para copiar.
    email_available: bool = False
    emails_queued: int = 0


class BulkReassignCohortRequest(BaseModel):
    student_user_ids: List[UUID]
    target_cohort_id: UUID


class BulkInactivateRequest(BaseModel):
    student_user_ids: List[UUID]


# ============================================================================
# Admin notes (Categoría C · feature 7)
# ============================================================================


class AdminNoteCreate(BaseModel):
    content: str = Field(..., min_length=1, max_length=10000)


class AdminNoteUpdate(BaseModel):
    content: str = Field(..., min_length=1, max_length=10000)


class AdminNoteResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    student_user_id: UUID
    school_id: UUID
    author_user_id: Optional[UUID] = None
    author_name: Optional[str] = None
    content: str
    created_at: datetime
    updated_at: datetime


# ============================================================================
# Psychologist performance (Categoría D · feature 8)
# ============================================================================


class PsychologistPerformanceItem(BaseModel):
    psychologist_user_id: UUID
    name: Optional[str] = None
    email: Optional[str] = None
    sessions_count: int
    students_attended: int
    avg_response_hours: Optional[float] = None
    # No asistieron / (realizadas + no asistieron) · None si aún no hay ninguna.
    no_show_rate: Optional[float] = None
    workload_alert: bool = False
    completed_count: int = 0
    no_show_count: int = 0
    sessions_this_month: int = 0
    upcoming_sessions: int = 0
    students_in_cohorts: int = 0
    cohorts: List[Dict[str, Any]] = Field(default_factory=list)


class PsychologistPerformanceResponse(BaseModel):
    items: List[PsychologistPerformanceItem]
    school_avg_students: float
    cohorts_without_psychologist: List[Dict[str, Any]] = Field(default_factory=list)


# ============================================================================
# Parent role (Categoría E · feature 10)
# ============================================================================


class ParentInviteItem(BaseModel):
    email: EmailStr
    name: Optional[str] = None
    relationship: Literal["mother", "father", "guardian", "other"] = "guardian"


class ParentInviteRequest(BaseModel):
    emails: List[ParentInviteItem]


class ParentInviteResult(BaseModel):
    invited: int
    skipped: int
    errors: List[Dict[str, str]] = Field(default_factory=list)
    emails_sent: int = 0
    # Enlaces para copiar cuando el correo no salió · {email, accept_url, email_sent}.
    links: List[Dict[str, Any]] = Field(default_factory=list)
    # Correos que ya eran de un acudiente de este estudiante: no se hizo nada.
    already_linked: List[str] = Field(default_factory=list)


class ParentChildSummary(BaseModel):
    student_user_id: UUID
    student_name: Optional[str] = None
    onboarding_status: Optional[str] = None
    progress_pct: float = 0.0
    tests_completed: int = 0
    has_consolidated_profile: bool = False
    last_activity_at: Optional[datetime] = None


class ParentSchoolBranding(BaseModel):
    """Primary school exposed to the parent (logo + brand color).

    GH-PARENT-EXPERIENCE · 2026-05-05 · Bloque D.
    """
    id: UUID
    name: str
    logo_url: Optional[str] = None
    branding_primary_color: Optional[str] = None


class ParentMeResponse(BaseModel):
    parent_user_id: UUID
    parent_name: Optional[str] = None
    children: List[ParentChildSummary]
    # GH-PARENT-EXPERIENCE · 2026-05-05 · Bloque D
    primary_school: Optional[ParentSchoolBranding] = None
    schools: List[ParentSchoolBranding] = Field(default_factory=list)


# ============================================================================
# Parent inbox · mass messages read-only (Bloque B · 2026-05-05)
# ============================================================================


class ParentMessageItem(BaseModel):
    id: UUID
    school_id: UUID
    school_name: Optional[str] = None
    sender_name: Optional[str] = None
    subject: str
    body: str
    sent_at: datetime
    is_read: bool
    # Los hijos por los que le llegó · solo si iba a un grupo o a un grado.
    about: List[str] = Field(default_factory=list)


class ParentMessagesResponse(BaseModel):
    items: List[ParentMessageItem]
    unread: int


# ============================================================================
# Parent timeline of a child (Bloque C · 2026-05-05)
# ============================================================================


class ParentTimelineMilestone(BaseModel):
    """One milestone on the child timeline. PUBLIC INFO ONLY.

    Never carries clinical analysis · session notes · admin notes.
    """
    kind: Literal[
        "onboarding_completed",
        "test_completed",
        "english_completed",
        "route_active",
        "journey_completed",
    ]
    title: str
    detail: Optional[str] = None
    occurred_at: Optional[datetime] = None
    icon: Optional[str] = None


class ParentTimelineResponse(BaseModel):
    student_user_id: UUID
    student_name: Optional[str] = None
    onboarding_status: str
    onboarding_pct: float
    tests_completed: List[str]
    routes_active: int
    onboarding_completed_at: Optional[datetime] = None
    journey_completed_at: Optional[datetime] = None
    milestones: List[ParentTimelineMilestone]
    # QA #25 · los mismos pasos del avance que ven el colegio y el estudiante.
    avance_pasos: List[Dict[str, Any]] = Field(default_factory=list)


# ============================================================================
# Parent legal documents · history (Bloque J · 2026-05-05)
# ============================================================================


class ParentLegalDocItem(BaseModel):
    id: UUID
    school_id: UUID
    type: str
    version: str
    content: str
    effective_at: Optional[datetime] = None
    created_at: datetime
    is_signed: bool
    signed_at: Optional[datetime] = None
    signed_version: Optional[str] = None
    requires_resign: bool = False


class ParentLegalHistoryResponse(BaseModel):
    pending: List[ParentLegalDocItem]
    signed: List[ParentLegalDocItem]


# ============================================================================
# Mass messages (Categoría E · feature 11)
# ============================================================================


class MassMessageCreate(BaseModel):
    subject: str = Field(..., min_length=1, max_length=200)
    body: str = Field(..., min_length=1, max_length=20000)
    audience: Literal["students", "parents", "both"] = "both"
    cohort_id: Optional[UUID] = None
    grade: Optional[int] = Field(None, ge=1, le=12)


class MassMessageResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    subject: str
    body: str = ""
    audience: str
    cohort_id: Optional[UUID] = None
    cohort_label: Optional[str] = None
    grade: Optional[int] = None
    author_name: Optional[str] = None
    sent_at: datetime
    sent_count: int
    # Se conserva por los clientes viejos · vale lo mismo que `read_count`.
    opened_count: int
    read_count: int = 0
    # Solo cuando iba a las familias: los estudiantes lo reciben en su campana,
    # que no deja rastro de lectura por mensaje.
    read_pct: Optional[int] = None


# ============================================================================
# Events (Categoría E·12 + G·15)
# ============================================================================


class EventCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    description: Optional[str] = Field(None, max_length=20000)
    starts_at: datetime
    ends_at: Optional[datetime] = None
    location: Optional[str] = Field(None, max_length=200)
    audience: Literal["students", "parents", "both"] = "both"


class EventUpdate(BaseModel):
    title: Optional[str] = Field(None, max_length=200)
    description: Optional[str] = Field(None, max_length=20000)
    starts_at: Optional[datetime] = None
    ends_at: Optional[datetime] = None
    location: Optional[str] = Field(None, max_length=200)
    audience: Optional[Literal["students", "parents", "both"]] = None


class EventResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    school_id: UUID
    title: str
    description: Optional[str] = None
    starts_at: datetime
    ends_at: Optional[datetime] = None
    location: Optional[str] = None
    audience: str
    created_at: datetime
    archived_at: Optional[datetime] = None
    rsvp_count: int = 0


class EventRSVPRequest(BaseModel):
    status: Literal["going", "maybe", "declined"]


# ============================================================================
# Reports (Categoría F · 13/14)
# ============================================================================


class ExecutiveReportRequest(BaseModel):
    quarter: int = Field(..., ge=1, le=4)
    year: int = Field(..., ge=2024, le=2099)
    cohort_id: Optional[UUID] = None


class ROIReportRequest(BaseModel):
    period_start: datetime
    period_end: datetime


# ============================================================================
# School branding (Categoría H · 16)
# ============================================================================


class SchoolBrandingUpdate(BaseModel):
    secondary_color: Optional[str] = Field(None, max_length=20)
    locale: Optional[str] = Field(None, max_length=10)
    timezone: Optional[str] = Field(None, max_length=80)


# ============================================================================
# Custom fields (Categoría H · 17)
# ============================================================================


class CustomFieldCreate(BaseModel):
    key: str = Field(..., min_length=1, max_length=60, pattern=r"^[a-z0-9_]+$")
    label: str = Field(..., min_length=1, max_length=120)
    type: Literal["text", "number", "boolean", "enum"]
    options: Optional[List[str]] = None


class CustomFieldUpdate(BaseModel):
    label: Optional[str] = None
    options: Optional[List[str]] = None
    is_active: Optional[bool] = None


class CustomFieldResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    school_id: UUID
    key: str
    label: str
    type: str
    options: Optional[List[str]] = None
    is_active: bool
    created_at: datetime


class StudentCustomFieldValueUpdate(BaseModel):
    field_id: UUID
    value: Any


class StudentCustomFieldValueResponse(BaseModel):
    field_id: UUID
    field_key: str
    field_label: str
    field_type: str
    value: Any


# ============================================================================
# Legal documents (Categoría H · 18)
# ============================================================================


class LegalDocumentCreate(BaseModel):
    type: Literal["privacy", "terms", "parental_consent", "other"]
    version: str = Field(..., min_length=1, max_length=20)
    content: str = Field(..., min_length=1, max_length=200000)
    effective_at: Optional[datetime] = None


class LegalDocumentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    school_id: UUID
    type: str
    version: str
    content: str
    effective_at: Optional[datetime] = None
    created_at: datetime
    signatures_count: int = 0


class LegalSignatureRequest(BaseModel):
    document_id: UUID


class LegalSignatureResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    document_id: UUID
    signer_user_id: Optional[UUID] = None
    signer_name: Optional[str] = None
    signer_email: Optional[str] = None
    signed_at: datetime


# ============================================================================
# License upgrade request (Categoría I · 19)
# ============================================================================


class LicenseUpgradeRequest(BaseModel):
    target_tier: Optional[str] = None
    target_seats: Optional[int] = None
    notes: Optional[str] = Field(None, max_length=2000)


# ============================================================================
# GH coordination (Categoría J · 20/21)
# ============================================================================


class GHCoordinationStudent(BaseModel):
    student_user_id: UUID
    name: Optional[str] = None
    email: Optional[str] = None
    gh_contact_status: Optional[str] = None
    gh_contact_requested_at: Optional[datetime] = None
    lead_pipeline_status: Optional[str] = None
    assigned_to_name: Optional[str] = None
    # Quién confirmó el consentimiento y cuándo · None si el estudiante pidió
    # el contacto por su cuenta (no lo pasó el colegio).
    consent_confirmed_at: Optional[datetime] = None
    consent_confirmed_by_name: Optional[str] = None
    consent_from: Optional[str] = None


class HandoffRequest(BaseModel):
    notes: Optional[str] = Field(None, max_length=4000)
    # Sin valor por defecto a propósito: antes venía en True y el paso a
    # Mentoring registraba un consentimiento que nadie había dado.
    consent_given: bool
    consent_from: Optional[Literal["familia", "estudiante"]] = None


# ============================================================================
# Cases followup + clinical alerts (Categoría K · 22/23)
# ============================================================================


class ClinicalAlertResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    student_user_id: UUID
    student_name: Optional[str] = None
    severity: str
    pattern_type: str
    summary: Optional[str] = None
    source: str
    acknowledged_at: Optional[datetime] = None
    acknowledged_by_name: Optional[str] = None
    ack_reason: Optional[str] = None
    case_id: Optional[UUID] = None
    created_at: datetime


class ClinicalAlertAck(BaseModel):
    create_case: bool = False
    case_title: Optional[str] = None
    case_type: Optional[str] = None
    # Por qué se archiva sin abrir un caso.
    reason: Optional[str] = Field(None, max_length=1000)


class CaseCreate(BaseModel):
    student_user_id: UUID
    case_type: Literal["academic", "emocional", "familiar", "otro"]
    title: str = Field(..., min_length=1, max_length=200)
    description: Optional[str] = Field(None, max_length=10000)


class CaseUpdate(BaseModel):
    status: Optional[Literal["open", "in_progress", "resolved", "escalated"]] = None
    title: Optional[str] = None
    description: Optional[str] = None
    resolution_notes: Optional[str] = None


class CaseResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    student_user_id: UUID
    student_name: Optional[str] = None
    school_id: UUID
    opened_by_user_id: Optional[UUID] = None
    opened_by_name: Optional[str] = None
    case_type: str
    status: str
    title: str
    description: Optional[str] = None
    resolution_notes: Optional[str] = None
    created_at: datetime
    updated_at: datetime
    resolved_at: Optional[datetime] = None
    interventions_count: int = 0
    # QA #2 · True para la administración en los casos que abrió psicología: no ve sus notas.
    notas_reservadas: bool = False


class InterventionCreate(BaseModel):
    action: Literal["note", "meeting", "referral", "parent_contact", "closure"]
    content: str = Field(..., min_length=1, max_length=10000)


class InterventionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    case_id: UUID
    author_user_id: Optional[UUID] = None
    author_name: Optional[str] = None
    action: str
    content: str
    created_at: datetime


# ============================================================================
# Dashboard rico (Categoría A · 1/2/3)
# ============================================================================


class HealthScoreBreakdown(BaseModel):
    activity: float
    completeness: float
    satisfaction: float
    timeliness: float
    overall: float


class TimelinePoint(BaseModel):
    period_label: str  # e.g. "2026-W18" or "2026-04"
    period_start: datetime
    students_active: int
    tests_completed: int
    profiles_consolidated: int
    decisions_taken: int


class FunnelStage(BaseModel):
    stage_key: str
    stage_label: str
    count: int
    drop_off_pct: float


class RiskAlert(BaseModel):
    student_user_id: UUID
    student_name: Optional[str] = None
    reason: Literal[
        "inactive_30d",
        "stuck_14d",
        "tests_abandoned",
        "sla_breach",
    ]
    detail: Optional[str] = None
    triggered_at: datetime


class DashboardRichResponse(BaseModel):
    health_score: HealthScoreBreakdown
    timeline_weekly: List[TimelinePoint]
    timeline_monthly: List[TimelinePoint]
    funnel: List[FunnelStage]
    activity_heatmap: List[List[int]]  # 7 rows x 24 cols
    risk_alerts: List[RiskAlert]
    cohorts_kpis: List[CohortKpis]
    cohorts_compare: List[CohortKpis]
