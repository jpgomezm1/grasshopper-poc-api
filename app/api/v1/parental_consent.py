"""Consentimiento parental para menores · M-006 (2026-06-04).

Routers:
  - router_me (auth · /me/parental-consent): el estudiante menor solicita el
    consentimiento (envía email al acudiente) y consulta su estado.
  - router_public (sin auth · /parental-consent/{token}): el acudiente abre el
    enlace recibido por email, lo revisa y firma (e-sign nativo).
  - router_admin (super_admin · /admin/parental-consent): S5-11 · el equipo ve
    las solicitudes sin firmar y las reenvía desde su panel.

Además expone la dependencia `require_parental_consent_if_minor` que protege
endpoints sensibles (tests vocacionales + journey) bloqueando a menores de 16
que aún no tienen consentimiento parental firmado.
"""
from __future__ import annotations

from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel
from sqlalchemy.orm import Session as DBSession

from app.api.v1.auth import get_current_user
from app.config import get_settings
from app.db.database import get_db
from app.db.models import User, UserRole
from app.services import consent_service, parental_consent_service
from app.services.audit_service import log_action
from app.services.parental_consent_service import ParentalConsentError

router_me = APIRouter(prefix="/me/parental-consent", tags=["StudentMe · Parental consent"])
router_public = APIRouter(prefix="/parental-consent", tags=["Parental consent (público)"])
router_admin = APIRouter(prefix="/admin/parental-consent", tags=["Admin · Parental consent"])


def _rate_limit_consent(request: Request) -> None:
    """M-006 · limita abuso: spam de email (request) y fuerza bruta del token."""
    from app.core.rate_limiter import rate_limit
    return rate_limit(get_settings().rate_limit_parental_consent)(request)


# ---------------------------------------------------------------------------
# Dependencia de gate (reutilizable)
# ---------------------------------------------------------------------------


def require_parental_consent_if_minor(
    current_user: User = Depends(get_current_user),
) -> User:
    """403 si el usuario es menor de 16 (edad conocida) sin consentimiento."""
    if parental_consent_service.needs_parental_consent(current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="minor_parental_consent_required",
        )
    return current_user


# ---------------------------------------------------------------------------
# Estudiante (auth)
# ---------------------------------------------------------------------------


class RequestConsentBody(BaseModel):
    # S5-11 · opcional: sin correo se REENVÍA al acudiente ya registrado. La
    # pantalla del estudiante solo conoce el correo enmascarado (s***@…), así que
    # para reenviar tenía que adivinarlo y escribirlo de nuevo.
    parent_email: Optional[str] = None


class SignBody(BaseModel):
    # SB-02 · casilla aparte y opcional. El body entero es opcional para que el
    # front anterior (que firmaba sin body) siga funcionando durante el deploy.
    acepta_datos_sensibles: bool = False


@router_me.get("/status", summary="M-006 · estado del consentimiento parental")
def get_status(current_user: User = Depends(get_current_user)):
    return parental_consent_service.consent_status(current_user)


@router_me.post(
    "/request",
    summary="M-006 · enviar enlace de firma al acudiente",
    dependencies=[Depends(_rate_limit_consent)],
)
def request_consent(
    body: RequestConsentBody,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: DBSession = Depends(get_db),
):
    if current_user.role != UserRole.STUDENT:
        raise HTTPException(status_code=403, detail="student-only endpoint")
    # SB-02 · con el parental ya firmado, se permite reenviar SÓLO si falta la
    # autorización de datos sensibles, que para un menor de 16 también la da el
    # acudiente (por el mismo enlace, en una casilla aparte).
    if current_user.consent_parental_at is not None and not consent_service.sensitive_consent_state(
        current_user
    )["needs_representative"]:
        raise HTTPException(status_code=400, detail="El consentimiento ya fue otorgado.")
    correo = (body.parent_email or "").strip() or current_user.parental_consent_parent_email
    if not correo:
        raise HTTPException(status_code=400, detail="Escribe el correo de tu acudiente.")
    try:
        # Reenviar genera un enlace nuevo y el anterior deja de servir: así no
        # quedan dos enlaces de firma vivos para el mismo menor.
        return parental_consent_service.request_consent(
            db, current_user, correo, request=request
        )
    except ParentalConsentError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


# ---------------------------------------------------------------------------
# Acudiente (público · token)
# ---------------------------------------------------------------------------


@router_public.get(
    "/{token}",
    summary="M-006 · datos del consentimiento (acudiente)",
    dependencies=[Depends(_rate_limit_consent)],
)
def public_lookup(token: str, db: DBSession = Depends(get_db)):
    try:
        return parental_consent_service.lookup(db, token)
    except ParentalConsentError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router_public.post(
    "/{token}/sign",
    summary="M-006 · firmar consentimiento (acudiente)",
    dependencies=[Depends(_rate_limit_consent)],
)
def public_sign(
    token: str,
    request: Request,
    body: Optional[SignBody] = None,
    db: DBSession = Depends(get_db),
):
    try:
        return parental_consent_service.sign(
            db,
            token,
            request=request,
            acepta_datos_sensibles=bool(body and body.acepta_datos_sensibles),
        )
    except ParentalConsentError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


# ---------------------------------------------------------------------------
# Equipo Mentoring (super_admin) · S5-11
# ---------------------------------------------------------------------------
#
# Solo super_admin, como el resto de /admin/*. gh_advisor y gh_commercial no
# entran: su visibilidad de estudiantes es parcial (B2C u opt-in, ver
# gh_team.py) y aquí hay menores de colegios que no se inscribieron a eso.


def _require_super_admin(current_user: User = Depends(get_current_user)) -> User:
    if current_user.role != UserRole.SUPER_ADMIN:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden · super_admin only",
        )
    return current_user


@router_admin.get("/pending", summary="S5-11 · solicitudes de consentimiento sin firmar")
def admin_list_pending(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    _admin: User = Depends(_require_super_admin),
    db: DBSession = Depends(get_db),
):
    return parental_consent_service.list_pending_requests(db, limit=limit, offset=offset)


@router_admin.post(
    "/{student_id}/resend",
    summary="S5-11 · reenviar el enlace de firma al acudiente registrado",
)
def admin_resend(
    student_id: UUID,
    request: Request,
    admin: User = Depends(_require_super_admin),
    db: DBSession = Depends(get_db),
):
    student = db.query(User).filter(User.id == student_id).first()
    if not student or student.role != UserRole.STUDENT:
        raise HTTPException(status_code=404, detail="Estudiante no encontrado.")
    if student.consent_parental_at is not None:
        raise HTTPException(status_code=409, detail="El consentimiento ya fue otorgado.")
    if not student.parental_consent_parent_email:
        raise HTTPException(status_code=400, detail="El estudiante no ha registrado un acudiente.")
    try:
        # La misma función que usa el estudiante: un token nuevo (el anterior
        # deja de servir) y el mismo correo. Una decisión, una función.
        result = parental_consent_service.request_consent(
            db, student, student.parental_consent_parent_email, request=request
        )
    except ParentalConsentError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    # Sin correos en el payload: el audit log se guarda un año y no necesita
    # el dato del acudiente para saber quién reenvió y si salió.
    log_action(
        db,
        user=admin,
        action=parental_consent_service.ADMIN_RESEND_ACTION,
        resource_type="user",
        resource_id=str(student.id),
        payload={"delivered": result["sent"], "provider": result["provider"]},
        request=request,
    )
    return result
