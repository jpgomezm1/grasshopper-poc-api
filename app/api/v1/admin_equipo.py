"""Administrador · lo que pidió el rediseño de los roles de equipo (2026-12).

    GET /admin/attention          · lo que necesita atención hoy
    GET /admin/users/{id}/detail  · cuenta, plan, familia y últimos movimientos

Solo super admin.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Dict, List
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, or_
from sqlalchemy.orm import Session as DBSession

from app.api.v1.auth import get_current_user
from app.api.v1.users_admin import _require_super_admin, _to_admin_user
from app.db.database import get_db
from app.db.models import (
    AdminAlert,
    AuditLog,
    ErrorLog,
    License,
    ParentRelationship,
    School,
    User,
    UserRole,
)
from app.services import auditoria_legible, parental_consent_service, plan_service
from app.services.license_service import licencia_vigente

router = APIRouter(prefix="/admin", tags=["Admin · equipo"])

_DIAS = 30


@router.get("/attention")
def atencion(db: DBSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    _require_super_admin(current_user)
    ahora = datetime.utcnow()
    por_vencer: List[dict] = []
    vencidas: List[dict] = []
    quietos: List[dict] = []

    movimiento: Dict[UUID, datetime] = dict(
        db.query(User.school_id, func.max(User.updated_at))
        .filter(User.role == UserRole.STUDENT, User.school_id.isnot(None))
        .group_by(User.school_id)
        .all()
    )
    for escuela in db.query(School).filter(School.archived_at.is_(None)).order_by(School.name).all():
        fila = {"school_id": escuela.id, "name": escuela.name}
        vigente = licencia_vigente(db, escuela.id)
        if vigente is not None:
            if vigente.expires_at and vigente.expires_at <= ahora + timedelta(days=_DIAS):
                por_vencer.append(
                    {**fila, "expires_at": vigente.expires_at, "days_left": (vigente.expires_at - ahora).days}
                )
        else:
            ultima = (
                db.query(License)
                .filter(License.school_id == escuela.id, License.expires_at <= ahora)
                .order_by(License.expires_at.desc())
                .first()
            )
            if ultima is not None:
                vencidas.append(
                    {**fila, "expires_at": ultima.expires_at, "days_left": (ultima.expires_at - ahora).days}
                )
        # Un colegio recién creado no está inactivo: está empezando.
        if escuela.created_at <= ahora - timedelta(days=_DIAS):
            ultimo = movimiento.get(escuela.id)
            if ultimo is None or ultimo <= ahora - timedelta(days=_DIAS):
                quietos.append({**fila, "last_activity_at": ultimo})

    return {
        "pending_consents": parental_consent_service.list_pending_requests(db, limit=1)["total"],
        "licenses_expiring": sorted(por_vencer, key=lambda f: f["expires_at"]),
        "licenses_expired": sorted(vencidas, key=lambda f: f["expires_at"], reverse=True),
        "inactive_schools": quietos,
        "active_alerts": db.query(func.count(AdminAlert.id))
        .filter(AdminAlert.resolved_at.is_(None))
        .scalar()
        or 0,
        "unresolved_errors": db.query(func.count(ErrorLog.id))
        .filter(ErrorLog.resolved_at.is_(None), ErrorLog.created_at >= ahora - timedelta(days=_DIAS))
        .scalar()
        or 0,
    }


@router.get("/users/{user_id}/detail")
def detalle_de_usuario(
    user_id: UUID,
    db: DBSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _require_super_admin(current_user)
    u = db.query(User).filter(User.id == user_id).first()
    if not u:
        raise HTTPException(status_code=404, detail="No encontramos esa cuenta.")
    colegio = db.query(School).filter(School.id == u.school_id).first() if u.school_id else None

    plan = None
    if u.role == UserRole.STUDENT:
        vigente = plan_service.plan_vigente(db, u)
        propio = plan_service.plan_propio_vigente(db, u.id) if vigente.origen == "propio" else None
        plan = {
            "plan": vigente.plan,
            "origen": vigente.origen,
            "desde": propio.desde if propio else None,
            "hasta": vigente.hasta,
        }

    def _vinculos(mio, del_otro) -> List[dict]:
        return [
            {"id": otro.id, "name": otro.name, "email": otro.email, "relationship": v.relationship_type}
            for v, otro in db.query(ParentRelationship, User)
            .join(User, User.id == del_otro)
            .filter(mio == u.id, ParentRelationship.is_active.is_(True))
            .order_by(User.name)
            .all()
        ]

    filas = (
        db.query(AuditLog)
        .filter(or_(AuditLog.user_id == u.id, AuditLog.resource_id == str(u.id)))
        .order_by(AuditLog.created_at.desc())
        .limit(15)
        .all()
    )
    autores: Dict[Any, str] = {
        i: nombre or correo
        for i, nombre, correo in db.query(User.id, User.name, User.email)
        .filter(User.id.in_({f.user_id for f in filas if f.user_id}))
        .all()
    }
    return {
        "user": _to_admin_user(u, {colegio.id: colegio.name} if colegio else None),
        "plan": plan,
        "parents": _vinculos(ParentRelationship.student_user_id, ParentRelationship.parent_user_id),
        "children": _vinculos(ParentRelationship.parent_user_id, ParentRelationship.student_user_id),
        "recent": [
            {
                "action": f.action,
                "label": auditoria_legible.etiqueta(f.action),
                "created_at": f.created_at,
                "actor_name": autores.get(f.user_id),
            }
            for f in filas
        ],
    }
