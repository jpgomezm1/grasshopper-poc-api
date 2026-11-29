"""Consentimiento parental para menores · M-006 (2026-06-04).

E-sign nativo: un estudiante menor de 16 indica el email de su acudiente; se
genera un token de un solo uso (con expiración) que se envía por email como
enlace de firma. El acudiente abre el enlace, lee el texto legal y firma →
se otorga `parental` vía `consent_service.grant_consent` (+ audit).

Decisiones:
- Umbral = 16 (constante `MINOR_AGE_THRESHOLD`). Distinto de `consent_service.
  is_minor` (que es <18 y default-deny para el gate de CRM).
- **Solo se bloquea si la fecha de nacimiento es CONOCIDA y la edad < 16.** Si
  `birthdate` es NULL no se bloquea (no romper a usuarios sin fecha cargada).
"""
from __future__ import annotations

import logging
import secrets
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, Optional

from fastapi import Request
from sqlalchemy.orm import Session as DBSession

from app.config import get_settings
from app.data.parental_consent import (
    CONSENT_TEXT,
    CONSENT_TOKEN_TTL_HOURS,
    CONSENT_VERSION,
    MINOR_AGE_THRESHOLD,
)
from app.db.models import User
from app.services import consent_service, email_service

logger = logging.getLogger(__name__)


class ParentalConsentError(RuntimeError):
    """Errores de validación del flujo de consentimiento (token inválido, etc.)."""


# ---------------------------------------------------------------------------
# Predicados de edad / requerimiento
# ---------------------------------------------------------------------------


def age_of(user: User) -> Optional[int]:
    bd = getattr(user, "birthdate", None)
    if not bd:
        return None
    today = datetime.now(timezone.utc).date()  # UTC, consistente con el resto del flujo
    return today.year - bd.year - ((today.month, today.day) < (bd.month, bd.day))


def is_minor_under_threshold(user: User) -> bool:
    """True solo si la edad es CONOCIDA y < umbral. NULL → False (no bloquea)."""
    age = age_of(user)
    return age is not None and age < MINOR_AGE_THRESHOLD


def needs_parental_consent(user: User) -> bool:
    """¿Debe bloquearse a este usuario hasta tener consentimiento parental?"""
    if user is None:
        return False
    return is_minor_under_threshold(user) and user.consent_parental_at is None


def _mask_email(email: Optional[str]) -> Optional[str]:
    if not email or "@" not in email:
        return email
    local, _, domain = email.partition("@")
    head = local[0] if local else ""
    return f"{head}***@{domain}"


def consent_status(user: User) -> Dict[str, Any]:
    """Estado para el estudiante (FE): si requiere, si ya tiene, si está pendiente."""
    pending = bool(
        user.parental_consent_token
        and user.parental_consent_token_expires
        and user.parental_consent_token_expires > datetime.utcnow()
    )
    return {
        "required": is_minor_under_threshold(user),
        "granted": user.consent_parental_at is not None,
        "pending": pending and user.consent_parental_at is None,
        "parent_email_masked": _mask_email(user.parental_consent_parent_email),
        "expires_at": (
            user.parental_consent_token_expires.isoformat()
            if pending
            else None
        ),
    }


# ---------------------------------------------------------------------------
# Flujo de firma
# ---------------------------------------------------------------------------


