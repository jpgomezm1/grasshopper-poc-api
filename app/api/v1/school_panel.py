"""School panel router · GH-S9-BE-01..07.

All endpoints are scoped to `current_user.school_id`. The school is implicit
from the JWT · we never accept a school_id in the path or body. The single
`/school/me/*` namespace prevents path-based IDOR by construction.

Permission matrix:

    school_admin    · ALL endpoints + invite students+psychologists
    psychologist    · ALL read endpoints + invite students only
    super_admin     · acts on its bound school_id (test path), or 403 if none
    student         · 403

Endpoints:

    GET  /school/me                      · school summary + license usage
    GET  /school/me/dashboard            · KPIs (cached 5 min)
    GET  /school/me/reports              · cohort reports (cached 5 min)
    GET  /school/me/students             · paginated cohort with filters
    GET  /school/me/students/export.csv  · CSV download (same filters)
    GET  /school/me/students/{user_id}   · 360 view of one student
    POST /school/me/logo                 · upload school logo
    GET  /school/me/invitations          · paginated invitations
    POST /school/me/invitations          · create invitation
    DELETE /school/me/invitations/{id}   · revoke pending invitation
    POST /invitations/{token}/accept     · public · creates user

Audit logging:
    Every mutation (invite create/revoke, logo upload, accept) calls
    audit_service.log_action with `school_admin` or `psychologist` actor.
"""
from __future__ import annotations

import csv
import io
import logging
import math
import re
from datetime import datetime
from typing import Optional, List
from uuid import UUID

from fastapi import (
    APIRouter,
    Depends,
    File,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
    status,
)
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy import func, or_, asc, desc
from sqlalchemy.orm import Session as DBSession

from app.api.v1.auth import (
    create_access_token,
    get_current_user,
    get_optional_current_user,
    get_password_hash,
    motivo_de_bloqueo,
)
from app.config import get_settings
from app.core.hora_colombia import en_colombia
from app.core.rate_limiter import limiter
from app.db.database import get_db


def _rate_limit_invitation_accept(request: Request) -> None:
    """GH-S11-INFRA-04 · per-IP rate limit for the public invitation accept."""
    from app.core.rate_limiter import rate_limit
    s = get_settings()
    return rate_limit(s.rate_limit_invitations_accept)(request)
from app.db.models import (
    Cohort,
    Invitation,
    InvitationStatus,
    OnboardingStatus,
    School,
    StudentCohortAssignment,
    User,
    UserRole,
)
from app.schemas.invitation import (
    InvitationAccept,
    InvitationAcceptResponse,
    InvitationCreate,
    InvitationListResponse,
    InvitationLookupResponse,
    InvitationResend,
    InvitationResponse,
)
from app.schemas.school import SchoolWithStats, SchoolResponse
from app.schemas.school_panel import (
    CohortReportsResponse,
    SchoolDashboardKpis,
    StudentDetailResponse,
    StudentListResponse,
    StudentRow,
)
from app.services import correos_equipo, reportes_colegio, riesgo_guardado, school_panel_service
from app.services.audit_service import log_action
from app.core.url_safety import build_safe_url
from app.services.invitation_service import (
    aplicar_al_aceptar,
    avisar_en_la_app,
    cerrar_avisos,
    create_invitation,
    is_established_account,
    lookup_token,
    mark_accepted,
    renovar,
    revoke_invitation,
    role_can_invite,
    vencer_pendientes,
)
from app.services.license_service import _current_active_license
from app.services.storage_service import (
    StorageError,
    build_school_path,
    get_signed_url,
    upload_file,
)


logger = logging.getLogger(__name__)
from dataclasses import asdict

from app.services import year_memory_service

# F-2 / F-4 · Sprint 4 · en un programa o una empresa, su personal solo ve
# datos agregados (lista blanca en `org_privacidad`).
from app.api.v1.org_privacidad import solo_agregado, tipo_de  # noqa: E402

router = APIRouter(prefix="/school/me", tags=["School Panel"], dependencies=[Depends(solo_agregado)])
public_router = APIRouter(prefix="/invitations", tags=["School Panel · public accept"])


# ============================================================================
# Authorization helpers · the entire router is gated by these
# ============================================================================


def _get_school_for_caller(
    db: DBSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> tuple[School, User]:
    """Dependency: returns (school, user) ensuring isolation."""
    if current_user.role not in (
        UserRole.SCHOOL_ADMIN,
        UserRole.PSYCHOLOGIST,
        UserRole.SUPER_ADMIN,
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden · only school staff can access the panel.",
        )
    if not current_user.school_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Tu cuenta no está asociada a un colegio. Escríbele al equipo de Mentoring.",
        )
    school = db.query(School).filter(School.id == current_user.school_id).first()
    if not school:
        raise HTTPException(status_code=404, detail="Colegio no encontrado.")
    if school.archived_at is not None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="El colegio está archivado.",
        )
    return school, current_user


def _exigir_grupo(db: DBSession, school: School, cohort_id: Optional[UUID]) -> None:
    if cohort_id and not (
        db.query(Cohort.id).filter(Cohort.id == cohort_id, Cohort.school_id == school.id).first()
    ):
        raise HTTPException(status_code=404, detail="Grupo no encontrado.")


def _is_school_admin(user: User) -> bool:
    return user.role in (UserRole.SCHOOL_ADMIN, UserRole.SUPER_ADMIN)


def _is_psychologist(user: User) -> bool:
    return user.role == UserRole.PSYCHOLOGIST


# ============================================================================
# School summary
# ============================================================================


