"""Habeas Data consent service · GH-S11.5-BE-07 · D-026.

Centralizes the rules around Ley 1581/2012 (Colombia) consent state and the
audit trail. All callers (auth flows · Bitrix sync · /me endpoints) MUST go
through this module instead of poking `User.consent_*` columns directly.

Public API:

    has_crm_consent(user)            -> tuple[bool, str | None]
        Returns (allowed, reason). When `allowed` is False, `reason` is one
        of: 'no_data_processing_consent' | 'no_crm_sync_consent' |
        'no_parental_consent'. Use as a gate before any third-party data
        share.

    is_minor(user)                   -> bool
        True if birthdate < 18 OR birthdate is None (default-deny).

    grant_consent(db, user, kind, *, request, policy_version)
        Sets the corresponding *_at column to now() and writes an audit row.

    revoke_consent(db, user, kind, *, request)
        Clears the corresponding *_at column and writes an audit row.

    log_data_export(db, user, *, request)
    log_data_deletion(db, user, *, request)
        Audit-only helpers for the data-rights endpoints.

    consent_state(user) -> dict
        Snapshot for API responses · serializable.

    CONSENT_EVENTS · whitelist of valid event strings (mirrored on the
    DB column `consent_audit_log.event`).
"""
from __future__ import annotations

import logging
from datetime import date, datetime
from typing import Any, Dict, Optional, Tuple

from fastapi import Request
from sqlalchemy.orm import Session as DBSession

from app.config import get_settings
from app.db.models import ConsentAuditLog, User

logger = logging.getLogger(__name__)


# Valid consent event names · used both by the audit_log writer and tests.
CONSENT_EVENTS = frozenset(
    {
        "data_processing.granted",
        "data_processing.revoked",
        "crm_sync.granted",
        "crm_sync.revoked",
        "parental.granted",
        "parental.revoked",
        # RM-1 · acompañamiento periódico. Se registra aparte del consentimiento
        # de datos porque es otra cosa: una persona puede aceptar que tratemos su
        # información y no querer que le escribamos.
        "communications.granted",
        "communications.revoked",
        # SB-02 · datos sensibles. `declined` existe aparte de `revoked`: decir
        # "no" sin haber dicho nunca "sí" también es una respuesta que se
        # documenta (y la que evita volver a preguntar en cada pantalla).
        "sensitive_data.granted",
        "sensitive_data.revoked",
        "sensitive_data.declined",
        "data_export",
        "data_deletion",
    }
)

# Cuatro tipos de consentimiento independientes.
CONSENT_KINDS = ("data_processing", "crm_sync", "parental", "communications")


# -----------------------------------------------------------------------------
# Helpers
# -----------------------------------------------------------------------------


def _client_ip(request: Optional[Request]) -> Optional[str]:
    """La IP del cliente · respeta X-Forwarded-For tomando la ÚLTIMA IP.

    X-5, Sprint 4: la primera la escribe el cliente, así que la evidencia del
    consentimiento (Ley 1581) se podía falsear. La última la agrega Heroku.
    """
    if request is None:
        return None
    xff = request.headers.get("x-forwarded-for")
    if xff:
        return xff.split(",")[-1].strip()[:50]
    if request.client and request.client.host:
        return request.client.host[:50]
    return None


def _client_ua(request: Optional[Request]) -> Optional[str]:
    if request is None:
        return None
    ua = request.headers.get("user-agent")
    if not ua:
        return None
    return ua[:500]


def is_minor(user: User) -> bool:
    """Computes minor (<18). When birthdate is None, default-deny → minor."""
    if user is None or user.birthdate is None:
        return True
    today = date.today()
    bd = user.birthdate
    age = today.year - bd.year - ((today.month, today.day) < (bd.month, bd.day))
    return age < 18


