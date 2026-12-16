"""Invitation service · GH-S9.

Encapsulates token generation, lifetime, validation and accept flow.

Permission matrix (enforced by callers, summarized here):
    - school_admin: may invite role=student or psychologist (own school).
    - psychologist: may invite role=student only (own school).
    - super_admin: may invite for any school (mostly used for QA).
    - student / anon: forbidden.
"""
from __future__ import annotations

import secrets
from datetime import datetime, timedelta
from typing import Optional, Tuple
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy.orm import Session as DBSession

from app.db.models import (
    Invitation,
    InvitationStatus,
    Notification,
    ParentRelationship,
    School,
    StudentCohortAssignment,
    User,
    UserRole,
)


def _generate_token() -> str:
    return secrets.token_urlsafe(32)


def role_can_invite(actor_role: UserRole, target_role: str) -> bool:
    """Permission rule for who can invite whom."""
    if actor_role == UserRole.SUPER_ADMIN:
        return target_role in ("student", "psychologist", "school_admin")
    if actor_role == UserRole.SCHOOL_ADMIN:
        return target_role in ("student", "psychologist")
    if actor_role == UserRole.PSYCHOLOGIST:
        return target_role == "student"
    return False


def find_active_invitation(
    db: DBSession, school_id: UUID, email: str
) -> Optional[Invitation]:
    """Return the latest pending invite for (school, email) if any."""
    return (
        db.query(Invitation)
        .filter(
            Invitation.school_id == school_id,
            Invitation.email == email.lower(),
            Invitation.status == InvitationStatus.PENDING.value,
        )
        .order_by(Invitation.created_at.desc())
        .first()
    )


def create_invitation(
    db: DBSession,
    *,
    school: School,
    email: str,
    role: str,
    invited_by: User,
    expires_in_days: int = 14,
    student_user_id: Optional[UUID] = None,
    relationship: Optional[str] = None,
    cohort_id: Optional[UUID] = None,
) -> Invitation:
    """Create a new invitation. Caller MUST have validated permission."""
    email_norm = email.lower().strip()

    # avoid duplicate pendings
    if role == UserRole.PARENT.value:
        # Un acudiente tiene una invitación por hijo: reutilizar la del primero
        # le cambiaba el estudiante y el otro se quedaba sin vínculo.
        existing = (
            db.query(Invitation)
            .filter(
                Invitation.school_id == school.id,
                Invitation.email == email_norm,
                Invitation.role == role,
                Invitation.student_user_id == student_user_id,
                Invitation.status == InvitationStatus.PENDING.value,
            )
            .first()
        )
    else:
        existing = find_active_invitation(db, school.id, email_norm)
    if existing:
        # roll back to a fresh token so the email is still actionable
        existing.token = _generate_token()
        existing.expires_at = datetime.utcnow() + timedelta(days=expires_in_days)
        existing.role = role  # in case the role was upgraded
        existing.invited_by_user_id = invited_by.id
        existing.relationship = relationship or existing.relationship
        existing.cohort_id = cohort_id or existing.cohort_id
        existing.updated_at = datetime.utcnow()
        db.commit()
        db.refresh(existing)
        return existing

    inv = Invitation(
        school_id=school.id,
        email=email_norm,
        role=role,
        token=_generate_token(),
        status=InvitationStatus.PENDING.value,
        expires_at=datetime.utcnow() + timedelta(days=expires_in_days),
        invited_by_user_id=invited_by.id,
        student_user_id=student_user_id,
        relationship=relationship,
        cohort_id=cohort_id,
    )
    db.add(inv)
    db.commit()
    db.refresh(inv)
    return inv


def renovar(db: DBSession, inv: Invitation, *, expires_in_days: int = 14) -> Invitation:
    """Reenviar · enlace y fecha nuevos para una invitación pendiente o vencida.

    El enlace viejo deja de servir: si alguien lo reenvió a quien no era, al
    reenviar se corrige.
    """
    inv.token = _generate_token()
    inv.status = InvitationStatus.PENDING.value
    inv.expires_at = datetime.utcnow() + timedelta(days=expires_in_days)
    inv.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(inv)
    return inv