@router.get(
    "",
    response_model=SchoolWithStats,
    summary="GH-S9-BE-01 · school summary + counts (caller's school).",
)
def get_my_school(
    bundle: tuple = Depends(_get_school_for_caller),
    db: DBSession = Depends(get_db),
):
    school, _user = bundle
    students = (
        db.query(func.count(User.id))
        .filter(User.school_id == school.id, User.role == UserRole.STUDENT)
        .scalar()
        or 0
    )
    psychs = (
        db.query(func.count(User.id))
        .filter(User.school_id == school.id, User.role == UserRole.PSYCHOLOGIST)
        .scalar()
        or 0
    )
    lic = _current_active_license(db, school.id)
    payload = SchoolResponse.model_validate(school).model_dump()
    payload.update(
        students_count=int(students),
        psychologists_count=int(psychs),
        license_tier=lic.tier if lic else None,
        license_seats=lic.seats if lic else None,
        license_expires_at=lic.expires_at if lic else school.license_expires_at,
    )
    return SchoolWithStats(**payload)


# ============================================================================
# Dashboard · GH-S9-BE-01
# ============================================================================


@router.get(
    "/dashboard",
    response_model=SchoolDashboardKpis,
    summary="GH-S9-BE-01 · KPIs of the school cohort (cached 5 min)",
)
def get_dashboard(
    bundle: tuple = Depends(_get_school_for_caller),
    db: DBSession = Depends(get_db),
    refresh: bool = Query(False, description="Bypass 5-min cache."),
    cohort_id: Optional[UUID] = Query(None, description="solo los estudiantes de este grupo"),
):
    school, _user = bundle
    _exigir_grupo(db, school, cohort_id)
    return school_panel_service.build_dashboard_kpis(db, school, refresh=refresh, cohort_id=cohort_id)


# ============================================================================
# Cohort reports · GH-S9-BE-05
# ============================================================================


@router.get(
    "/reports",
    response_model=CohortReportsResponse,
    summary="GH-S9-BE-05 · cohort reports (distribution + at-risk students)",
)
def get_reports(
    bundle: tuple = Depends(_get_school_for_caller),
    db: DBSession = Depends(get_db),
    refresh: bool = Query(False),
    cohort_id: Optional[UUID] = Query(None, description="solo los estudiantes de este grupo"),
):
    school, _user = bundle
    _exigir_grupo(db, school, cohort_id)
    return school_panel_service.build_cohort_reports(db, school, refresh=refresh, cohort_id=cohort_id)


# ============================================================================
# Students list + filters · GH-S9-BE-02
# ============================================================================


def _apply_filters(
    q,
    *,
    search: Optional[str],
    invited_since: Optional[datetime],
    invited_until: Optional[datetime],
):
    if search:
        like = f"%{search.strip().lower()}%"
        q = q.filter(or_(func.lower(User.email).like(like), func.lower(func.coalesce(User.name, '')).like(like)))
    if invited_since:
        q = q.filter(User.created_at >= invited_since)
    if invited_until:
        q = q.filter(User.created_at <= invited_until)
    return q


def _students_filter_pipeline(
    db: DBSession,
    school_id: UUID,
    *,
    search: Optional[str],
    invited_since: Optional[datetime],
    invited_until: Optional[datetime],
    journey_status: Optional[str],
    min_tests: Optional[int],
    page: int,
    page_size: int,
    grade: Optional[int] = None,
    cohort_id: Optional[UUID] = None,
    sort: str = "recent",
    has_profile: Optional[bool] = None,
    riesgo_primero: bool = False,
) -> tuple[List[User], dict, int]:
    """Returns (page_users, signals_map, total)."""
    # We can't filter by journey_status / min_tests at SQL level cleanly because
    # both are derived. So we fetch ALL students of the school (cap at 5000),
    # compute signals, filter in Python, and paginate.
    base = (
        db.query(User)
        .filter(User.school_id == school_id, User.role == UserRole.STUDENT)
    )
    base = _apply_filters(
        base, search=search, invited_since=invited_since, invited_until=invited_until
    )
    if grade is not None:
        base = base.filter(User.grade == grade)
    if cohort_id is not None:
        # Con el colegio en el propio filtro de arriba: un grupo ajeno no trae a nadie.
        base = base.filter(
            User.id.in_(
                db.query(StudentCohortAssignment.student_user_id).filter(
                    StudentCohortAssignment.cohort_id == cohort_id
                )
            )
        )
    students = base.order_by(User.created_at.desc()).limit(5000).all()

    user_ids = [u.id for u in students]
    signals = school_panel_service._batch_student_signals(
        db, school_id, user_ids, students
    )

    # apply derived filters
    rows: List[StudentRow] = []
    user_map = {u.id: u for u in students}
    now = datetime.utcnow()
    for u in students:
        sig = signals.get(u.id, {})
        if min_tests is not None and sig.get("tests_completed_count", 0) < min_tests:
            continue
        if has_profile is not None and sig.get("has_consolidated_profile", False) != has_profile:
            continue
        row = school_panel_service.build_student_row(u, sig, now=now)
        if journey_status and row.journey_status != journey_status:
            continue
        rows.append(row)

    if sort == "stalled_first":
        # Primero los detenidos y, entre ellos, los que llevan más tiempo quietos.
        # Para psicología, antes que nadie, los de riesgo crítico. Solo para ella:
        # a la administración el orden le contaría quién está marcado.
        marcados = riesgo_guardado.ids_criticos(students) if riesgo_primero else set()
        rows.sort(
            key=lambda r: (
                r.id not in marcados,
                r.journey_status != "perdido",
                r.last_active_at or datetime.min,
            )
        )

    total = len(rows)
    start = (page - 1) * page_size
    end = start + page_size
    page_rows = rows[start:end]
    page_users = [user_map[r.id] for r in page_rows]
    return page_users, {u.id: signals.get(u.id, {}) for u in page_users}, total