def has_crm_consent(user: User) -> Tuple[bool, Optional[str]]:
    """Gate for any third-party CRM data share.

    Order of checks (fail-fast):
      1. data_processing must be granted (covers all flows).
      2. crm_sync must be granted (explicit opt-in).
      3. If minor → parental must be granted.
    """
    if user is None:
        return False, "no_user"
    if user.consent_data_processing_at is None:
        return False, "no_data_processing_consent"
    if user.consent_crm_sync_at is None:
        return False, "no_crm_sync_consent"
    if is_minor(user) and user.consent_parental_at is None:
        return False, "no_parental_consent"
    return True, None


def can_send_communications(user: User) -> Tuple[bool, Optional[str]]:
    """RM-1 · ¿Se le puede mandar un mensaje de acompañamiento a esta persona?

    El pedido fue que el asistente contacte cada tanto ("¿cómo vas con tu
    proyecto? ¿tomaste el curso de inglés?"). Antes de escribir la primera línea
    del scheduler hay que poder responder esta pregunta, porque **una parte de
    los usuarios son menores de edad**.

    Orden de comprobaciones, fail-fast y por deny-by-default:

      1. Consentimiento de tratamiento de datos (cubre todo lo demás).
      2. Consentimiento explícito de comunicaciones — es independiente: alguien
         puede aceptar que tratemos sus datos y no querer que le escribamos.
      3. Si es menor, además el consentimiento parental. Y `is_minor` devuelve
         True cuando no hay fecha de nacimiento, así que ante la duda **no se
         manda nada**.

    Devuelve `(puede, motivo_si_no)`. El motivo sirve para explicarlo en logs y
    en el panel, sin tener que adivinar por qué alguien no recibió su mensaje.
    """
    if user is None:
        return False, "no_user"
    if user.consent_data_processing_at is None:
        return False, "no_data_processing_consent"
    if user.consent_communications_at is None:
        return False, "no_communications_consent"
    if is_minor(user) and user.consent_parental_at is None:
        return False, "no_parental_consent"
    return True, None


def consent_state(user: User) -> Dict[str, Any]:
    """Serializable snapshot · used by /me/consents and /me/data."""
    settings = get_settings()
    return {
        "data_processing": {
            "granted": user.consent_data_processing_at is not None,
            "granted_at": (
                user.consent_data_processing_at.isoformat()
                if user.consent_data_processing_at
                else None
            ),
            "version_accepted": user.consent_data_processing_version,
        },
        "crm_sync": {
            "granted": user.consent_crm_sync_at is not None,
            "granted_at": (
                user.consent_crm_sync_at.isoformat()
                if user.consent_crm_sync_at
                else None
            ),
        },
        "parental": {
            "granted": user.consent_parental_at is not None,
            "granted_at": (
                user.consent_parental_at.isoformat()
                if user.consent_parental_at
                else None
            ),
            "required": is_minor(user),
        },
        # RM-1 · acompañamiento periódico. Aparece aquí para que la persona lo
        # vea y lo pueda revocar en la misma pantalla que el resto.
        "communications": {
            "granted": user.consent_communications_at is not None,
            "granted_at": (
                user.consent_communications_at.isoformat()
                if user.consent_communications_at
                else None
            ),
        },
        # SB-02 · la autorización de datos sensibles, con su propio estado.
        "sensitive_data": sensitive_consent_state(user),
        "policy_version_current": settings.privacy_policy_version,
        "needs_re_acceptance": (
            user.consent_data_processing_version is not None
            and user.consent_data_processing_version
            != settings.privacy_policy_version
        ),
    }


# -----------------------------------------------------------------------------
# Audit log writer
# -----------------------------------------------------------------------------


def _audit(
    db: DBSession,
    user: Optional[User],
    event: str,
    *,
    request: Optional[Request] = None,
    policy_version: Optional[str] = None,
    granted_by: Optional[str] = None,
) -> ConsentAuditLog:
    if event not in CONSENT_EVENTS:
        raise ValueError(f"unknown consent event: {event!r}")
    row = ConsentAuditLog(
        user_id=user.id if user is not None else None,
        event=event,
        ip=_client_ip(request),
        user_agent=_client_ua(request),
        policy_version=policy_version,
        granted_by=granted_by,
    )
    db.add(row)
    db.flush()
    return row