def vencer_pendientes(db: DBSession, school_id: UUID) -> int:
    """Pasa a `expired` las pendientes cuya fecha ya pasó.

    Solo cambiaban de estado al abrir el enlace, así que la lista del colegio
    mostraba como pendientes invitaciones que ya no servían.
    """
    n = (
        db.query(Invitation)
        .filter(
            Invitation.school_id == school_id,
            Invitation.status == InvitationStatus.PENDING.value,
            Invitation.expires_at <= datetime.utcnow(),
        )
        .update({"status": InvitationStatus.EXPIRED.value}, synchronize_session=False)
    )
    if n:
        db.commit()
    return int(n)


AVISO_DE_INVITACION = "parent.invitation"


def _avisos_de(db: DBSession, inv: Invitation, user_id: UUID) -> list:
    return [
        n
        for n in db.query(Notification)
        .filter(Notification.user_id == user_id, Notification.type == AVISO_DE_INVITACION)
        .all()
        if (n.data or {}).get("invitation_id") == str(inv.id)
    ]


def avisar_en_la_app(db: DBSession, inv: Invitation, school: School) -> bool:
    """Si el acudiente invitado ya tiene cuenta, le deja el enlace en su campana.

    Solo avisa: el vínculo nace cuando lo acepte con su sesión. Al reenviar, el
    enlace cambia y el aviso viejo se quita para no dejar dos, uno roto.
    """
    from app.services import notifications_service
    from app.services.correos_equipo import solo_primer_nombre

    if inv.role != UserRole.PARENT.value:
        return False
    persona = (
        db.query(User)
        .filter(User.email == inv.email, User.role == UserRole.PARENT, User.is_active.is_(True))
        .first()
    )
    if persona is None:
        return False
    for viejo in _avisos_de(db, inv, persona.id):
        db.delete(viejo)
    nombre = db.query(User.name).filter(User.id == inv.student_user_id).scalar()
    notifications_service.create_notification(
        db,
        user_id=persona.id,
        type=AVISO_DE_INVITACION,
        title=f"{school.name[:120]} te invita a seguir un proceso",
        body=(
            f"Te invita a seguir en Mentoring el proceso de {solo_primer_nombre(nombre)}. "
            "Ábrelo para aceptar. Si no es de tu familia, no lo aceptes."
        ),
        data={"invitation_id": str(inv.id), "navigate_to": f"/invite/{inv.token}"},
    )
    return True


def cerrar_avisos(db: DBSession, inv: Invitation, user: User) -> None:
    """Ya la aceptó: el aviso deja de contar como sin leer. No hace commit."""
    for n in _avisos_de(db, inv, user.id):
        n.read_at = n.read_at or datetime.utcnow()