@router.get(
    "/students",
    response_model=StudentListResponse,
    summary="GH-S9-BE-02 · paginated cohort with filters",
)
def list_students(
    bundle: tuple = Depends(_get_school_for_caller),
    db: DBSession = Depends(get_db),
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=200),
    search: Optional[str] = Query(None, max_length=200),
    journey_status: Optional[str] = Query(
        None, description="no_iniciado | en_progreso | completado | perdido"
    ),
    min_tests: Optional[int] = Query(None, ge=0, le=10),
    invited_since: Optional[datetime] = Query(None),
    invited_until: Optional[datetime] = Query(None),
    grade: Optional[int] = Query(None, ge=1, le=12),
    cohort_id: Optional[UUID] = Query(None),
    sort: str = Query("recent", regex="^(recent|stalled_first)$"),
    has_profile: Optional[bool] = Query(None, description="si ya armó su perfil"),
):
    school, caller = bundle
    page_users, signals, total = _students_filter_pipeline(
        db,
        school.id,
        search=search,
        invited_since=invited_since,
        invited_until=invited_until,
        journey_status=journey_status,
        min_tests=min_tests,
        page=page,
        page_size=page_size,
        grade=grade,
        cohort_id=cohort_id,
        sort=sort,
        has_profile=has_profile,
        riesgo_primero=_is_psychologist(caller),
    )
    items = [
        school_panel_service.build_student_row(u, signals.get(u.id, {}))
        for u in page_users
    ]
    grupos = school_panel_service.grupo_de(db, school.id, [u.id for u in page_users])
    # La marca de riesgo crítico es clínica: solo la ve la psicóloga. Para el
    # administrador del colegio va vacía, no en falso.
    marcados = riesgo_guardado.ids_criticos(page_users) if _is_psychologist(caller) else None
    for fila, u in zip(items, page_users):
        fila.grade = u.grade
        fila.cohort_id, fila.cohort_label = grupos.get(u.id, (None, None))
        fila.critical_risk = (u.id in marcados) if marcados is not None else None
    total_pages = max(1, math.ceil(total / page_size)) if total else 0
    return StudentListResponse(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        total_pages=total_pages,
    )


# ============================================================================
# Students CSV export · GH-S9-BE-06
# ============================================================================


@router.get(
    "/students/export.csv",
    summary="GH-S9-BE-06 · CSV export of the cohort (filters honored)",
)
def export_students_csv(
    bundle: tuple = Depends(_get_school_for_caller),
    db: DBSession = Depends(get_db),
    request: Request = None,
    search: Optional[str] = Query(None, max_length=200),
    journey_status: Optional[str] = Query(None),
    min_tests: Optional[int] = Query(None, ge=0, le=10),
    invited_since: Optional[datetime] = Query(None),
    invited_until: Optional[datetime] = Query(None),
    grade: Optional[int] = Query(None, ge=1, le=12),
    cohort_id: Optional[UUID] = Query(None),
    has_profile: Optional[bool] = Query(None),
):
    school, user = bundle

    # large export · single page of 5000 max
    page_users, signals, _total = _students_filter_pipeline(
        db,
        school.id,
        search=search,
        invited_since=invited_since,
        invited_until=invited_until,
        journey_status=journey_status,
        min_tests=min_tests,
        page=1,
        page_size=5000,
        grade=grade,
        cohort_id=cohort_id,
        has_profile=has_profile,
    )
    grupos = school_panel_service.grupo_de(db, school.id, [u.id for u in page_users])
    celda = reportes_colegio.celda

    def fecha(cuando: Optional[datetime]) -> str:
        return en_colombia(cuando).strftime("%d/%m/%Y") if cuando else ""

    buf = io.StringIO()
    buf.write("\ufeff")  # sin esta marca, Excel daña las tildes
    w = csv.writer(buf)
    w.writerow(
        [
            "Estudiante",
            "Correo",
            "Grado",
            "Grupo",
            "Estado",
            "Avance (%)",
            "Tests hechos",
            "Armó su perfil",
            "Última actividad",
            "Creó su cuenta",
        ]
    )
    for u in page_users:
        sig = signals.get(u.id, {})
        row = school_panel_service.build_student_row(u, sig)
        w.writerow(
            [
                celda(row.name or ""),
                celda(row.email),
                u.grade if u.grade is not None else "",
                celda(grupos.get(u.id, (None, ""))[1]),
                reportes_colegio.ESTADOS.get(row.journey_status, row.journey_status),
                row.completion_pct,
                row.tests_completed_count,
                "Sí" if row.has_consolidated_profile else "No",
                fecha(row.last_active_at),
                fecha(row.invited_at),
            ]
        )

    buf.seek(0)
    fname = f"mentoring-{school.slug}-estudiantes-{datetime.utcnow().strftime('%Y%m%d')}.csv"
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


# ============================================================================
# Student detail · GH-S9-BE-03
# ============================================================================