# -----------------------------------------------------------------------------
# State mutations
# -----------------------------------------------------------------------------


def grant_consent(
    db: DBSession,
    user: User,
    kind: str,
    *,
    request: Optional[Request] = None,
    policy_version: Optional[str] = None,
) -> ConsentAuditLog:
    """Grant a consent of the given kind. Writes column + audit row.

    For `data_processing`, also stamps the policy version that was
    accepted (caller passes `policy_version` or we read settings).
    """
    if kind not in CONSENT_KINDS:
        raise ValueError(f"unknown consent kind: {kind!r}")
    now = datetime.utcnow()
    settings = get_settings()
    if kind == "data_processing":
        user.consent_data_processing_at = now
        user.consent_data_processing_version = (
            policy_version or settings.privacy_policy_version
        )
    elif kind == "crm_sync":
        user.consent_crm_sync_at = now
    elif kind == "parental":
        user.consent_parental_at = now
    elif kind == "communications":
        user.consent_communications_at = now
    return _audit(
        db,
        user,
        event=f"{kind}.granted",
        request=request,
        policy_version=user.consent_data_processing_version
        or settings.privacy_policy_version,
    )


def revoke_consent(
    db: DBSession,
    user: User,
    kind: str,
    *,
    request: Optional[Request] = None,
) -> ConsentAuditLog:
    """Revoke a consent of the given kind. Clears column + audit row."""
    if kind not in CONSENT_KINDS:
        raise ValueError(f"unknown consent kind: {kind!r}")
    if kind == "data_processing":
        user.consent_data_processing_at = None
        # Keep version for record · so audit shows what was last accepted.
    elif kind == "crm_sync":
        user.consent_crm_sync_at = None
    elif kind == "parental":
        user.consent_parental_at = None
    elif kind == "communications":
        user.consent_communications_at = None
    return _audit(
        db,
        user,
        event=f"{kind}.revoked",
        request=request,
        policy_version=user.consent_data_processing_version,
    )


# -----------------------------------------------------------------------------
# SB-02 · datos sensibles
# -----------------------------------------------------------------------------
#
# Va con funciones propias y NO como un `kind` más de grant_consent/revoke_consent
# por dos razones: (1) aquí importa QUIÉN la dio —para un menor de 16 sólo vale
# la del acudiente— y (2) no debe poder otorgarse desde el POST /me/consents
# genérico, que no sabe de edades.

SENSITIVE_BY_TITULAR = "titular"
SENSITIVE_BY_REPRESENTANTE = "representante"


def _sensitive_needs_representative(user: User) -> bool:
    """¿La autorización la tiene que dar el acudiente?

    Mismo umbral que el resto de la plataforma (menor de 16 con edad CONOCIDA,
    `parental_consent_service.is_minor_under_threshold`). Import local porque
    parental_consent_service importa este módulo.
    """
    from app.services.parental_consent_service import is_minor_under_threshold

    return is_minor_under_threshold(user)


def has_sensitive_data_consent(user: User) -> Tuple[bool, Optional[str]]:
    """Candado de la ficha clínica: ¿se pueden escribir o procesar sus datos sensibles?

    Deny-by-default, como los otros candados de este módulo. Un menor de 16 que
    marcó la casilla él mismo no cuenta: el Decreto 1377 art. 12 pide la del
    representante. Si la persona cumple 16 después, su propia autorización vale
    desde ese día sin que tenga que repetirla.
    """
    if user is None:
        return False, "no_user"
    # getattr: este candado se consulta también desde flujos (el reenvío al
    # acudiente) que en los tests usan objetos falsos sin estas columnas; si falta
    # el dato, se niega, que es el lado seguro.
    if getattr(user, "consent_sensitive_data_at", None) is None:
        return False, "no_sensitive_data_consent"
    if (
        _sensitive_needs_representative(user)
        and getattr(user, "consent_sensitive_data_by", None) != SENSITIVE_BY_REPRESENTANTE
    ):
        return False, "needs_representative"
    return True, None