def request_consent(
    db: DBSession,
    student: User,
    parent_email: str,
    *,
    request: Optional[Request] = None,
) -> Dict[str, Any]:
    """Genera token de un solo uso y envía el enlace de firma al acudiente."""
    parent_email = (parent_email or "").strip().lower()
    if "@" not in parent_email or "." not in parent_email:
        raise ParentalConsentError("Email del acudiente inválido.")

    token = secrets.token_urlsafe(32)
    student.parental_consent_token = token
    student.parental_consent_token_expires = datetime.utcnow() + timedelta(
        hours=CONSENT_TOKEN_TTL_HOURS
    )
    student.parental_consent_parent_email = parent_email
    db.commit()

    base = get_settings().frontend_base_url.rstrip("/")
    link = f"{base}/consentimiento-parental/{token}"
    student_name = student.name or "tu hijo/a"
    subject = "Mentoring · Autorización para un menor"
    # SB-02 · si el uso de la plataforma ya está firmado, lo único que se pide
    # es la autorización de datos sensibles; decirlo evita que el acudiente
    # crea que le están pidiendo firmar dos veces lo mismo.
    if student.consent_parental_at is not None:
        que_pide = (
            "autorizar, si lo deseas, el tratamiento de sus datos sensibles "
            "(su ficha de orientación y la lectura clínica de sus tests)"
        )
    else:
        que_pide = (
            "autorizar su uso de la plataforma Mentoring (tests de orientación "
            "vocacional y acompañamiento)"
        )
    html_body = (
        f"<p>Hola,</p>"
        f"<p>{student_name} te pidió {que_pide}.</p>"
        f"<p>Para revisar y firmar el consentimiento, abre este enlace "
        f"(válido por {CONSENT_TOKEN_TTL_HOURS} horas):</p>"
        f'<p><a href="{link}">{link}</a></p>'
        f"<p>Si no reconoces esta solicitud, puedes ignorar este correo.</p>"
    )
    result = email_service.send_email(
        to=parent_email,
        subject=subject,
        html_body=html_body,
        text_body=f"{student_name} te pidió autorizar Mentoring. Firma aquí: {link}",
    )
    logger.info(
        "parental consent requested student=%s provider=%s delivered=%s",
        student.id,
        result.provider,
        result.delivered,
    )
    return {
        "sent": result.delivered,
        "provider": result.provider,
        "parent_email_masked": _mask_email(parent_email),
        "expires_at": student.parental_consent_token_expires.isoformat(),
    }


# ---------------------------------------------------------------------------
# Vista del equipo (super_admin) · S5-11
# ---------------------------------------------------------------------------

# Acción del audit log con la que el equipo deja rastro de cada reenvío. Vive
# aquí (y no en el router) porque el listado también la lee para contar los
# reenvíos: así escritura y lectura no pueden divergir.
ADMIN_RESEND_ACTION = "parental_consent.admin_resend"


def _fecha_umbral_menor(hoy: date) -> date:
    """Nacidos DESPUÉS de esta fecha tienen menos de `MINOR_AGE_THRESHOLD` años.

    Es el mismo corte que `age_of`, pero expresado como fecha para poder filtrar
    en SQL y paginar sin traer a todos los estudiantes a memoria.
    """
    try:
        return hoy.replace(year=hoy.year - MINOR_AGE_THRESHOLD)
    except ValueError:  # 29 de febrero en un año destino no bisiesto
        return hoy.replace(year=hoy.year - MINOR_AGE_THRESHOLD, day=28)


def list_pending_requests(
    db: DBSession, *, limit: int = 50, offset: int = 0
) -> Dict[str, Any]:
    """Solicitudes de consentimiento sin firmar, para el panel del equipo.

    "Pendiente" = el menor sigue bloqueado (edad conocida < umbral, sin firma) y
    ya pidió la autorización (hay correo de acudiente). Los que nunca la
    pidieron no salen: no hay a quién reenviarle nada.

    Datos de menores: solo lo necesario para dar soporte (nombre, correo del
    estudiante para ubicarlo, correo del acudiente completo para detectar un
    error de digitación, fechas). Nada del journey ni nada clínico.
    """
    from app.db.models import AuditLog, UserRole  # import local: evita ciclos

    ahora = datetime.utcnow()
    umbral = _fecha_umbral_menor(datetime.now(timezone.utc).date())
    base = db.query(User).filter(
        User.role == UserRole.STUDENT,
        User.consent_parental_at.is_(None),
        User.parental_consent_parent_email.isnot(None),
        User.birthdate.isnot(None),
        User.birthdate > umbral,
    )
    total = base.count()
    # Los vencidos (expira más antiguo) primero: son los que llevan más tiempo
    # bloqueados y donde un reenvío del equipo hace más falta.
    filas = (
        base.order_by(User.parental_consent_token_expires.asc())
        .offset(offset)
        .limit(limit)
        .all()
    )

    # El modelo no guarda cuántas veces reenvió el estudiante; lo que sí queda
    # es cada reenvío del equipo en el audit log. Se cuenta solo eso, y la
    # pantalla lo dice así, para no inventar un dato que no existe.
    ids = [str(u.id) for u in filas]
    reenvios: Dict[str, int] = {}
    if ids:
        from sqlalchemy import func

        for resource_id, n in (
            db.query(AuditLog.resource_id, func.count(AuditLog.id))
            .filter(
                AuditLog.action == ADMIN_RESEND_ACTION,
                AuditLog.resource_id.in_(ids),
            )
            .group_by(AuditLog.resource_id)
            .all()
        ):
            reenvios[resource_id] = n

    items = []
    for u in filas:
        expira = u.parental_consent_token_expires
        # La fecha de la última solicitud no se guarda aparte: el enlace dura
        # exactamente CONSENT_TOKEN_TTL_HOURS desde que se pide, así que se
        # deduce del vencimiento sin migrar nada.
        pedida = expira - timedelta(hours=CONSENT_TOKEN_TTL_HOURS) if expira else None
        items.append(
            {
                "student_id": str(u.id),
                "student_name": u.name,
                "student_email": u.email,
                "parent_email": u.parental_consent_parent_email,
                "requested_at": pedida.isoformat() if pedida else None,
                "expires_at": expira.isoformat() if expira else None,
                "expired": not expira or expira <= ahora,
                "team_resend_count": reenvios.get(str(u.id), 0),
            }
        )
    return {"items": items, "total": total, "limit": limit, "offset": offset}