@router.get(
    "/students/{user_id}/memoria-de-anos",
    summary="P1 · qué dijo el año pasado vs qué dice hoy",
)
def get_memoria_de_anos(
    user_id: UUID,
    bundle: tuple = Depends(_get_school_for_caller),
    db: DBSession = Depends(get_db),
):
    """La comparación entre años de UN estudiante del colegio.

    Verónica (Grado 10, Paso 1) pidió el "Check-in de Evolución" para el
    estudiante. Esto es su otra mitad: que **la consejera también lo vea**, que
    es lo que convierte "el sistema recuerda" en "la persona que te acompaña
    recuerda".

    ## Por qué un endpoint aparte y no `/year-checkin`

    Aquel opera SIEMPRE sobre `current_user` — su propio docstring lo dice: *"es
    información propia, no de un tercero, así que no hay superficie IDOR que
    verificar"*. Añadirle un `user_id` le abriría justo esa superficie a un
    endpoint que se escribió sin ella.

    Aquí la guarda es la MISMA que ya protege el detalle 360 del estudiante:
    mismo colegio, y 404 —no 403— si es de otro, para no confirmar que existe.

    ## Lo que NO trae

    El `checkin_message` redactado con IA. Ese texto está escrito para hablarle
    al estudiante en segunda persona ("el año pasado me dijiste…"); mostrárselo
    a la consejera sería ponerle en la boca una conversación que no tuvo.
    Ella recibe los hechos: qué grado traía, qué decía, y qué cambió.
    """
    school, _caller = bundle

    student = (
        db.query(User)
        .filter(User.id == user_id, User.role == UserRole.STUDENT)
        .first()
    )
    if not student or str(student.school_id) != str(school.id):
        # Misma respuesta en los dos casos · no se filtra la existencia.
        raise HTTPException(status_code=404, detail="Estudiante no encontrado.")

    comparacion = year_memory_service.get_year_comparison(db, student)
    return {
        "has_memory": comparacion.has_memory,
        "is_new_grade": comparacion.is_new_grade,
        "previous": (
            {
                "school_year": comparacion.previous.school_year,
                "grade": comparacion.previous.grade,
                "perfil": asdict(comparacion.previous.perfil),
            }
            if comparacion.previous
            else None
        ),
        "today": {
            "grade": comparacion.today.grade,
            "perfil": asdict(comparacion.today.perfil),
        },
        "changed_fields": comparacion.changed_fields,
    }


@router.get(
    "/students/{user_id}",
    response_model=StudentDetailResponse,
    summary="GH-S9-BE-03 · 360 view (psychologist read-only)",
)
def get_student_detail(
    user_id: UUID,
    bundle: tuple = Depends(_get_school_for_caller),
    db: DBSession = Depends(get_db),
):
    school, caller = bundle

    student = (
        db.query(User)
        .filter(User.id == user_id, User.role == UserRole.STUDENT)
        .first()
    )
    if not student:
        raise HTTPException(status_code=404, detail="Estudiante no encontrado.")
    # IDOR guard · belong to the same school
    if str(student.school_id) != str(school.id):
        # do not leak existence of cross-school student
        raise HTTPException(status_code=404, detail="Estudiante no encontrado.")

    ficha = school_panel_service.build_student_detail(
        db,
        student,
        read_only_for_caller=_is_psychologist(caller),
    )
    if caller.role == UserRole.SCHOOL_ADMIN:
        ficha = _ficha_para_la_coordinacion(ficha)
    return ficha


# QA 2026-12-21 #7 · La coordinación del colegio veía los puntajes de personalidad
# ("Sensibilidad emocional 60") y el diario del estudiante. Son datos sensibles que no
# necesita para acompañar el proceso: ve que hizo esos tests, sin sus puntajes, y el
# diario no. Psicología lo sigue viendo todo.
_TESTS_DE_PERSONALIDAD = {"bigfive", "big5", "mbti"}


def _ficha_para_la_coordinacion(ficha):
    tests = [
        t.model_copy(update={"scores": {}}) if t.test_id.lower() in _TESTS_DE_PERSONALIDAD else t
        for t in ficha.tests
    ]
    return ficha.model_copy(update={"tests": tests, "journal_entries": []})


# ============================================================================
# Logo upload · GH-S9-BE-07
# ============================================================================


_ALLOWED_LOGO_MIME = {"image/png", "image/jpeg", "image/webp", "image/svg+xml"}
_LOGO_MAX_MB = 2


@router.post(
    "/logo",
    response_model=SchoolResponse,
    summary="GH-S9-BE-07 · upload school logo (school_admin only)",
)
async def upload_logo(
    request: Request,
    file: UploadFile = File(...),
    bundle: tuple = Depends(_get_school_for_caller),
    db: DBSession = Depends(get_db),
):
    school, caller = bundle
    if not _is_school_admin(caller):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden · only school_admin can upload the school logo.",
        )

    if file.content_type not in _ALLOWED_LOGO_MIME:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="Formato no soportado. Usa PNG, JPG, WebP o SVG.",
        )

    data = await file.read()
    if len(data) > _LOGO_MAX_MB * 1024 * 1024:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"El logo pesa más de {_LOGO_MAX_MB} MB.",
        )

    # GH-S11 hardening · magic-byte verification + SVG sanitization (S9 gap)
    from app.core.file_validation import validate_image_bytes

    fv = validate_image_bytes(
        data,
        allow_svg=True,
        max_bytes=_LOGO_MAX_MB * 1024 * 1024,
    )
    if not fv.ok:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail=f"File signature invalid · {fv.reason}",
        )

    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "-", file.filename or "logo")
    path = build_school_path(school.id, "logos", f"{datetime.utcnow().strftime('%Y%m%dT%H%M%S')}-{safe_name}")
    try:
        obj = upload_file(path, data, content_type=file.content_type, max_size_mb=_LOGO_MAX_MB)
    except StorageError as e:
        raise HTTPException(status_code=500, detail="No pudimos guardar el logo. Intenta de nuevo.")

    school.logo_url = obj.path  # store the relative path; signed URLs minted on read
    school.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(school)

    log_action(
        db,
        user=caller,
        action="school.upload_logo",
        resource_type="school",
        resource_id=str(school.id),
        payload={"path": obj.path, "content_type": file.content_type, "size_bytes": len(data)},
        request=request,
    )
    school_panel_service.invalidate_cache(school.id)

    return SchoolResponse.model_validate(school)