def aplicar_al_aceptar(db: DBSession, inv: Invitation, user: User, *, todas: bool = True) -> None:
    """Lo que la invitación prometía además de la cuenta: el hijo o el grupo.

    Para un acudiente se cumplen de una vez TODAS sus invitaciones pendientes
    del mismo colegio (una por hijo): entrar con una y seguir viendo las otras
    sin aceptar no tendría sentido. No hace commit.

    `todas=False` es para quien ya tenía cuenta: cada invitación le llegó a su
    campana por separado, y aceptar la de su hijo no puede vincularlo con otro
    estudiante que el colegio le haya puesto por error.
    """
    if inv.role == UserRole.PARENT.value:
        suyas = (
            db.query(Invitation)
            .filter(
                Invitation.school_id == inv.school_id,
                Invitation.email == inv.email,
                Invitation.role == inv.role,
                Invitation.status == InvitationStatus.PENDING.value,
                Invitation.expires_at > datetime.utcnow(),
            )
            .all()
            if todas
            else []
        )
        for i in {x.id: x for x in [inv, *suyas]}.values():
            if i.student_user_id is None:
                continue
            estudiante = db.query(User).filter(User.id == i.student_user_id).first()
            # Pudo cambiar de colegio entre la invitación y hoy: no se vincula.
            if not estudiante or estudiante.school_id != i.school_id:
                continue
            ya = (
                db.query(ParentRelationship)
                .filter(
                    ParentRelationship.parent_user_id == user.id,
                    ParentRelationship.student_user_id == estudiante.id,
                )
                .first()
            )
            if ya is None:
                db.add(
                    ParentRelationship(
                        parent_user_id=user.id,
                        student_user_id=estudiante.id,
                        relationship_type=i.relationship or "guardian",
                    )
                )
            if i.id != inv.id:
                i.status = InvitationStatus.ACCEPTED.value
                i.accepted_at = datetime.utcnow()
                i.accepted_user_id = user.id
    elif inv.role == UserRole.STUDENT.value and inv.cohort_id is not None:
        ya = (
            db.query(StudentCohortAssignment.id)
            .filter(
                StudentCohortAssignment.student_user_id == user.id,
                StudentCohortAssignment.cohort_id == inv.cohort_id,
            )
            .first()
        )
        if ya is None:
            db.add(
                StudentCohortAssignment(
                    student_user_id=user.id,
                    cohort_id=inv.cohort_id,
                    assigned_by=inv.invited_by_user_id,
                )
            )


def revoke_invitation(db: DBSession, inv: Invitation) -> Invitation:
    if inv.status != InvitationStatus.PENDING.value:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Solo se pueden anular las invitaciones pendientes.",
        )
    inv.status = InvitationStatus.REVOKED.value
    inv.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(inv)
    return inv


def expire_if_due(db: DBSession, inv: Invitation) -> Invitation:
    """Mark as expired if the lifetime is over · returns the (possibly mutated) row."""
    if (
        inv.status == InvitationStatus.PENDING.value
        and inv.expires_at <= datetime.utcnow()
    ):
        inv.status = InvitationStatus.EXPIRED.value
        inv.updated_at = datetime.utcnow()
        db.commit()
        db.refresh(inv)
    return inv


def lookup_token(db: DBSession, token: str) -> Tuple[Invitation, str]:
    """Public-facing lookup. Returns (invitation, reason).

    reason ∈ {"ok", "not_found", "expired", "revoked", "accepted"}.
    """
    inv = db.query(Invitation).filter(Invitation.token == token).first()
    if not inv:
        return None, "not_found"  # type: ignore[return-value]
    if inv.status == InvitationStatus.REVOKED.value:
        return inv, "revoked"
    if inv.status == InvitationStatus.ACCEPTED.value:
        return inv, "accepted"
    if inv.expires_at <= datetime.utcnow():
        # late expire: persist
        inv.status = InvitationStatus.EXPIRED.value
        inv.updated_at = datetime.utcnow()
        db.commit()
        return inv, "expired"
    return inv, "ok"


def is_established_account(db: DBSession, email: str) -> bool:
    """Retorna True si ya existe un User activo con contraseña para el email dado.

    Usado por:
    - GET /invitations/{token}  → expone `requires_auth` en el response.
    - POST /invitations/{token}/accept → decide si retornar 401 vs 200 al intentar
      registrar con un email que ya tiene cuenta (F3.1 invitation takeover).

    Regla: True solo si el usuario existe AND is_active=True AND hashed_password no es NULL.
    Casos False:
    - Email inexistente en DB.
    - Usuario existe pero is_active=False (suspendido o soft-deleted).
    - Usuario existe con hashed_password=None (ghost row / SSO-only sin contraseña).
    """
    user = (
        db.query(User)
        .filter(
            User.email == email.lower(),
            User.is_active.is_(True),
            User.hashed_password.isnot(None),
        )
        .first()
    )
    return user is not None


def mark_accepted(db: DBSession, inv: Invitation, user: User) -> None:
    inv.status = InvitationStatus.ACCEPTED.value
    inv.accepted_at = datetime.utcnow()
    inv.accepted_user_id = user.id
    inv.updated_at = datetime.utcnow()
    db.commit()
