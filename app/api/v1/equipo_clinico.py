"""Psicología y asesoría · lo que pidió el rediseño de los roles de equipo (2026-12).

Usa las MISMAS puertas de `clinical.py` (`_require_clinical_role` y
`_resolve_student_in_scope`): psicóloga de su colegio, asesor con su alcance y
super admin. Ni el colegio, ni la familia, ni el estudiante entran aquí.

    GET/PUT /gh/students/{id}/followup-plan  · plan de seguimiento
    GET     /gh/students/{id}/changes        · qué cambió desde la última sesión
    GET     /gh/risk-flags                   · riesgo crítico YA detectado
    GET     /gh/sessions-stats               · cuentas de las sesiones
    POST    /gh/students/{id}/send-program   · mandarle un programa con motivo
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import or_
from sqlalchemy.orm import Session as DBSession

from app.api.v1.auth import get_current_user
from app.api.v1.clinical import _require_clinical_role, _resolve_student_in_scope
from app.api.v1.gh_team import _require_gh_advisor_or_super
from app.api.v1.ofertas import _programa_por_id_o_slug
from app.core.hora_colombia import en_colombia
from app.db.database import get_db
from app.db.models import (
    ExtracurricularActivity,
    JournalEntry,
    OrientationSession,
    Report,
    SavedOferta,
    Session as JourneySession,
    StudentDossierNote,
    User,
    UserRole,
    VocationalTestResult,
)
from app.services import orientation_session_service, riesgo_guardado
from app.services.alcance import estudiantes_de
from app.services.audit_service import log_action
from app.services.avance_service import _nombres_de_tests

router = APIRouter(prefix="/gh", tags=["Equipo · psicología y asesoría"])


# ---------------------------------------------------------------------------
# Plan de seguimiento
# ---------------------------------------------------------------------------
# Es el mismo dato que la ficha ya guardaba como nota "general" del expediente
# con una marca al principio. Se conserva ese formato: los planes escritos antes
# se siguen leyendo, y no hay dos sitios donde mirar.

_MARCA = "[FOLLOWUP]"
_TAREAS = "Tareas para el estudiante:"
_PROXIMA = "Próxima sesión:"


class PlanIn(BaseModel):
    tasks: str = Field("", max_length=6000)
    next_session: str = Field("", max_length=2000)


def _armar_plan(tareas: str, proxima: str) -> str:
    return f"{_MARCA}\n{_TAREAS}\n{tareas.strip()}\n---\n{_PROXIMA}\n{proxima.strip()}"


def _leer_plan(contenido: str) -> tuple[str, str]:
    cuerpo = contenido.removeprefix(_MARCA).strip()
    # Se parte por el separador Y el rótulo: las tareas pueden traer su propio "---".
    tareas, _, proxima = cuerpo.partition(f"\n---\n{_PROXIMA}")
    return tareas.removeprefix(_TAREAS).strip(), proxima.strip()


def _planes(db: DBSession, student_id: UUID):
    return (
        db.query(StudentDossierNote)
        .filter(
            StudentDossierNote.student_user_id == student_id,
            StudentDossierNote.section == "general",
            StudentDossierNote.content.startswith(_MARCA, autoescape=True),
        )
        .order_by(StudentDossierNote.updated_at.desc())
    )


def _plan_a_respuesta(db: DBSession, nota: Optional[StudentDossierNote]) -> dict:
    if nota is None:
        return {"tasks": "", "next_session": "", "updated_at": None, "author_name": None}
    tareas, proxima = _leer_plan(nota.content)
    autor = db.query(User).filter(User.id == nota.advisor_user_id).first()
    return {
        "tasks": tareas,
        "next_session": proxima,
        "updated_at": nota.updated_at,
        "author_name": (autor.name or autor.email) if autor else None,
    }


@router.get("/students/{user_id}/followup-plan")
def ver_plan(
    user_id: UUID,
    db: DBSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _require_clinical_role(current_user)
    student = _resolve_student_in_scope(db, user_id, current_user)
    return _plan_a_respuesta(db, _planes(db, student.id).first())


@router.put("/students/{user_id}/followup-plan")
def guardar_plan(
    user_id: UUID,
    body: PlanIn,
    db: DBSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _require_clinical_role(current_user)
    student = _resolve_student_in_scope(db, user_id, current_user)
    # Una nota del expediente solo la edita quien la escribió: si el plan vigente
    # es de otra persona, se guarda uno propio, que pasa a ser el vigente, y el
    # anterior queda intacto.
    nota = (
        _planes(db, student.id)
        .filter(StudentDossierNote.advisor_user_id == current_user.id)
        .first()
    )
    contenido = _armar_plan(body.tasks, body.next_session)
    if nota is None:
        nota = StudentDossierNote(
            student_user_id=student.id, advisor_user_id=current_user.id, section="general"
        )
        db.add(nota)
    nota.content = contenido
    nota.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(nota)
    log_action(
        db,
        user=current_user,
        action="followup_plan.update",
        resource_type="student_dossier_note",
        resource_id=str(nota.id),
        payload={"student_user_id": str(student.id)},
    )
    return _plan_a_respuesta(db, nota)


# ---------------------------------------------------------------------------
# Lo que cambió desde la última sesión
# ---------------------------------------------------------------------------


@router.get("/students/{user_id}/changes")
def cambios(
    user_id: UUID,
    db: DBSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Qué hizo el estudiante desde la última sesión realizada que esta persona
    puede ver. Dice qué pasó, no el contenido: para eso está el expediente."""
    _require_clinical_role(current_user)
    student = _resolve_student_in_scope(db, user_id, current_user)
    ahora = datetime.utcnow()
    ultima = next(
        (
            s
            for s in db.query(OrientationSession)
            .filter(
                OrientationSession.student_user_id == student.id,
                OrientationSession.status == "completed",
                OrientationSession.scheduled_at <= ahora,
            )
            .order_by(OrientationSession.scheduled_at.desc())
            .all()
            if orientation_session_service.can_view_session(s, current_user, db=db)
        ),
        None,
    )
    if ultima is None:
        return {"since": None, "last_session_id": None, "items": []}
    desde = ultima.scheduled_at
    nombres = _nombres_de_tests()
    items = [
        {"kind": "test", "title": f"Terminó el test {nombres.get(t, t)}", "at": cuando}
        for t, cuando in db.query(VocationalTestResult.test_id, VocationalTestResult.created_at)
        .filter(VocationalTestResult.user_id == student.id, VocationalTestResult.created_at > desde)
        .all()
    ]
    items += [
        {"kind": "reporte", "title": "Generó su reporte", "at": cuando}
        for (cuando,) in db.query(Report.created_at)
        .filter(Report.user_id == student.id, Report.created_at > desde)
        .all()
    ]
    items += [
        {"kind": "diario", "title": "Escribió en su diario", "at": cuando}
        for (cuando,) in db.query(JournalEntry.created_at)
        .join(JourneySession, JourneySession.id == JournalEntry.session_id)
        .filter(
            JourneySession.user_id == student.id,
            JournalEntry.created_at > desde,
            # Las automáticas las escribe la app, no el estudiante.
            JournalEntry.auto_generated.is_(False),
        )
        .all()
    ]
    items += [
        {"kind": "actividad", "title": f"Agregó la actividad {nombre}", "at": cuando}
        for nombre, cuando in db.query(
            ExtracurricularActivity.name, ExtracurricularActivity.created_at
        )
        .filter(
            ExtracurricularActivity.user_id == student.id,
            ExtracurricularActivity.created_at > desde,
        )
        .all()
    ]
    items.sort(key=lambda i: i["at"], reverse=True)
    return {"since": desde, "last_session_id": ultima.id, "items": items[:50]}