# ============================================================================
# Invitations · CRUD + accept (public)
# ============================================================================


def _build_accept_url(token: str, request: Optional[Request]) -> str:
    """Compose the accept URL using a validated request Origin.

    GH-F1-SECURITY · Tarea 3 · delega en app.core.url_safety.build_safe_url
    para la validación contra la whitelist (lógica centralizada; evita
    duplicación con el helper de /forgot-password).

    Fallback order (gestionado en build_safe_url):
      1. request.headers["origin"] si está en settings.allowed_origins_set
      2. settings.frontend_base_url  (URL canónica prod · siempre segura)
      3. "http://localhost:5173"      (dev fallback cuando no hay request)
    """
    origin_header = request.headers.get("origin") if request else None
    return build_safe_url(origin_header=origin_header, path=f"/invite/{token}")


def _puede_gestionar(caller: User, inv: Invitation) -> bool:
    """Reenviar, anular o copiar el enlace de esta invitación.

    La psicóloga, solo las de estudiantes que envió ella. El enlace ES la
    credencial: con el de una familia se abría una cuenta que ve a ese menor.
    """
    if caller.role != UserRole.PSYCHOLOGIST:
        return True
    return inv.role == "student" and str(inv.invited_by_user_id) == str(caller.id)


def _to_invitation_response(
    inv: Invitation,
    *,
    inviter_email: Optional[str] = None,
    request: Optional[Request] = None,
    include_accept_url: bool = False,
    student_name: Optional[str] = None,
    email_sent: Optional[bool] = None,
    can_manage: bool = True,
) -> InvitationResponse:
    return InvitationResponse(
        id=inv.id,
        school_id=inv.school_id,
        email=inv.email,
        role=inv.role,  # type: ignore[arg-type]
        status=inv.status,  # type: ignore[arg-type]
        expires_at=inv.expires_at,
        accepted_at=inv.accepted_at,
        invited_by_user_id=inv.invited_by_user_id,
        invited_by_email=inviter_email,
        accept_url=_build_accept_url(inv.token, request) if include_accept_url else None,
        created_at=inv.created_at,
        student_name=student_name,
        relationship=inv.relationship,
        email_sent=email_sent,
        can_manage=can_manage,
    )


def _enviar_invitacion(db: DBSession, inv: Invitation, school: School, request: Request) -> bool:
    """Manda el correo y dice si salió. Nunca tumba la invitación: queda el enlace."""
    estudiante = None
    if inv.student_user_id:
        estudiante = db.query(User.name).filter(User.id == inv.student_user_id).scalar()
    avisar_en_la_app(db, inv, school)
    r = correos_equipo.enviar(
        correos_equipo.invitacion(
            inv, school, _build_accept_url(inv.token, request), estudiante=estudiante
        )
    )
    if not r.delivered:
        logger.info(
            "invitation.email_not_delivered inv_id=%s school_id=%s provider=%s reason=%s",
            inv.id,
            inv.school_id,
            r.provider,
            r.reason,
        )
    return r.delivered