def _student_by_token(db: DBSession, token: str) -> Optional[User]:
    if not token:
        return None
    return (
        db.query(User)
        .filter(User.parental_consent_token == token)
        .first()
    )


def lookup(db: DBSession, token: str) -> Dict[str, Any]:
    """Datos para la pantalla del acudiente (sin auth). Lanza si token inválido."""
    student = _student_by_token(db, token)
    if not student:
        raise ParentalConsentError("Enlace inválido o ya utilizado.")
    expired = (
        not student.parental_consent_token_expires
        or student.parental_consent_token_expires <= datetime.utcnow()
    )
    # Privacidad: con un enlace EXPIRADO no revelamos el nombre del menor ni el
    # email del acudiente (un token vencido no debe seguir filtrando PII).
    if expired:
        return {
            "student_name": None,
            "parent_email_masked": None,
            "consent_text": CONSENT_TEXT,
            "version": CONSENT_VERSION,
            "expired": True,
            "already_signed": False,
        }
    from app.data.sensitive_data_consent import as_payload as _texto_sensibles

    return {
        "student_name": student.name or "el/la estudiante",
        "parent_email_masked": _mask_email(student.parental_consent_parent_email),
        "consent_text": CONSENT_TEXT,
        "version": CONSENT_VERSION,
        "expired": False,
        "already_signed": student.consent_parental_at is not None,
        # SB-02 · la autorización de datos sensibles va en la misma página pero
        # como casilla APARTE y opcional: firmar el uso de la plataforma no
        # puede arrastrar el permiso sobre datos de salud.
        "sensitive_consent": _texto_sensibles(),
        "sensitive_already_granted": consent_service.has_sensitive_data_consent(student)[0],
    }


def sign(
    db: DBSession,
    token: str,
    *,
    request: Optional[Request] = None,
    acepta_datos_sensibles: bool = False,
) -> Dict[str, Any]:
    """El acudiente firma → otorga consentimiento parental + audit. Token de un solo uso.

    SB-02 · `acepta_datos_sensibles` es la segunda casilla, opcional y sin
    marcar. Si viene en True se registra como dada por el representante, que es
    la única que vale para un menor de 16. Si el parental ya estaba firmado (el
    estudiante reenvió el enlace sólo para esto) no se vuelve a registrar: la
    auditoría tendría dos "firmas" del mismo acto.
    """
    student = _student_by_token(db, token)
    if not student:
        raise ParentalConsentError("Enlace inválido o ya utilizado.")
    if (
        not student.parental_consent_token_expires
        or student.parental_consent_token_expires <= datetime.utcnow()
    ):
        raise ParentalConsentError("El enlace expiró. Pide uno nuevo.")

    if student.consent_parental_at is None:
        consent_service.grant_consent(
            db, student, "parental", request=request, policy_version=CONSENT_VERSION
        )
    if acepta_datos_sensibles:
        consent_service.grant_sensitive_consent(
            db,
            student,
            by=consent_service.SENSITIVE_BY_REPRESENTANTE,
            request=request,
        )
    # Consumir el token (un solo uso).
    student.parental_consent_token = None
    student.parental_consent_token_expires = None
    db.commit()
    logger.info("parental consent signed student=%s", student.id)
    return {
        "signed": True,
        "student_name": student.name or "el/la estudiante",
        "sensitive_granted": bool(acepta_datos_sensibles),
    }
