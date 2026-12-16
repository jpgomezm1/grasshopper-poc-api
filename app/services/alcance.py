"""¿Esta persona está al alcance de quien pregunta? · una sola respuesta.

Cada router resolvía el id a su manera y `commercial.py` no preguntaba nada: con
el id de un estudiante de colegio que nunca pidió contacto, un comercial leía las
tareas de su psicóloga. Todo lo que reciba un id de persona pregunta aquí (o usa
la regla propia de su módulo, que es la misma).
"""
from __future__ import annotations

from typing import Iterable, Optional
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.orm import Session as DBSession

from app.db.models import User, UserRole


def al_alcance(db: DBSession, actor: User, persona: Optional[User]) -> bool:
    if persona is None:
        return False
    if actor.role == UserRole.SUPER_ADMIN:
        return True
    if persona.role != UserRole.STUDENT:
        return False
    if actor.role in (UserRole.PSYCHOLOGIST, UserRole.SCHOOL_ADMIN):
        return actor.school_id is not None and persona.school_id == actor.school_id
    if actor.role == UserRole.GH_ADVISOR:
        # Llegó directo, o es de colegio y pidió orientación (`clinical.py`).
        return persona.school_id is None or persona.gh_contact_requested_at is not None
    if actor.role == UserRole.GH_COMMERCIAL:
        from app.services import crm_service

        if crm_service.can_access_lead(actor=actor, target=persona, target_score=0):
            return True
        # Calcular el puntaje cuesta: solo para quien depende de él.
        puntaje = crm_service.get_lead_detail(db, persona, include_ai=False).score_breakdown.score
        return crm_service.can_access_lead(actor=actor, target=persona, target_score=puntaje)
    return False


def estudiantes_de(actor: User):
    """Los ids que alcanza psicología o asesoría, como subconsulta · la misma
    regla de `al_alcance`, para filtrar una lista completa en la base.

    Haber creado la sesión no da acceso: al cambiar de colegio, la psicóloga
    anterior deja de ver a la persona y también sus sesiones.
    """
    q = select(User.id).where(User.role == UserRole.STUDENT)
    if actor.role == UserRole.GH_ADVISOR:
        return q.where(or_(User.school_id.is_(None), User.gh_contact_requested_at.isnot(None)))
    # Sin colegio, la comparación con NULL no devuelve a nadie.
    return q.where(User.school_id.isnot(None), User.school_id == actor.school_id)


# Lo que queda de una tarea o un aviso sobre alguien que ya no puede ver: el
# texto original suele llevar su nombre y el motivo.
TEXTO_FUERA_DE_ALCANCE = "Sobre alguien que ya no está a tu cargo"


def visibles(db: DBSession, actor: User, personas: Iterable[User]) -> dict[UUID, User]:
    """Las que sí puede ver · para no poner el nombre de las demás en una lista."""
    return {p.id: p for p in personas if al_alcance(db, actor, p)}