@router.get(
    "/invitations",
    response_model=InvitationListResponse,
    summary="GH-S9 · list invitations (own school)",
)
def list_invitations(
    request: Request,
    bundle: tuple = Depends(_get_school_for_caller),
    db: DBSession = Depends(get_db),
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
    status_filter: Optional[str] = Query(None, alias="status"),
    role_filter: Optional[str] = Query(None, alias="role"),
    search: Optional[str] = Query(None, max_length=200),
):
    school, caller = bundle
    vencer_pendientes(db, school.id)
    q = db.query(Invitation).filter(Invitation.school_id == school.id)
    if caller.role == UserRole.PSYCHOLOGIST:
        # Las de familia y de equipo las maneja la administración.
        q = q.filter(Invitation.role == "student")
    if search and search.strip():
        q = q.filter(Invitation.email.ilike(f"%{search.strip()}%"))
    if status_filter:
        q = q.filter(Invitation.status == status_filter)
    if role_filter:
        q = q.filter(Invitation.role == role_filter)
    total = q.count()
    rows = (
        q.order_by(Invitation.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )

    inviter_ids = {r.invited_by_user_id for r in rows if r.invited_by_user_id}
    email_map: dict = {}
    if inviter_ids:
        for u in db.query(User.id, User.email).filter(User.id.in_(inviter_ids)).all():
            email_map[u.id] = u.email
    nombres = {
        uid: nombre
        for uid, nombre in db.query(User.id, User.name)
        .filter(User.id.in_({r.student_user_id for r in rows if r.student_user_id}))
        .all()
    }

    # P0-16 · Devolver el enlace de aceptación de las invitaciones PENDIENTES.
    # Antes siempre venía en null, así que si el envío por correo fallaba (p. ej.
    # RESEND_API_KEY sin configurar) una invitación masiva de 50 estudiantes dejaba
    # cero acciones posibles: el colegio no tenía forma de hacerle llegar el enlace
    # a nadie. Es la queja A7 de la clienta ("no sé cómo crear usuarios nuevos").
    # Solo para pendientes: el token de una invitación aceptada o expirada ya no
    # sirve y no hay razón para seguir exponiéndolo.
    items = [
        _to_invitation_response(
            r,
            inviter_email=email_map.get(r.invited_by_user_id),
            request=request,
            include_accept_url=(r.status == "pending" and _puede_gestionar(caller, r)),
            student_name=nombres.get(r.student_user_id),
            can_manage=_puede_gestionar(caller, r),
        )
        for r in rows
    ]
    total_pages = max(1, math.ceil(total / page_size)) if total else 0
    return InvitationListResponse(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        total_pages=total_pages,
    )


@router.post(
    "/invitations",
    response_model=InvitationResponse,
    status_code=status.HTTP_201_CREATED,
    summary="GH-S9 · create invitation (school_admin or psychologist)",
)
def post_invitation(
    payload: InvitationCreate,
    request: Request,
    bundle: tuple = Depends(_get_school_for_caller),
    db: DBSession = Depends(get_db),
):
    school, caller = bundle

    if not role_can_invite(caller.role, payload.role):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Tu rol no permite invitar a este tipo de usuario.",
        )

    # F-2 / F-4 · Sprint 4 · un programa o una empresa no tienen psicólogas: su
    # equipo solo ve datos agregados (`org_privacidad`), y una psicóloga
    # acompaña a cada persona, con su detalle. Si un cliente concreto lo
    # necesita, se define con él.
    from app.api.v1.org_privacidad import TIPOS_SOLO_AGREGADO

    if getattr(payload.role, "value", payload.role) == "psychologist" and tipo_de(school) in TIPOS_SOLO_AGREGADO:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Un programa o una empresa no tienen psicólogos: su equipo solo ve datos agregados.",
        )

    # avoid creating an invitation for an email that already belongs to the school
    existing_user = (
        db.query(User).filter(User.email == payload.email.lower()).first()
    )
    if existing_user and str(existing_user.school_id) == str(school.id):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Esa persona ya pertenece a tu colegio.",
        )

    inv = create_invitation(
        db,
        school=school,
        email=payload.email,
        role=payload.role,
        invited_by=caller,
        expires_in_days=payload.expires_in_days or 14,
    )

    log_action(
        db,
        user=caller,
        action="invitation.create",
        resource_type="invitation",
        resource_id=str(inv.id),
        payload={
            "school_id": str(school.id),
            "role": inv.role,
            "email_domain": (inv.email.split("@", 1)[1] if "@" in inv.email else None),
        },
        request=request,
    )

    email_sent = _enviar_invitacion(db, inv, school, request)

    school_panel_service.invalidate_cache(school.id)

    return _to_invitation_response(
        inv,
        inviter_email=caller.email,
        request=request,
        include_accept_url=True,
        email_sent=email_sent,
    )


@router.post(
    "/invitations/{invitation_id}/resend",
    response_model=InvitationResponse,
    summary="Reenviar una invitación pendiente o vencida · enlace y fecha nuevos",
)
def resend_invitation(
    invitation_id: UUID,
    request: Request,
    payload: Optional[InvitationResend] = None,
    bundle: tuple = Depends(_get_school_for_caller),
    db: DBSession = Depends(get_db),
):
    school, caller = bundle
    inv = db.query(Invitation).filter(Invitation.id == invitation_id).first()
    if not inv or str(inv.school_id) != str(school.id):
        raise HTTPException(status_code=404, detail="Invitación no encontrada.")
    # La misma regla que para anularla: la psicóloga, solo las suyas de estudiantes.
    if not _puede_gestionar(caller, inv):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Solo puedes reenviar las invitaciones de estudiantes que tú enviaste.",
        )
    if inv.status not in (InvitationStatus.PENDING.value, InvitationStatus.EXPIRED.value):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Esa invitación ya fue aceptada o anulada. Crea una nueva.",
        )
    inv = renovar(db, inv, expires_in_days=(payload or InvitationResend()).expires_in_days)
    email_sent = _enviar_invitacion(db, inv, school, request)
    log_action(
        db,
        user=caller,
        action="invitation.resend",
        resource_type="invitation",
        resource_id=str(inv.id),
        payload={"school_id": str(school.id), "role": inv.role, "email_sent": email_sent},
        request=request,
    )
    return _to_invitation_response(
        inv,
        inviter_email=caller.email,
        request=request,
        include_accept_url=True,
        email_sent=email_sent,
    )


@router.delete(
    "/invitations/{invitation_id}",
    response_model=InvitationResponse,
    summary="GH-S9 · revoke a pending invitation",
)
def delete_invitation(
    invitation_id: UUID,
    request: Request,
    bundle: tuple = Depends(_get_school_for_caller),
    db: DBSession = Depends(get_db),
):
    school, caller = bundle
    inv = db.query(Invitation).filter(Invitation.id == invitation_id).first()
    if not inv or str(inv.school_id) != str(school.id):
        raise HTTPException(status_code=404, detail="Invitation not found.")

    # psychologist can only revoke invitations they themselves issued for students
    if not _puede_gestionar(caller, inv):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Solo puedes anular las invitaciones de estudiantes que tú enviaste.",
        )

    inv = revoke_invitation(db, inv)

    log_action(
        db,
        user=caller,
        action="invitation.revoke",
        resource_type="invitation",
        resource_id=str(inv.id),
        payload={"school_id": str(school.id), "role": inv.role},
        request=request,
    )

    return _to_invitation_response(inv, inviter_email=caller.email)


# ============================================================================
# Public accept · POST /invitations/{token}/accept (no auth)
# ============================================================================