def sensitive_consent_state(user: User) -> Dict[str, Any]:
    from app.data.sensitive_data_consent import SENSITIVE_CONSENT_VERSION

    vigente, motivo = has_sensitive_data_consent(user)
    version = getattr(user, "consent_sensitive_data_version", None)
    otorgada = getattr(user, "consent_sensitive_data_at", None)
    rechazada = getattr(user, "consent_sensitive_data_declined_at", None)
    return {
        "granted": vigente,
        "granted_at": otorgada.isoformat() if otorgada else None,
        "granted_by": getattr(user, "consent_sensitive_data_by", None),
        "version_accepted": version,
        "version_current": SENSITIVE_CONSENT_VERSION,
        "declined_at": rechazada.isoformat() if rechazada else None,
        # La pantalla del estudiante decide con esto si muestra la casilla o el
        # botón de "pídele a tu acudiente".
        "needs_representative": _sensitive_needs_representative(user)
        and not vigente,
        "reason": motivo,
        # Aceptó un texto anterior: sigue autorizado (la autorización no caduca
        # sola), pero conviene mostrarle el texto nuevo.
        "needs_re_acceptance": vigente
        and version is not None
        and version != SENSITIVE_CONSENT_VERSION,
    }


def grant_sensitive_consent(
    db: DBSession,
    user: User,
    *,
    by: str,
    request: Optional[Request] = None,
) -> ConsentAuditLog:
    """Otorga la autorización de datos sensibles y deja la fila de auditoría.

    La versión NO la manda el cliente: se sella la vigente en el servidor, que
    es el texto que el servidor le sirvió. Así no se puede registrar como
    aceptado un texto que nadie mostró.
    """
    from app.data.sensitive_data_consent import SENSITIVE_CONSENT_VERSION

    if by not in (SENSITIVE_BY_TITULAR, SENSITIVE_BY_REPRESENTANTE):
        raise ValueError(f"unknown sensitive consent actor: {by!r}")
    user.consent_sensitive_data_at = datetime.utcnow()
    user.consent_sensitive_data_version = SENSITIVE_CONSENT_VERSION
    user.consent_sensitive_data_by = by
    user.consent_sensitive_data_declined_at = None
    return _audit(
        db,
        user,
        event="sensitive_data.granted",
        request=request,
        policy_version=SENSITIVE_CONSENT_VERSION,
        granted_by=by,
    )


def refuse_sensitive_consent(
    db: DBSession,
    user: User,
    *,
    by: str = SENSITIVE_BY_TITULAR,
    request: Optional[Request] = None,
) -> ConsentAuditLog:
    """La persona dice que no: revoca si había autorización; si no, la rechaza.

    Retirar es un derecho (Ley 1581 art. 8.e): se hace con un clic y sin
    motivo. La versión que había aceptado se conserva, como en data_processing,
    para que la auditoría muestre qué texto fue el último aceptado.
    """
    from app.data.sensitive_data_consent import SENSITIVE_CONSENT_VERSION

    habia = user.consent_sensitive_data_at is not None
    user.consent_sensitive_data_at = None
    user.consent_sensitive_data_by = None
    user.consent_sensitive_data_declined_at = datetime.utcnow()
    return _audit(
        db,
        user,
        event="sensitive_data.revoked" if habia else "sensitive_data.declined",
        request=request,
        policy_version=user.consent_sensitive_data_version or SENSITIVE_CONSENT_VERSION,
        granted_by=by,
    )


def log_data_export(
    db: DBSession,
    user: User,
    *,
    request: Optional[Request] = None,
) -> ConsentAuditLog:
    """Audit row when a titular invokes GET /me/data."""
    return _audit(
        db,
        user,
        event="data_export",
        request=request,
        policy_version=user.consent_data_processing_version,
    )


def log_data_deletion(
    db: DBSession,
    user: User,
    *,
    request: Optional[Request] = None,
) -> ConsentAuditLog:
    """Audit row when a titular invokes DELETE /me/data."""
    return _audit(
        db,
        user,
        event="data_deletion",
        request=request,
        policy_version=user.consent_data_processing_version,
    )