# ---------------------------------------------------------------------------
# Riesgo crítico ya detectado
# ---------------------------------------------------------------------------


@router.get("/risk-flags")
def riesgo_critico(
    db: DBSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Solo muestra lo que el análisis guardado ya dijo: no analiza, no llama a
    la IA y no avisa a nadie."""
    _require_clinical_role(current_user)
    q = db.query(User).filter(
        User.role == UserRole.STUDENT,
        User.is_active.is_(True),
        User.clinical_analysis_cached_at.isnot(None),
    )
    if current_user.role == UserRole.PSYCHOLOGIST:
        if not current_user.school_id:
            return {"items": []}
        q = q.filter(User.school_id == current_user.school_id)
    elif current_user.role == UserRole.GH_ADVISOR:
        q = q.filter(or_(User.school_id.is_(None), User.gh_contact_requested_at.isnot(None)))
    return {"items": riesgo_guardado.criticos(q.order_by(User.clinical_analysis_cached_at.desc()).all())}


# ---------------------------------------------------------------------------
# Cuentas de las sesiones
# ---------------------------------------------------------------------------


@router.get("/sessions-stats")
def cuentas_de_sesiones(
    date_from: Optional[datetime] = Query(None),
    date_to: Optional[datetime] = Query(None),
    db: DBSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _require_clinical_role(current_user)
    q = db.query(OrientationSession.status, OrientationSession.type, OrientationSession.scheduled_at)
    if current_user.role != UserRole.SUPER_ADMIN:
        q = q.filter(
            OrientationSession.advisor_user_id == current_user.id,
            OrientationSession.student_user_id.in_(estudiantes_de(current_user)),
        )
    desde = orientation_session_service.a_utc(date_from)
    hasta = orientation_session_service.a_utc(date_to)
    if desde:
        q = q.filter(OrientationSession.scheduled_at >= desde)
    if hasta:
        q = q.filter(OrientationSession.scheduled_at <= hasta)
    filas = q.all()
    ahora = datetime.utcnow()
    n = {e: sum(1 for f in filas if f.status == e) for e in ("completed", "no_show", "cancelled", "scheduled")}
    citadas = n["completed"] + n["no_show"]
    tipos: dict = {}
    semanas: dict = {}
    for f in filas:
        tipos[f.type] = tipos.get(f.type, 0) + 1
        if f.status in ("completed", "no_show"):
            dia = en_colombia(f.scheduled_at).date()
            lunes = dia - timedelta(days=dia.weekday())
            semanas.setdefault(lunes, {"completed": 0, "no_show": 0})[f.status] += 1
    return {
        "total": len(filas),
        **n,
        # Agendadas cuya hora ya pasó y nadie ha cerrado.
        "overdue": sum(1 for f in filas if f.status == "scheduled" and f.scheduled_at < ahora),
        "attendance_pct": round(n["completed"] * 100 / citadas) if citadas else None,
        "by_type": [{"type": t, "count": c} for t, c in sorted(tipos.items(), key=lambda x: -x[1])],
        "by_week": [{"week_start": s, **c} for s, c in sorted(semanas.items())],
    }


# ---------------------------------------------------------------------------
# Mandar un programa
# ---------------------------------------------------------------------------


class EnviarProgramaIn(BaseModel):
    oferta_id: str = Field(..., min_length=1, max_length=100)
    note: Optional[str] = Field(None, max_length=500)


@router.post("/students/{user_id}/send-program")
def enviar_programa(
    user_id: UUID,
    body: EnviarProgramaIn,
    db: DBSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Queda entre sus programas guardados y le llega un aviso con el motivo."""
    from app.services import notifications_service

    _require_gh_advisor_or_super(current_user)
    student = _resolve_student_in_scope(db, user_id, current_user)
    programa = _programa_por_id_o_slug(db, body.oferta_id.strip())
    if programa is None or not programa.active:
        raise HTTPException(status_code=404, detail="Ese programa ya no está en el catálogo.")
    ya = (
        db.query(SavedOferta.id)
        .filter(
            SavedOferta.user_id == student.id,
            SavedOferta.oferta_id.in_({str(programa.id), programa.slug}),
        )
        .first()
        is not None
    )
    if not ya:
        db.add(SavedOferta(user_id=student.id, oferta_id=str(programa.id)))
        db.commit()
    motivo = (body.note or "").strip()
    quien = (current_user.name or "").strip() or "Tu asesor"
    notifications_service.create_notification(
        db,
        user_id=student.id,
        type="program.recommended",
        title=f"{quien} te recomienda un programa",
        body=f"{programa.name}. {motivo}" if motivo else programa.name,
        data={
            "oferta_id": str(programa.id),
            "note": motivo or None,
            "navigate_to": f"/ofertas/{programa.slug or programa.id}",
        },
    )
    log_action(
        db,
        user=current_user,
        action="student.program_recommended",
        resource_type="user",
        resource_id=str(student.id),
        payload={"program_id": str(programa.id), "already_saved": ya},
    )
    return {"saved": True, "already_saved": ya}