@public_router.get(
    "/{token}",
    response_model=InvitationLookupResponse,
    summary="GH-S9 · public · invitation lookup (returns school name + role + requires_auth)",
)
def get_invitation_by_token(token: str, db: DBSession = Depends(get_db)):
    """Lookup público de invitación por token.

    Devuelve metadata suficiente para que el FE renderice la pantalla correcta:
    - Si `status != 'ok'` → página de error (expirada / revocada / ya aceptada).
    - Si `status == 'ok'` y `requires_auth == True` → mostrar formulario de LOGIN
      (el email ya tiene cuenta activa con contraseña).
    - Si `status == 'ok'` y `requires_auth == False` → mostrar formulario de REGISTRO
      (el invitado es nuevo o tiene ghost row sin contraseña).

    `requires_auth` usa la misma lógica que F3.1 (invitation takeover):
    True ↔ existe User con email, is_active=True, hashed_password IS NOT NULL.
    """
    inv, reason = lookup_token(db, token)
    if not inv:
        raise HTTPException(status_code=404, detail="Invitation not found.")
    if reason != "ok":
        # do not leak details · provide enough to render an error page
        return InvitationLookupResponse(
            status=reason,
            school_id=str(inv.school_id),
            role=inv.role,
            email=inv.email,
        )
    school = db.query(School).filter(School.id == inv.school_id).first()
    auth_required = is_established_account(db, inv.email)
    return InvitationLookupResponse(
        status="ok",
        school_id=str(inv.school_id),
        school_name=school.name if school else None,
        role=inv.role,
        email=inv.email,
        expires_at=inv.expires_at.isoformat(),
        requires_auth=auth_required,
        school_tipo=tipo_de(school),
    )


