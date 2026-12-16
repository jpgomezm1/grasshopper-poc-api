"""Panel del colegio · lo que pidió el rediseño de los roles de equipo (2026-12).

Vive aparte de `school_panel` y `school_admin` para no seguir engordando esos
dos archivos, pero usa SUS mismas puertas (`_get_school_admin_caller`,
`_get_school_staff_caller`) y la misma regla de los programas y empresas
(`solo_agregado`): nada de esto abre un camino nuevo a los datos de nadie.

    GET  /school/me/resumen                      · portada · equipo del colegio
    GET  /school/me/config                       · nombre, logo, zona, licencia
    POST /school/me/students/reminder            · recordatorio a estudiantes
    POST /school/me/students/bulk-invite/preview · revisar antes de invitar
    GET  /school/me/events/{id}/confirmados      · quién va
    GET  /school/me/reports/download             · PDF y Excel
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any, Dict, List, Literal, Optional
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, or_
from sqlalchemy.orm import Session as DBSession

from app.api.v1.org_privacidad import TIPOS_SOLO_AGREGADO, solo_agregado, tipo_de
from app.api.v1.school_admin import (
    _get_school_admin_caller,
    _get_school_staff_caller,
    log_action,
)
from app.db.database import get_db
from app.db.models import (
    ClinicalAlert,
    Cohort,
    Invitation,
    InvitationStatus,
    Notification,
    Report,
    School,
    SchoolEvent,
    SchoolEventRSVP,
    User,
    UserRole,
    VocationalTestResult,
)
from app.schemas.school_admin import BulkInvitePreviewRequest
from app.services import avance_service, correos_equipo, reportes_colegio, school_admin_service
from app.services.invitation_service import vencer_pendientes
from app.services.license_service import _current_active_license
from app.services.storage_service import get_signed_url

router = APIRouter(
    prefix="/school/me", tags=["School · equipo"], dependencies=[Depends(solo_agregado)]
)

# Un recordatorio por estudiante al día: el botón se puede tocar otra vez sin
# querer, y a un menor no se le insiste.
_ESPERA_RECORDATORIO = timedelta(hours=24)


def _cupos(db: DBSession, school: School) -> Dict[str, Any]:
    lic = _current_active_license(db, school.id)
    usados = (
        db.query(func.count(User.id))
        .filter(
            User.school_id == school.id,
            User.role == UserRole.STUDENT,
            User.is_active.is_(True),
        )
        .scalar()
        or 0
    )
    return {
        # None y no 0: sin licencia registrada no es lo mismo que sin cupos.
        "seats_total": lic.seats if lic else None,
        "seats_used": int(usados),
        "seats_free": max(0, lic.seats - int(usados)) if lic else None,
        "license_tier": getattr(lic.tier, "value", lic.tier) if lic else None,
        "license_expires_at": lic.expires_at if lic else school.license_expires_at,
    }


@router.get("/resumen")
def resumen(bundle=Depends(_get_school_staff_caller), db: DBSession = Depends(get_db)):
    school, _ = bundle
    vencer_pendientes(db, school.id)
    estudiantes = (
        db.query(User)
        .filter(User.school_id == school.id, User.role == UserRole.STUDENT, User.is_active.is_(True))
        .all()
    )
    avances = avance_service.avances_de(db, estudiantes) if estudiantes else {}
    por_grado: Dict[int, List[int]] = {}
    for u in estudiantes:
        if u.grade is not None:
            por_grado.setdefault(u.grade, []).append(int(avances[u.id].porcentaje))

    def _cuantas(estado: str) -> int:
        return (
            db.query(func.count(Invitation.id))
            .filter(Invitation.school_id == school.id, Invitation.status == estado)
            .scalar()
            or 0
        )

    pendientes = db.query(ClinicalAlert.severity).filter(
        ClinicalAlert.school_id == school.id,
        ClinicalAlert.student_user_id.in_(school_admin_service.de_aqui(school.id)),
        ClinicalAlert.acknowledged_at.is_(None),
    ).all()
    cupos = _cupos(db, school)
    cupos.pop("license_tier")
    return {
        "students_total": len(estudiantes),
        "by_grade": [
            {"grade": g, "students": len(p), "avg_progress_pct": round(sum(p) / len(p))}
            for g, p in sorted(por_grado.items())
        ],
        "without_grade": sum(1 for u in estudiantes if u.grade is None),
        "pending_alerts": len(pendientes),
        "pending_high_alerts": sum(1 for (s,) in pendientes if s == "high"),
        "expired_invitations": _cuantas(InvitationStatus.EXPIRED.value),
        "pending_invitations": _cuantas(InvitationStatus.PENDING.value),
        "recent": _recientes(db, {u.id: u for u in estudiantes}),
        **cupos,
    }


def _recientes(db: DBSession, estudiantes: Dict[UUID, User], limite: int = 8) -> List[dict]:
    """Los últimos hitos, uno por estudiante · qué hizo, nunca con qué resultado."""
    if not estudiantes:
        return []
    from app.services.avance_service import _nombres_de_tests

    nombres = _nombres_de_tests()
    ids = list(estudiantes)
    hitos = [
        (cuando, uid, "test", nombres.get(test_id, "Test"))
        for uid, test_id, cuando in db.query(
            VocationalTestResult.user_id, VocationalTestResult.test_id, VocationalTestResult.created_at
        )
        .filter(VocationalTestResult.user_id.in_(ids))
        .order_by(VocationalTestResult.created_at.desc())
        .limit(100)
        .all()
    ]
    hitos += [
        (cuando, uid, "reporte", "Reporte listo")
        for uid, cuando in db.query(Report.user_id, Report.created_at)
        .filter(Report.user_id.in_(ids))
        .order_by(Report.created_at.desc())
        .limit(50)
        .all()
    ]
    hitos += [(u.created_at, u.id, "registro", "Creó su cuenta") for u in estudiantes.values()]
    salida, vistos = [], set()
    for cuando, uid, que, detalle in sorted(hitos, key=lambda h: h[0], reverse=True):
        if uid in vistos:
            continue
        vistos.add(uid)
        u = estudiantes[uid]
        salida.append(
            {
                "student_user_id": uid,
                "name": u.name or u.email,
                "grade": u.grade,
                "what": que,
                "detail": detalle,
                "at": cuando,
            }
        )
        if len(salida) == limite:
            break
    return salida


@router.get("/config")
def configuracion(bundle=Depends(_get_school_staff_caller), db: DBSession = Depends(get_db)):
    school, _ = bundle
    logo = None
    if school.logo_url:
        try:
            # En la base se guarda la ruta; la pantalla necesita una dirección.
            logo = (
                school.logo_url
                if school.logo_url.startswith(("http://", "https://"))
                else get_signed_url(school.logo_url)
            )
        except Exception:  # noqa: BLE001 · sin logo se muestra el nombre
            logo = None
    return {
        "id": school.id,
        "name": school.name,
        "tipo": tipo_de(school),
        "logo_url": logo,
        "branding_primary_color": school.branding_primary_color,
        "secondary_color": school.secondary_color,
        "locale": school.locale,
        "timezone": school.timezone,
        "academic_year": school.academic_year,
        "city": school.city,
        "country": school.country,
        **_cupos(db, school),
    }


class RecordatorioIn(BaseModel):
    student_user_ids: List[UUID] = Field(..., min_length=1, max_length=200)
    message: Optional[str] = Field(None, max_length=500)


@router.post("/students/reminder")
def recordar(
    payload: RecordatorioIn,
    background: BackgroundTasks,
    bundle=Depends(_get_school_staff_caller),
    db: DBSession = Depends(get_db),
):
    """Aviso en la app (siempre) y correo (si hay proveedor)."""
    from app.services import notifications_service

    school, user = bundle
    pedidos = set(payload.student_user_ids)
    estudiantes = (
        db.query(User)
        .filter(
            User.id.in_(pedidos),
            User.school_id == school.id,
            User.role == UserRole.STUDENT,
            User.is_active.is_(True),
        )
        .all()
    )
    if not estudiantes:
        raise HTTPException(status_code=404, detail="No encontramos a esos estudiantes en tu colegio.")
    recientes = {
        uid
        for uid, data in db.query(Notification.user_id, Notification.data)
        .filter(
            Notification.user_id.in_([u.id for u in estudiantes]),
            Notification.type == "school.reminder",
            Notification.created_at >= datetime.utcnow() - _ESPERA_RECORDATORIO,
        )
        .all()
    }
    destino = [u for u in estudiantes if u.id not in recientes]
    mensaje = (payload.message or "").strip()
    if destino:
        notifications_service.fan_out(
            db,
            user_ids=[u.id for u in destino],
            type="school.reminder",
            title=f"{school.name[:120]} te recuerda tu proceso",
            body=mensaje or "Tu proceso sigue abierto. Puedes retomarlo donde lo dejaste.",
            data={"navigate_to": "/home"},
        )
    hay_correo = correos_equipo.hay_proveedor()
    if hay_correo and destino:
        background.add_task(
            correos_equipo.enviar_varios,
            [correos_equipo.recordatorio(u, school, mensaje) for u in destino],
        )
    log_action(
        db, user, "school_admin.student_reminder", entity_type="school", entity_id=str(school.id),
        meta={"notified": len(destino), "email_available": hay_correo},
    )
    return {
        "notified": len(destino),
        "email_available": hay_correo,
        "emails_queued": len(destino) if hay_correo else 0,
        # A los que ya se les recordó hoy, más los que no son de este colegio.
        "skipped": len(pedidos) - len(destino),
        "already_reminded": len(recientes),
    }


_CORREO = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

_DETALLE = {
    "ok": None,
    "correo_invalido": "Revisa el correo.",
    "repetido": "Está dos veces en la lista.",
    "ya_tiene_cuenta": "Ya tiene cuenta en Mentoring.",
    "ya_invitado": "Ya tiene una invitación pendiente.",
    "grupo_no_existe": "Ese grupo no existe: se invitará sin grupo.",
}


@router.post("/students/bulk-invite/preview")
def previsualizar_invitaciones(
    payload: BulkInvitePreviewRequest,
    bundle=Depends(_get_school_admin_caller),
    db: DBSession = Depends(get_db),
):
    """Qué pasaría con cada fila · no crea nada."""
    school, _ = bundle
    vencer_pendientes(db, school.id)
    correos = {r.email.strip().lower() for r in payload.rows if r.email.strip()}
    con_cuenta = {
        e.lower() for (e,) in db.query(User.email).filter(User.email.in_(correos)).all()
    }
    invitados = {
        e.lower()
        for (e,) in db.query(Invitation.email)
        .filter(
            Invitation.email.in_(correos),
            Invitation.school_id == school.id,
            Invitation.status == InvitationStatus.PENDING.value,
        )
        .all()
    }
    grupos = {
        k.strip().lower()
        for (k,) in db.query(Cohort.key)
        .filter(Cohort.school_id == school.id, Cohort.archived_at.is_(None))
        .all()
    }
    vistos: set = set()
    items = []
    for n, r in enumerate(payload.rows, start=1):
        correo = r.email.strip().lower()
        grupo = (r.cohort_key or "").strip()
        if not _CORREO.match(correo):
            estado = "correo_invalido"
        elif correo in vistos:
            estado = "repetido"
        elif correo in con_cuenta:
            estado = "ya_tiene_cuenta"
        elif correo in invitados:
            estado = "ya_invitado"
        elif grupo and grupo.lower() not in grupos:
            estado = "grupo_no_existe"
        else:
            estado = "ok"
        vistos.add(correo)
        items.append(
            {
                "row": n,
                "email": r.email.strip(),
                "name": (r.name or "").strip() or None,
                "cohort_key": grupo or None,
                "status": estado,
                "detail": _DETALLE[estado],
            }
        )
    return {
        "total": len(items),
        "ok": sum(1 for i in items if i["status"] in ("ok", "grupo_no_existe")),
        "seats_free": _cupos(db, school)["seats_free"],
        "items": items,
    }


@router.get("/events/{event_id}/confirmados")
def confirmados(
    event_id: UUID,
    bundle=Depends(_get_school_admin_caller),
    db: DBSession = Depends(get_db),
):
    school, _ = bundle
    evento = (
        db.query(SchoolEvent.id)
        .filter(SchoolEvent.id == event_id, SchoolEvent.school_id == school.id)
        .first()
    )
    if not evento:
        raise HTTPException(status_code=404, detail="Evento no encontrado.")
    filas = (
        db.query(SchoolEventRSVP, User)
        .join(User, User.id == SchoolEventRSVP.user_id)
        .filter(
            SchoolEventRSVP.event_id == event_id,
            or_(User.role != UserRole.STUDENT, User.school_id == school.id),
        )
        .order_by(SchoolEventRSVP.responded_at.desc())
        .all()
    )
    # En un programa o una empresa, quién va es un dato individual: solo conteos.
    con_nombres = tipo_de(school) not in TIPOS_SOLO_AGREGADO
    return {
        **{e: sum(1 for r, _u in filas if r.status == e) for e in ("going", "maybe", "declined")},
        "items": [
            {
                "name": u.name or u.email,
                "role": u.role.value,
                "status": r.status,
                "responded_at": r.responded_at,
            }
            for r, u in filas
        ]
        if con_nombres
        else [],
    }


@router.get("/reports/download")
def descargar_reporte(
    kind: Literal["rectoria", "grupos", "detenidos"] = Query(...),
    cohort_id: Optional[UUID] = Query(None),
    bundle=Depends(_get_school_admin_caller),
    db: DBSession = Depends(get_db),
):
    school, user = bundle
    if cohort_id and not (
        db.query(Cohort.id).filter(Cohort.id == cohort_id, Cohort.school_id == school.id).first()
    ):
        raise HTTPException(status_code=404, detail="Grupo no encontrado.")
    contenido, tipo, extension = reportes_colegio.generar(db, school, kind, cohort_id)
    # Sale con nombres de estudiantes: queda dicho quién se lo llevó.
    log_action(
        db, user, "school_admin.report_download", entity_type="school", entity_id=str(school.id),
        meta={"kind": kind, "cohort_id": str(cohort_id) if cohort_id else None},
    )
    nombre = f"mentoring-{kind}-{datetime.utcnow():%Y-%m-%d}.{extension}"
    return Response(
        content=contenido,
        media_type=tipo,
        headers={"Content-Disposition": f'attachment; filename="{nombre}"'},
    )
