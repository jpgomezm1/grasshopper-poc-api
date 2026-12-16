"""A quién le llega un mensaje del colegio · una sola respuesta para todos.

Antes cada lado contaba distinto: al escribirle a un grupo se contaban y se
avisaban TODAS las familias del colegio, y en su bandeja cada acudiente veía
todos los mensajes, aunque fueran para otro grupo. El conteo previo, el envío,
la bandeja y el porcentaje de lectura salen de aquí.

Un mensaje va a todo el colegio, a un grupo (`cohort_id`) o a un grado
(`grade`), nunca a las dos cosas.
"""
from __future__ import annotations

from typing import Dict, List, Optional, Sequence
from uuid import UUID

from sqlalchemy import func
from sqlalchemy.orm import Session as DBSession

from app.db.models import (
    ParentRelationship,
    SchoolMassMessage,
    SchoolMassMessageRead,
    StudentCohortAssignment,
    User,
    UserRole,
)


def ids_de_estudiantes(
    db: DBSession, school_id: UUID, *, cohort_id: Optional[UUID] = None, grade: Optional[int] = None
) -> List[UUID]:
    q = db.query(User.id).filter(
        User.school_id == school_id, User.role == UserRole.STUDENT, User.is_active.is_(True)
    )
    if cohort_id is not None:
        q = q.join(
            StudentCohortAssignment, StudentCohortAssignment.student_user_id == User.id
        ).filter(StudentCohortAssignment.cohort_id == cohort_id)
    if grade is not None:
        q = q.filter(User.grade == grade)
    return [i for (i,) in q.distinct().all()]


def ids_de_familias(
    db: DBSession, school_id: UUID, *, cohort_id: Optional[UUID] = None, grade: Optional[int] = None
) -> List[UUID]:
    """Acudientes con vínculo vigente y cuenta activa. Dos hijos = una sola vez."""
    hijos = ids_de_estudiantes(db, school_id, cohort_id=cohort_id, grade=grade)
    if not hijos:
        return []
    return [
        i
        for (i,) in db.query(ParentRelationship.parent_user_id)
        .join(User, User.id == ParentRelationship.parent_user_id)
        .filter(
            ParentRelationship.student_user_id.in_(hijos),
            ParentRelationship.is_active.is_(True),
            User.is_active.is_(True),
        )
        .distinct()
        .all()
    ]


def hijos_a_los_que_va(
    db: DBSession, parent_user_id: UUID, mensajes: Sequence[SchoolMassMessage]
) -> Dict[UUID, List[str]]:
    """{mensaje: nombres de sus hijos a los que aplica}. El que no está, no es para ella."""
    hijos = (
        db.query(User)
        .join(ParentRelationship, ParentRelationship.student_user_id == User.id)
        .filter(
            ParentRelationship.parent_user_id == parent_user_id,
            ParentRelationship.is_active.is_(True),
            User.school_id.isnot(None),
        )
        .all()
    )
    if not hijos:
        return {}
    grupos: Dict[UUID, set] = {}
    for estudiante, grupo in (
        db.query(StudentCohortAssignment.student_user_id, StudentCohortAssignment.cohort_id)
        .filter(StudentCohortAssignment.student_user_id.in_([h.id for h in hijos]))
        .all()
    ):
        grupos.setdefault(estudiante, set()).add(grupo)

    salida: Dict[UUID, List[str]] = {}
    for m in mensajes:
        if m.audience not in ("parents", "both"):
            continue
        tocados = [
            h
            for h in hijos
            if h.school_id == m.school_id
            and (m.cohort_id is None or m.cohort_id in grupos.get(h.id, set()))
            and (m.grade is None or m.grade == h.grade)
        ]
        if tocados:
            salida[m.id] = [h.name or "" for h in tocados]
    return salida


def lecturas(db: DBSession, ids: Sequence[UUID]) -> Dict[UUID, int]:
    if not ids:
        return {}
    return dict(
        db.query(SchoolMassMessageRead.message_id, func.count(SchoolMassMessageRead.id))
        .filter(SchoolMassMessageRead.message_id.in_(list(ids)))
        .group_by(SchoolMassMessageRead.message_id)
        .all()
    )