@public_router.post(
    "/{token}/accept",
    response_model=InvitationAcceptResponse,
    summary="GH-S9 · public · accept invitation and create user",
    dependencies=[Depends(_rate_limit_invitation_accept)],
)
def accept_invitation(
    token: str,
    payload: InvitationAccept,
    request: Request,
    db: DBSession = Depends(get_db),
    caller: Optional[User] = Depends(get_optional_current_user),
):
    """Accept an invitation token and either create a new user or link an existing one.

    GH-S11.5-BE-04 · takeover protection (QA-AUD-031 + QA-AUD-032 + QA-AUD-010):
      - If the invitation email maps to an EXISTING established account
        (is_active=True, hashed_password is not None), the requester MUST be
        authenticated as that exact account. Anonymous requests → 401.
        Authenticated as a different account → 403.
      - Cross-role protection: if the existing account has an established role
        that is NOT compatible with the invitation role (e.g. psychologist invited
        as student), the accept is blocked with 409.
      - For NEW accounts (no prior user with that email): creates the account as
        before. The `password` field in the payload is required for this path.
      - For EXISTING accounts (legitimate owner authenticated): does NOT change
        the account's password; only updates school_id, role if applicable, and
        marks the invitation accepted.
    """
    inv, reason = lookup_token(db, token)
    if not inv:
        raise HTTPException(status_code=404, detail="Invitation not found.")
    if reason != "ok":
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail=f"Invitation is {reason}.",
        )

    school = db.query(School).filter(School.id == inv.school_id).first()
    if not school:
        raise HTTPException(status_code=404, detail="Colegio no encontrado.")
    if school.archived_at is not None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="El colegio está archivado.",
        )

    # license + seats: only for student invitations
    if inv.role == "student":
        from app.services.license_service import assert_can_register_student
        assert_can_register_student(db, school.id)

    if inv.role == UserRole.PARENT.value and inv.student_user_id is not None:
        sigue = (
            db.query(User.id)
            .filter(User.id == inv.student_user_id, User.school_id == school.id)
            .first()
        )
        if sigue is None:
            raise HTTPException(
                status_code=status.HTTP_410_GONE,
                detail="Ese estudiante ya no está en el colegio que te invitó. Escríbele al colegio.",
            )

    # --- Takeover protection (GH-S11.5-BE-04) ---
    existing = db.query(User).filter(User.email == inv.email.lower()).first()

    # Una cuenta suspendida no es "establecida" y se podía reactivar solo con el
    # enlace, que el colegio también tiene. En la de un acudiente eso entregaba
    # los datos de sus otros hijos: no se abre por aquí.
    if existing and existing.role == UserRole.PARENT and motivo_de_bloqueo(existing, False):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Tu cuenta está suspendida. Escríbele al equipo de Mentoring.",
        )

    if existing:
        # Determine if this is an "established" account that has a real password
        # and is active (i.e. not a bare ghost row from an earlier partial flow).
        is_established = existing.is_active and existing.hashed_password is not None

        if is_established:
            # The invitation email already belongs to an established account.
            # The request MUST carry a valid JWT for that specific user.
            # Any other situation is a potential account-takeover attempt.
            if caller is None:
                logger.warning(
                    "invitation.accept · anonymous request for established account · "
                    "inv_id=%s email_hash=%s",
                    inv.id,
                    hash(inv.email),
                )
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail=(
                        "Esta invitación es para una cuenta existente. "
                        "Inicia sesión primero y luego acepta la invitación."
                    ),
                    headers={"WWW-Authenticate": "Bearer"},
                )

            if str(caller.id) != str(existing.id):
                logger.warning(
                    "invitation.accept · cross-account takeover attempt blocked · "
                    "inv_id=%s caller_id=%s target_id=%s",
                    inv.id,
                    caller.id,
                    existing.id,
                )
                log_action(
                    db,
                    user=caller,
                    action="invitation.accept_blocked_takeover",
                    resource_type="invitation",
                    resource_id=str(inv.id),
                    payload={
                        "school_id": str(school.id),
                        "inv_role": inv.role,
                        "caller_id": str(caller.id),
                        "target_email_hash": hash(inv.email),
                    },
                    request=request,
                )
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=(
                        "Esta invitación es para otro correo. "
                        "Cierra sesión y entra con la cuenta a la que le llegó."
                    ),
                )

            # Authenticated as the correct user. Log the auth state.
            logger.info(
                "invitation.accept · established account authenticated · "
                "inv_id=%s user_id=%s",
                inv.id,
                existing.id,
            )

        # Cross-role check (QA-AUD-032): prevent horizontal role confusion.
        # An existing psychologist must not be downgraded to student via invitation.
        target_role = UserRole(inv.role)
        ROLE_HIERARCHY = {
            UserRole.SUPER_ADMIN: 100,
            UserRole.SCHOOL_ADMIN: 50,
            UserRole.PSYCHOLOGIST: 30,
            UserRole.STUDENT: 10,
        }
        # Un acudiente y alguien del colegio son mundos aparte: ni una cuenta de
        # estudiante pasa a ver a otro como su acudiente, ni al revés.
        if (existing.role == UserRole.PARENT) != (target_role == UserRole.PARENT):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Ese correo ya tiene una cuenta de otro tipo. Pide la invitación a otro correo.",
            )
        existing_rank = ROLE_HIERARCHY.get(existing.role, 0)
        target_rank = ROLE_HIERARCHY.get(target_role, 0)

        if existing_rank > target_rank:
            logger.warning(
                "invitation.accept · cross-role takeover blocked · "
                "inv_id=%s existing_role=%s inv_role=%s user_id=%s",
                inv.id,
                existing.role,
                inv.role,
                existing.id,
            )
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"El rol de la invitación ({inv.role}) es incompatible con "
                    f"el rol actual de la cuenta ({existing.role.value})."
                ),
            )

        # Cross-school check: do not move established accounts to a different school
        # unless they have no school yet.
        if existing.school_id and str(existing.school_id) != str(school.id):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Ese correo ya pertenece a otro colegio.",
            )

        # All checks passed: link the existing account to this school. El acudiente
        # no es del colegio: lo une su hijo, y puede tener hijos en dos colegios.
        if target_role != UserRole.PARENT:
            existing.school_id = school.id
        # Promote role only for genuine upgrades (student → higher-privileged role).
        if existing.role == UserRole.STUDENT and target_role in (
            UserRole.PSYCHOLOGIST,
            UserRole.SCHOOL_ADMIN,
        ):
            existing.role = target_role
        # NOTE: we intentionally do NOT change the password for established accounts.
        # The payload.password field is ignored for this path. Only new accounts
        # receive a password from the accept payload.
        if payload.name and not existing.name:
            existing.name = payload.name
        existing.is_active = True
        db.commit()
        db.refresh(existing)
        user = existing

    else:
        # New account: create from scratch using the invitation email + chosen password.
        # Sin autorizacion de tratamiento no se crea la cuenta · mismo candado que
        # en /auth/register. Va antes del `User(...)` para no dejar filas a medias.
        if not payload.acepta_tratamiento_datos:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=(
                    "Para crear tu cuenta necesitamos que autorices el tratamiento "
                    "de tus datos personales."
                ),
            )
        target_role = UserRole(inv.role)
        logger.info(
            "invitation.accept · new account created · inv_id=%s role=%s",
            inv.id,
            inv.role,
        )
        user = User(
            email=inv.email.lower(),
            hashed_password=get_password_hash(payload.password),
            name=payload.name,
            role=target_role,
            school_id=None if target_role == UserRole.PARENT else school.id,
            onboarding_status=(
                OnboardingStatus.COMPLETED
                if target_role in (UserRole.PSYCHOLOGIST, UserRole.SCHOOL_ADMIN, UserRole.PARENT)
                else OnboardingStatus.NOT_STARTED
            ),
        )
        db.add(user)
        db.commit()
        db.refresh(user)

        # Consentimientos y correo DESPUES del commit y en su propio try: la
        # cuenta ya existe, y ni una fila de auditoria ni un proveedor de correo
        # caido pueden dejar a la persona sin poder entrar.
        from app.services import consent_service, welcome_email

        try:
            consent_service.grant_consent(db, user, "data_processing", request=request)
            if payload.acepta_comunicaciones:
                consent_service.grant_consent(db, user, "communications", request=request)
            db.commit()
        except Exception:  # pragma: no cover · defensivo
            db.rollback()
            logger.exception(
                "invitation.accept · no se pudieron registrar los consentimientos"
            )
        db.refresh(user)

        try:
            # El texto de bienvenida le habla al estudiante ("voy a acompañarte…").
            if target_role == UserRole.STUDENT:
                welcome_email.enviar_bienvenida(user)
        except Exception:  # pragma: no cover · defensivo
            logger.exception(
                "invitation.accept · no se pudo enviar el correo de bienvenida"
            )

    aplicar_al_aceptar(db, inv, user, todas=existing is None)
    cerrar_avisos(db, inv, user)
    mark_accepted(db, inv, user)

    log_action(
        db,
        user=user,
        action="invitation.accept",
        resource_type="invitation",
        resource_id=str(inv.id),
        payload={
            "school_id": str(school.id),
            "role": inv.role,
            "auth_state": "authenticated" if caller else "anonymous",
            "account_existed": existing is not None,
        },
        request=request,
    )
    school_panel_service.invalidate_cache(school.id)

    access_token = create_access_token(data={"sub": str(user.id)})
    return InvitationAcceptResponse(
        access_token=access_token,
        user_id=user.id,
        role=inv.role,  # type: ignore[arg-type]
        school_id=school.id,
        email=user.email,
    )
