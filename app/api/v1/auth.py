"""Authentication endpoints."""
from __future__ import annotations

import secrets
import logging
from datetime import datetime, timedelta
from typing import List, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy.orm import Session as DBSession
from pydantic import BaseModel, EmailStr, Field
import bcrypt
from jose import JWTError, jwt

from app.config import get_settings
from app.core.rate_limiter import limiter
from app.core.url_safety import build_safe_url
from app.db.database import get_db
from app.db.models import User, OnboardingStatus, Session, UserRole, School
from app.schemas.school import SchoolSummary
from app.services.journey_service import seed_session_from_onboarding

router = APIRouter(prefix="/auth", tags=["Authentication"])
security = HTTPBearer()
settings = get_settings()


def _rate_limit_login(request: Request) -> None:
    """GH-S11-INFRA-04 · per-IP rate limit for /auth/login."""
    from app.core.rate_limiter import rate_limit
    s = get_settings()
    return rate_limit(s.rate_limit_login)(request)


def _rate_limit_register(request: Request) -> None:
    """GH-S11-INFRA-04 · per-IP rate limit for /auth/register*."""
    from app.core.rate_limiter import rate_limit
    s = get_settings()
    return rate_limit(s.rate_limit_register)(request)


# Pydantic schemas
class LoginRequest(BaseModel):
    email: EmailStr
    password: str


class RegisterRequest(BaseModel):
    email: EmailStr
    password: str
    name: Optional[str] = None
    # Dos consentimientos DISTINTOS, y la diferencia es legal, no de forma:
    #
    # `acepta_tratamiento_datos` es la autorizacion de tratamiento de datos
    # personales (Ley 1581/2012). Sin ella no se pueden procesar los datos, asi
    # que bloquea el registro. Antes se tomaba de forma IMPLICITA ("al crear tu
    # cuenta aceptas..."), que es la forma mas debil justo del consentimiento
    # que mas importa — y aqui una parte de los usuarios son menores.
    #
    # `acepta_comunicaciones` es marketing y es OPCIONAL. Obligarla para poder
    # entrar invalidaria el consentimiento, que tiene que ser libre. Por eso su
    # default pasa de True a False: una casilla premarcada tampoco vale.
    acepta_tratamiento_datos: bool = False
    acepta_comunicaciones: bool = False


class RegisterStudentRequest(BaseModel):
    """Public student registration · GH-S2-BE-04.

    Always creates a user with role=student and school_id=None. School
    membership is granted later by a school_admin via invitation flow.
    """
    email: EmailStr
    password: str
    name: Optional[str] = None
    # Ver el bloque de RegisterRequest · tratamiento obligatorio, marketing opcional.
    acepta_tratamiento_datos: bool = False
    acepta_comunicaciones: bool = False


class RegisterSchoolUserRequest(BaseModel):
    """Super-admin-only · creates a psychologist or school_admin attached
    to an existing school. GH-S2-BE-05.
    """
    email: EmailStr
    password: str
    name: Optional[str] = None
    role: UserRole = Field(..., description="Must be psychologist or school_admin")
    school_id: UUID


class UserResponse(BaseModel):
    id: UUID
    email: str
    name: Optional[str]
    role: UserRole = UserRole.STUDENT
    school: Optional[SchoolSummary] = None
    onboarding_status: OnboardingStatus
    english_test_completed: bool = False
    english_cefr_level: Optional[str] = None
    created_at: datetime
    # M-006 · True si es menor de 16 (edad conocida) sin consentimiento parental.
    requires_parental_consent: bool = False
    # Cimientos (migración 067) · el frontend ya los declaraba como TODO en
    # `journey-compass/src/lib/api.ts` (`User.grade` et al.) a la espera de que
    # `/auth/me` los sirviera. `from_attributes=True` los toma directo de las
    # columnas homónimas del modelo — no hace falta más cableado que declararlos
    # aquí.
    grade: Optional[int] = None
    school_reported_last_grade: Optional[int] = None
    school_reported_accreditation: Optional[str] = None
    # Auditoría 2026-11-02 (E11-4): si ya vio el recorrido de bienvenida. Antes
    # vivía solo en el navegador y le volvía a salir en cada equipo.
    tour_visto: bool = False
    # S5-21 · las carreras que Hopper le sugirió en el onboarding · el inicio
    # las muestra como "Tu primera idea de carreras".
    carreras_sugeridas: List[str] = []

    model_config = {
        "from_attributes": True,
    }


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserResponse


class OnboardingUpdateRequest(BaseModel):
    answers: dict
    status: Optional[OnboardingStatus] = None


class OnboardingResponse(BaseModel):
    status: OnboardingStatus
    answers: dict


class ForgotPasswordRequest(BaseModel):
    email: EmailStr
    method: str = "email"  # "email" or "phone"


class ForgotPasswordResponse(BaseModel):
    message: str
    # POC only: return reset link directly (in production, only send via email/SMS)
    reset_link: Optional[str] = None


class ResetPasswordRequest(BaseModel):
    token: str
    new_password: str


logger = logging.getLogger(__name__)


# Utility functions
def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify a password against its hash."""
    password_bytes = plain_password.encode('utf-8')
    hashed_bytes = hashed_password.encode('utf-8')
    return bcrypt.checkpw(password_bytes, hashed_bytes)


def get_password_hash(password: str) -> str:
    """Hash a password."""
    password_bytes = password.encode('utf-8')
    salt = bcrypt.gensalt()
    hashed = bcrypt.hashpw(password_bytes, salt)
    return hashed.decode('utf-8')


def create_access_token(data: dict, expires_delta: Optional[timedelta] = None) -> str:
    """Create JWT access token."""
    to_encode = data.copy()
    expire = datetime.utcnow() + (expires_delta or timedelta(minutes=settings.jwt_access_token_expire_minutes))
    to_encode.update({"exp": expire})
    return jwt.encode(to_encode, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)


# Lo que se puede hacer mirando como otra persona en modo de solo lectura:
# leer, y salir.
_METODOS_DE_LECTURA = ("GET", "HEAD", "OPTIONS")
_RUTA_SALIR_DE_VER_COMO = "/admin/impersonate/stop"


def _revisar_ver_como(db: DBSession, request: Request, payload: dict) -> bool:
    """Hace cumplir el "Ver como" · False si esa sesión ya se cerró.

    La marca `imp_scope` iba en el token y nadie la leía: con "solo lectura" se
    podía cambiar cualquier cosa a nombre de otra persona. Se revisa aquí porque
    por aquí pasa toda petición con sesión.
    """
    sesion_id = payload.get("imp_session")
    if not sesion_id:
        return True
    from app.db.models import ImpersonationSession

    sesion = (
        db.query(ImpersonationSession)
        .filter(ImpersonationSession.id == UUID(sesion_id))
        .first()
    )
    if sesion is None or sesion.ended_at is not None:
        return False
    if (
        payload.get("imp_scope") != "read_write"
        and request.method.upper() not in _METODOS_DE_LECTURA
        and not request.url.path.rstrip("/").endswith(_RUTA_SALIR_DE_VER_COMO)
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "solo_lectura",
                "message": "Estás viendo como otra persona, en solo lectura. Sal para hacer cambios.",
            },
        )
    return True


def _colegio_archivado(db: DBSession, user: User) -> bool:
    return bool(
        user.school_id
        and db.query(School.id)
        .filter(School.id == user.school_id, School.archived_at.isnot(None))
        .first()
    )


def motivo_de_bloqueo(user: User, colegio_archivado: bool) -> Optional[tuple]:
    """Por qué esta cuenta no puede usar Mentoring · (acción de auditoría, datos, mensaje).

    La regla es UNA para el ingreso y para las sesiones ya abiertas: antes solo
    la miraba el ingreso, y quien ya estaba adentro seguía leyendo y escribiendo
    hasta que venciera su token. `is_active` nulo (cuentas viejas) es activo.
    """
    if user.is_active is False:
        return (
            "auth.login_failed",
            {"reason": "user_disabled"},
            "Tu cuenta está desactivada. Escríbele al administrador para reactivarla.",
        )
    if user.suspended_at is not None:
        return (
            "auth.login_failed",
            {"reason": "user_suspended", "suspended_at": user.suspended_at.isoformat()},
            "Tu cuenta fue suspendida. Escríbele al administrador.",
        )
    # GH-S8 · D-017 · el equipo y los estudiantes de un colegio archivado.
    if colegio_archivado and user.role != UserRole.SUPER_ADMIN:
        return (
            "auth.login_failed_archived_school",
            {"reason": "school_archived", "school_id": str(user.school_id)},
            "Tu colegio está archivado. Escríbele al administrador de Mentoring.",
        )
    return None


def _usuario_de_la_sesion(db: DBSession, request: Request, payload: dict) -> tuple:
    """(usuario, mensaje de bloqueo) · en una sola consulta por petición."""
    fila = (
        db.query(User, School.archived_at)
        .outerjoin(School, School.id == User.school_id)
        .filter(User.id == UUID(payload["sub"]))
        .first()
    )
    if fila is None:
        return None, None
    user, archivado = fila
    if payload.get("imp_session"):
        # «Ver como» lo usa un administrador: puede mirar un colegio archivado, y
        # siempre puede salir.
        archivado = None
        if request.url.path.rstrip("/").endswith(_RUTA_SALIR_DE_VER_COMO):
            return user, None
    bloqueo = motivo_de_bloqueo(user, archivado is not None)
    return user, bloqueo[2] if bloqueo else None


def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: DBSession = Depends(get_db)
) -> User:
    """Get current authenticated user from JWT token."""
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Tu sesión venció. Vuelve a iniciar sesión.",
        headers={"WWW-Authenticate": "Bearer"},
    )

    try:
        token = credentials.credentials
        payload = jwt.decode(token, settings.jwt_secret_key, algorithms=[settings.jwt_algorithm])
        user_id: str = payload.get("sub")
        if user_id is None:
            raise credentials_exception
    except JWTError:
        raise credentials_exception

    if not _revisar_ver_como(db, request, payload):
        raise credentials_exception

    user, bloqueo = _usuario_de_la_sesion(db, request, payload)
    if user is None:
        raise credentials_exception

    # Auditoría R5 · un JWT emitido antes de la suspensión no sigue sirviendo.
    if bloqueo:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=bloqueo,
            headers={"WWW-Authenticate": "Bearer"},
        )

    return user


def get_optional_current_user(
    request: Request,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(HTTPBearer(auto_error=False)),
    db: DBSession = Depends(get_db)
) -> Optional[User]:
    """Get current user if authenticated, None otherwise."""
    if credentials is None:
        return None

    try:
        token = credentials.credentials
        payload = jwt.decode(token, settings.jwt_secret_key, algorithms=[settings.jwt_algorithm])
        user_id: str = payload.get("sub")
        if user_id is None:
            return None
        if not _revisar_ver_como(db, request, payload):
            return None
        user, bloqueo = _usuario_de_la_sesion(db, request, payload)
        return None if bloqueo else user
    except JWTError:
        return None


# Endpoints
@router.post(
    "/login",
    response_model=TokenResponse,
    dependencies=[Depends(_rate_limit_login)],
)
def login(
    request: Request,
    payload: LoginRequest,
    db: DBSession = Depends(get_db),
):
    """Authenticate user and return JWT token.

    GH-S11-INFRA-04 · rate-limited to ``settings.rate_limit_login`` (default 5/min).
    GH-S11 hardening · failed attempts and super_admin logins are recorded in
    ``audit_logs`` so abuse can be triaged post-hoc (S8 gap closed).
    """
    from app.services.audit_service import log_action

    user = db.query(User).filter(User.email == payload.email.lower()).first()

    def _audit(action: str, target_user, payload_extra: dict) -> None:
        try:
            log_action(
                db,
                user=target_user,
                action=action,
                resource_type="user",
                resource_id=str(target_user.id) if target_user else None,
                payload=payload_extra,
                request=request,
            )
        except Exception:
            pass  # never break login response on audit failure

    if not user or not verify_password(payload.password, user.hashed_password):
        _audit(
            "auth.login_failed",
            user,
            {
                "email": payload.email.lower(),
                "reason": "invalid_credentials",
            },
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Correo o contraseña incorrectos.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    bloqueo = motivo_de_bloqueo(user, _colegio_archivado(db, user))
    if bloqueo:
        accion, extra, detalle = bloqueo
        _audit(accion, user, extra)
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=detalle)

    access_token = create_access_token(data={"sub": str(user.id)})

    # GH-SUPERADMIN-EXPERIENCE · stamp last_login_at for DAU/MAU metrics
    try:
        user.last_login_at = datetime.utcnow()
        db.commit()
    except Exception:
        db.rollback()

    # GH-S11 hardening · audit super_admin logins (S8 gap closed)
    if user.role == UserRole.SUPER_ADMIN:
        _audit("auth.login_super_admin", user, {})

    return TokenResponse(
        access_token=access_token,
        user=UserResponse.model_validate(user)
    )


@router.post(
    "/register",
    response_model=TokenResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(_rate_limit_register)],
)
def register(
    request: Request,
    payload: RegisterRequest,
    db: DBSession = Depends(get_db),
):
    """Register a new user (legacy public endpoint · always student role).

    Backwards-compatible wrapper that delegates to register_student. The POC
    frontend still calls /auth/register · keeping it alive avoids breaking
    the public landing flow during S2.

    GH-S11-INFRA-04 · rate-limited to ``settings.rate_limit_register`` (default 3/min).
    """
    return _register_student_internal(
        RegisterStudentRequest(
            email=payload.email,
            password=payload.password,
            name=payload.name,
            acepta_tratamiento_datos=payload.acepta_tratamiento_datos,
            acepta_comunicaciones=payload.acepta_comunicaciones,
        ),
        db,
        http_request=request,
    )


@router.post(
    "/register-student",
    response_model=TokenResponse,
    status_code=status.HTTP_201_CREATED,
    summary="GH-S2-BE-04 · public student registration",
    dependencies=[Depends(_rate_limit_register)],
)
def register_student(
    request: Request,
    payload: RegisterStudentRequest,
    db: DBSession = Depends(get_db),
):
    """Public endpoint · creates a student-role user without school membership.

    GH-S11-INFRA-04 · rate-limited to ``settings.rate_limit_register`` (default 3/min).
    """
    return _register_student_internal(payload, db, http_request=request)


def _register_student_internal(
    request: RegisterStudentRequest,
    db: DBSession,
    *,
    http_request: Optional[Request] = None,
) -> TokenResponse:
    """Shared implementation for student registration. Always sets role=student
    and school_id=None regardless of payload to prevent privilege escalation.

    ## Los consentimientos se toman aquí, en el registro

    Antes no se tomaban en ningún lado: `can_send_communications()` fallaba en
    su PRIMER candado (`no_data_processing_consent`) para el 100% de la base, y
    la única pantalla capaz de otorgar algo —Preferencias— sólo manda
    `communications`, y está a tres clics de profundidad. Medido en producción
    el 2026-08-18: 36 candidatos, 36 sin consentimiento, 0 enviados.

    Dos consentimientos distintos y por eso dos decisiones distintas:

    · `data_processing` · lo exige la Ley 1581 para tratar el dato. Se otorga al
      crear la cuenta, con la política enlazada y a la vista en el formulario:
      es la aceptación informada de la política, no una casilla suelta.
    · `communications` · la casilla del formulario, **marcada por defecto**
      (`acepta_comunicaciones=True`) pero visible y desmarcable. Si la persona
      la desmarca NO se escribe la columna: no se registra un permiso que no
      dio. Se puede cambiar después en Preferencias, en los dos sentidos.

    Los menores siguen protegidos aparte y esto no los toca: `can_send_...`
    exige además `consent_parental_at`, que sólo escribe el flujo del acudiente.

    El `http_request` viaja para que la fila de auditoría guarde IP y navegador.
    Sin él el consentimiento queda registrado igual, pero sin de dónde vino —
    que es justo lo que se le pide a un consentimiento cuando alguien lo
    reclama.
    """
    # Sin autorizacion de tratamiento no se crea la cuenta. Se comprueba lo
    # PRIMERO, antes incluso de mirar si el correo ya existe: no tiene sentido
    # consultar la base con los datos de alguien que no autorizo que los usemos.
    if not request.acepta_tratamiento_datos:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                "Para crear tu cuenta necesitamos que autorices el tratamiento "
                "de tus datos personales."
            ),
        )

    existing_user = db.query(User).filter(User.email == request.email.lower()).first()
    if existing_user:
        # Se queda en inglés A PROPÓSITO: RegisterPage.tsx (S5-10) reconoce este
        # caso con /already registered/ para ofrecer "entrar" o "recuperar la
        # contraseña", y el usuario nunca ve este texto. Traducirlo sin cambiar
        # el front volvería a dejarlo sin salida.
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Email already registered",
        )

    user = User(
        email=request.email.lower(),
        hashed_password=get_password_hash(request.password),
        name=request.name,
        role=UserRole.STUDENT,
        school_id=None,
        onboarding_status=OnboardingStatus.NOT_STARTED,
    )

    db.add(user)
    db.commit()
    db.refresh(user)

    # Los consentimientos van DESPUÉS del commit del usuario y en su propio
    # try: si algo fallara escribiendo la fila de auditoría, la cuenta ya está
    # creada y la persona no se queda sin poder entrar. Un consentimiento que
    # no se registró se vuelve a pedir en Preferencias; una cuenta a medias, no.
    from app.services import consent_service

    try:
        consent_service.grant_consent(
            db, user, "data_processing", request=http_request
        )
        if request.acepta_comunicaciones:
            consent_service.grant_consent(
                db, user, "communications", request=http_request
            )
        db.commit()
    except Exception:  # pragma: no cover · defensivo
        db.rollback()
        logger.exception("register · no se pudieron registrar los consentimientos")

    # El quiz de la landing que esta persona quizá hizo antes de tener cuenta.
    # Va después del commit y en su propio try, igual que los consentimientos:
    # un quiz viejo con forma rara no puede costarle la cuenta a nadie.
    from app.services.rescate_lead_quiz import rescatar as _rescatar_quiz

    _rescatar_quiz(db, user)
    db.refresh(user)

    # Correo de bienvenida · antes no se mandaba NINGUNO. Alguien se registraba
    # en una plataforma de orientacion con su correo y no recibia nada.
    #
    # Va en su propio try y al final: que el proveedor de correo este caido no
    # puede impedir que alguien entre a su cuenta recien creada.
    try:
        from app.services import welcome_email

        welcome_email.enviar_bienvenida(user)
    except Exception:  # pragma: no cover · defensivo
        logger.exception(
            "register · no se pudo enviar el correo de bienvenida",
            extra={"user_id": str(user.id)},
        )

    access_token = create_access_token(data={"sub": str(user.id)})
    return TokenResponse(
        access_token=access_token,
        user=UserResponse.model_validate(user),
    )


@router.post(
    "/register-school-user",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
    summary="GH-S2-BE-05 · super_admin creates school staff",
)
def register_school_user(
    request: RegisterSchoolUserRequest,
    db: DBSession = Depends(get_db),
    current_user: "User" = Depends(get_current_user),
):
    """Creates a psychologist or school_admin attached to an existing school.

    Authorization:
    - Caller MUST be super_admin · enforced via require_role inside the function
      (kept inline to avoid circular import with auth_service which imports
      from this file).
    """
    # Inline authorization (mirrors auth_service.require_role)
    if current_user.role != UserRole.SUPER_ADMIN:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Solo un super administrador puede crear cuentas del equipo de un colegio.",
        )

    if request.role not in (UserRole.PSYCHOLOGIST, UserRole.SCHOOL_ADMIN):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="El rol tiene que ser psychologist o school_admin.",
        )

    school = db.query(School).filter(School.id == request.school_id).first()
    if not school:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No encontramos ese colegio.",
        )

    existing_user = db.query(User).filter(User.email == request.email.lower()).first()
    if existing_user:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Ese correo ya tiene una cuenta.",
        )

    user = User(
        email=request.email.lower(),
        hashed_password=get_password_hash(request.password),
        name=request.name,
        role=request.role,
        school_id=school.id,
        onboarding_status=OnboardingStatus.COMPLETED,  # staff bypass onboarding
    )

    db.add(user)
    db.commit()
    db.refresh(user)

    return UserResponse.model_validate(user)


class InviteStudentRequest(BaseModel):
    """School-admin invites a new student into their school · GH-S8-BE-05."""
    email: EmailStr
    password: str
    name: Optional[str] = None


@router.post(
    "/invite-student",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
    summary="GH-S8-BE-05 · school_admin invites a student into its school (seats enforced)",
)
def invite_student(
    request: InviteStudentRequest,
    db: DBSession = Depends(get_db),
    current_user: "User" = Depends(get_current_user),
):
    """Creates a student attached to the caller's school.

    Caller must be school_admin (super_admin can use the regular flows).
    Enforces the school's active license: not archived, not expired, seats
    not exhausted (GH-S8-BE-05).
    """
    if current_user.role != UserRole.SCHOOL_ADMIN:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Solo el administrador del colegio puede invitar estudiantes.",
        )
    if not current_user.school_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Tu cuenta de administrador no está vinculada a ningún colegio.",
        )

    # license + seats enforcement
    from app.services.license_service import assert_can_register_student
    assert_can_register_student(db, current_user.school_id)

    existing = db.query(User).filter(User.email == request.email.lower()).first()
    if existing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Ese correo ya tiene una cuenta.",
        )

    user = User(
        email=request.email.lower(),
        hashed_password=get_password_hash(request.password),
        name=request.name,
        role=UserRole.STUDENT,
        school_id=current_user.school_id,
        onboarding_status=OnboardingStatus.NOT_STARTED,
    )
    db.add(user)
    db.commit()
    db.refresh(user)

    return UserResponse.model_validate(user)


def _user_response_with_consent(user: User) -> UserResponse:
    """UserResponse + flag M-006 (requiere consentimiento parental)."""
    resp = UserResponse.model_validate(user)
    from app.services import parental_consent_service
    resp.requires_parental_consent = parental_consent_service.needs_parental_consent(user)
    resp.tour_visto = bool((user.onboarding_answers or {}).get("tour_home_visto"))
    carreras = (user.onboarding_answers or {}).get("carreras_sugeridas")
    resp.carreras_sugeridas = [str(c) for c in carreras][:6] if isinstance(carreras, list) else []
    return resp


@router.get("/me", response_model=UserResponse)
def get_me(current_user: User = Depends(get_current_user)):
    """Get current authenticated user."""
    return _user_response_with_consent(current_user)


def _marcas_de_ver_como(credentials: HTTPAuthorizationCredentials = Depends(security)) -> dict:
    """Las marcas `imp_*` del token · vacío en una sesión normal.

    El token ya lo validó `get_current_user`, que va en la misma ruta.
    """
    try:
        payload = jwt.decode(
            credentials.credentials, settings.jwt_secret_key, algorithms=[settings.jwt_algorithm]
        )
    except JWTError:
        return {}
    return {k: v for k, v in payload.items() if k.startswith("imp_") or k == "exp"}


@router.get("/impersonation")
def estado_de_ver_como(
    current_user: User = Depends(get_current_user),
    marcas: dict = Depends(_marcas_de_ver_como),
    db: DBSession = Depends(get_db),
):
    """Para la franja "Estás viendo como…" · sobrevive a recargar la página."""
    if not marcas.get("imp_session"):
        return {"active": False}
    actor = db.query(User).filter(User.id == UUID(marcas["imp_actor"])).first()
    return {
        "active": True,
        "scope": marcas.get("imp_scope") or "read_only",
        "expires_at": datetime.utcfromtimestamp(marcas["exp"]),
        "actor_name": (actor.name or actor.email) if actor else None,
        "target_name": current_user.name or current_user.email,
        "target_role": current_user.role.value,
    }


@router.post("/me/tour-visto", status_code=status.HTTP_204_NO_CONTENT)
def marcar_tour_visto(
    current_user: User = Depends(get_current_user),
    db: DBSession = Depends(get_db),
):
    """Marca en la cuenta que ya vio el recorrido de bienvenida (E11-4).

    Va en `onboarding_answers` (JSON) y no en una columna: es una preferencia
    de interfaz, no un dato del estudiante, y así no hace falta migración.
    """
    from sqlalchemy.orm.attributes import flag_modified

    user = db.query(User).filter(User.id == current_user.id).first()
    respuestas = dict(user.onboarding_answers or {})
    if not respuestas.get("tour_home_visto"):
        respuestas["tour_home_visto"] = True
        user.onboarding_answers = respuestas
        flag_modified(user, "onboarding_answers")
        db.commit()


@router.get("/me/onboarding", response_model=OnboardingResponse)
def get_onboarding(current_user: User = Depends(get_current_user)):
    """Get user's onboarding status and answers."""
    return OnboardingResponse(
        status=current_user.onboarding_status,
        answers=current_user.onboarding_answers or {}
    )


# P1-3 · Mapeo de las respuestas del onboarding a las columnas reales de `User`.
#
# Los nombres de país son los del catálogo (`Program.country`), verificados contra
# la BD: 'Canada', 'Australia', 'USA', 'UK', 'Spain', 'Germany'. El recomendador
# hace una intersección de conjuntos (`preferred_countries & countries`), así que
# cualquier otra grafía no coincidiría con nada y el filtro quedaría mudo.
_ONBOARDING_COUNTRY_TO_CATALOG = {
    "usa": "USA",
    "canada": "Canada",
    "spain": "Spain",
    "uk": "UK",
    "germany": "Germany",
    "australia": "Australia",
    # "other" se omite a propósito: no sabemos cuál es, y adivinar sería peor que
    # no filtrar.
}

# (band, techo en USD). `unknown` = "No sé todavía" NO se mapea: dejar las columnas
# en NULL es la respuesta honesta. Inventar una banda de presupuesto porque el
# usuario dijo que no sabe es exactamente el error de P1-19.
_ONBOARDING_BUDGET_TO_BAND = {
    "under_5k": ("bajo", 5000),
    "5k_15k": ("medio", 15000),
    "15k_30k": ("alto", 30000),
    "over_30k": ("alto", None),
}


from app.services import year_memory_service


def _sync_onboarding_to_user_columns(
    user: User, answers: dict, db: Optional[DBSession] = None
) -> None:
    """Copia presupuesto, países y grado del onboarding a las columnas que el
    recomendador y la malla completa realmente leen. Best-effort: nunca rompe
    el guardado.

    `db` es opcional sólo por compatibilidad: sin sesión no se puede guardar la
    memoria del año (ver abajo), pero el resto del sync funciona igual. Los dos
    llamadores reales la pasan.
    """
    if not isinstance(answers, dict):
        return

    budget = answers.get("budget")
    if budget in _ONBOARDING_BUDGET_TO_BAND:
        band, ceiling = _ONBOARDING_BUDGET_TO_BAND[budget]
        user.budget_band = band
        user.budget_max_usd = ceiling

    countries = answers.get("countries")
    if isinstance(countries, list):
        mapped = [
            _ONBOARDING_COUNTRY_TO_CATALOG[c]
            for c in countries
            if c in _ONBOARDING_COUNTRY_TO_CATALOG
        ]
        if mapped:
            user.preferred_countries = mapped

    # Cimientos (migración 067) · el otro lado de la escritura doble que pide
    # el contrato de esa fase: `onboarding_hechos.a_onboarding_answers()` ya
    # escribe estas tres claves en el JSON (vía `onboarding_key`), pero eso
    # sólo alimenta a los lectores que leen el JSON (CV, dossier). El
    # enrutador de la malla de 5 rutas necesita el ENTERO tipado
    # (`vocational_bank_selector.grado_del_estudiante` ya lo lee de aquí, con
    # el JSON sólo como fallback) — sin este bloque esa columna se queda NULL
    # para siempre y el banco junior de Holland nunca le llega a nadie en
    # producción.
    # E-6 · `grado_de` y no `answers["grade"]`: quien eligió "Ya terminé el
    # colegio" no tiene grado declarado (no se le pregunta) pero sí uno
    # implícito, el 12, y la malla lo lee de esta columna.
    from app.data.onboarding_hechos import grado_de

    grade_raw = grado_de(answers)
    grade_int: Optional[int] = None
    if isinstance(grade_raw, bool):
        grade_int = None  # bool es subclase de int · se descarta explícito
    elif isinstance(grade_raw, int):
        grade_int = grade_raw
    elif isinstance(grade_raw, str) and grade_raw.strip().isdigit():
        grade_int = int(grade_raw.strip())
    if grade_int in (9, 10, 11, 12):
        # Memoria por año (P1 · 2026-08-29) · ESTE es el único sitio del sistema
        # donde `User.grade` cambia, y por eso el snapshot se toma aquí.
        #
        # El cimiento (migración 067) lo dejó escrito: "cuando el estudiante
        # pasa de año y sus respuestas cambian, ALGUIEN debe copiar el estado
        # saliente ANTES de sobrescribirlo en `users`". Sin esta llamada la
        # tabla se queda vacía para siempre y el "Check-in de Evolución" que
        # pidió Verónica —"la IA le recuerda qué le gustaba en 9°"— no puede
        # dispararse nunca, aunque su lector esté completo.
        #
        # Sólo cuando el grado CAMBIA de verdad: este sync corre en cada
        # guardado del onboarding, y fotografiar en cada uno llenaría la tabla
        # de ruido. `user.grade is not None` excluye la primera vez, que no
        # tiene año anterior que conservar.
        if (
            db is not None
            and user.grade is not None
            and user.grade != grade_int
        ):
            year_memory_service.guardar_snapshot_saliente(db, user)
        user.grade = grade_int

    # `school_reported_last_grade` es Integer (11|12) en la columna tipada.
    # "unknown" (la opción "No sé" del catálogo) no tiene representación ahí
    # a propósito: la distinción NULL="no preguntado" vs "unknown"="preguntado,
    # no sabe" sólo existe en el JSON — ver el comentario de la columna en
    # `db/models.py`.
    last_grade_raw = answers.get("school_reported_last_grade")
    last_grade_int: Optional[int] = None
    if isinstance(last_grade_raw, bool):
        last_grade_int = None
    elif isinstance(last_grade_raw, int):
        last_grade_int = last_grade_raw
    elif isinstance(last_grade_raw, str) and last_grade_raw.strip().isdigit():
        last_grade_int = int(last_grade_raw.strip())
    if last_grade_int in (11, 12):
        user.school_reported_last_grade = last_grade_int

    accreditation = answers.get("school_reported_accreditation")
    if accreditation in ("ib", "ap", "american", "bilingual", "local", "unknown"):
        user.school_reported_accreditation = accreditation


@router.put("/me/onboarding", response_model=OnboardingResponse)
def update_onboarding(
    request: OnboardingUpdateRequest,
    current_user: User = Depends(get_current_user),
    db: DBSession = Depends(get_db)
):
    """Update user's onboarding progress."""
    # Merge answers · construimos un dict NUEVO para que SQLAlchemy detecte el
    # cambio en la columna JSON. Mutar in-place el mismo objeto no se detecta
    # (Column(JSON) sin MutableDict) y hacía que solo persistiera el primer
    # campo del onboarding — el resto se perdía silenciosamente.
    current_answers = {**(current_user.onboarding_answers or {}), **request.answers}
    current_user.onboarding_answers = current_answers

    # M-006 · si el onboarding trae fecha de nacimiento (ISO YYYY-MM-DD),
    # la mapeamos a la columna real User.birthdate (alimenta el gate de menores).
    # Auditoría R5 · SOLO la primera vez: una vez fijada, cambiarla por el
    # onboarding permitiría a un menor bloqueado "volverse mayor" con un PUT
    # (bypass trivial del gate). Correcciones de fecha → soporte/admin.
    bd_raw = request.answers.get("birthdate") if isinstance(request.answers, dict) else None
    if current_user.birthdate is None and isinstance(bd_raw, str) and bd_raw.strip():
        try:
            current_user.birthdate = datetime.strptime(bd_raw.strip()[:10], "%Y-%m-%d").date()
        except ValueError:
            pass  # formato inválido → no rompe el onboarding

    # P1-3 · El onboarding preguntaba presupuesto y países y las respuestas morían
    # en el JSON: el motor de recomendación lee `user.budget_band`,
    # `user.budget_max_usd` y `user.preferred_countries` (recommendation_service
    # _format_constraints_block), columnas que NADIE escribía. Es decir, le
    # preguntábamos al estudiante cuánto puede gastar y a dónde quiere ir, y después
    # recomendábamos sin usarlo. Ver ON-X1 en TODO_SPRINT3.
    _sync_onboarding_to_user_columns(current_user, current_answers, db)

    # Update status if provided
    if request.status:
        current_user.onboarding_status = request.status

    db.commit()
    db.refresh(current_user)

    return OnboardingResponse(
        status=current_user.onboarding_status,
        answers=current_user.onboarding_answers
    )


@router.post("/me/complete-onboarding", response_model=UserResponse)
def complete_onboarding(
    current_user: User = Depends(get_current_user),
    db: DBSession = Depends(get_db)
):
    """Mark onboarding as completed and create initial journey session."""
    marcar_onboarding_completo(db, current_user)
    db.commit()
    db.refresh(current_user)

    return _user_response_with_consent(current_user)


def marcar_onboarding_completo(db: DBSession, current_user: User) -> None:
    """Lo que hace "terminar el onboarding", sin commit · una sola definición.

    La usan el botón final (`POST /me/complete-onboarding`) y, desde 2026-11-27,
    el turno del chat que llega a `listo`: quien cerraba la pestaña sin tocar el
    botón quedaba con el onboarding "sin empezar" aunque hubiera respondido todo.
    Es idempotente: re-siembra la misma sesión con las mismas respuestas.
    """
    current_user.onboarding_status = OnboardingStatus.COMPLETED

    # Create initial session for user if they don't have one. B-02: la sembramos
    # con etapa de vida y horizonte derivados del onboarding para que el Journey
    # no vuelva a preguntar lo ya capturado. Se siembra sobre la sesión VINCULADA
    # (la que el Journey realmente usa vía getUserSession/gh_session_id), tanto si
    # es nueva como si ya existía (p.ej. creada al registrarse) y sigue fresca.
    existing_session = (
        db.query(Session)
        .filter(Session.user_id == current_user.id)
        .order_by(Session.created_at.asc())  # R5 · canónica = la más antigua
        .first()
    )
    if not existing_session:
        session = Session(user_id=current_user.id)
        seed_session_from_onboarding(session, current_user.onboarding_answers)
        db.add(session)
    else:
        seed_session_from_onboarding(existing_session, current_user.onboarding_answers)


@router.get("/me/session")
def get_user_session(
    current_user: User = Depends(get_current_user),
    db: DBSession = Depends(get_db)
):
    """Get or create user's journey session."""
    session = (
        db.query(Session)
        .filter(Session.user_id == current_user.id)
        .order_by(Session.created_at.asc())  # R5 · canónica = la más antigua
        .first()
    )

    if not session:
        session = Session(user_id=current_user.id)
        # B-02 · si el onboarding ya tiene datos, sembrar aquí también (este
        # endpoint puede crear la sesión antes de complete-onboarding).
        seed_session_from_onboarding(session, current_user.onboarding_answers)
        db.add(session)
        db.commit()
        db.refresh(session)

    return {
        "session_id": str(session.id),
        "current_step": session.current_step,
        "current_stage": session.current_stage.value,
        "is_completed": session.is_completed,
    }


@router.post("/forgot-password", response_model=ForgotPasswordResponse)
def forgot_password(request: ForgotPasswordRequest, req: Request, db: DBSession = Depends(get_db)):
    """Request a password reset. Generates a token and emails the link (S5-09)."""
    user = db.query(User).filter(User.email == request.email.lower()).first()

    # Always return success to prevent email enumeration attacks
    if not user:
        return ForgotPasswordResponse(
            message="Si el correo está registrado, recibirás instrucciones para recuperar tu contraseña."
        )

    # Generate secure reset token
    reset_token = secrets.token_urlsafe(32)
    user.password_reset_token = reset_token
    user.password_reset_expires = datetime.utcnow() + timedelta(hours=1)
    db.commit()

    # Build reset link · origin validado contra whitelist (previene phishing via
    # header injection). GH-F1-SECURITY · build_safe_url rechaza origins no
    # registrados y usa settings.frontend_base_url como fallback seguro.
    reset_link = build_safe_url(
        origin_header=req.headers.get("origin"),
        path=f"/reset-password/{reset_token}",
    )
    # Log neutro: solo user_id · NUNCA el token ni el email completo (PII / token hijack)
    logger.info("auth.forgot_password.requested user_id=%s", str(user.id))

    # S5-09 · hasta el 2026-11-27 esto no mandaba ningún correo ("simulates
    # sending"): Sandra lo pidió tres veces y nunca le llegó. Best-effort: si el
    # proveedor falla, se registra y la respuesta es la misma (no se revela si el
    # correo existe ni se cae la petición).
    try:
        from app.services import password_reset_email

        password_reset_email.enviar(user, reset_link)
    except Exception:  # noqa: BLE001 · el correo no puede tumbar la recuperación
        logger.warning("auth.forgot_password.email_error user_id=%s", str(user.id), exc_info=True)

    if request.method == "phone" and user.phone:
        logger.info(f"[POC] SMS would be sent to {user.phone}")

    return ForgotPasswordResponse(
        message="Si el correo está registrado, recibirás instrucciones para recuperar tu contraseña.",
        reset_link=reset_link if settings.environment == "development" else None,
    )


@router.post("/reset-password")
def reset_password(request: ResetPasswordRequest, db: DBSession = Depends(get_db)):
    """Reset password using a valid reset token."""
    user = db.query(User).filter(User.password_reset_token == request.token).first()

    if not user:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Este enlace ya no sirve: venció o ya se usó. Pide uno nuevo."
        )

    # Check token expiration (treat missing expiry as expired for safety)
    if not user.password_reset_expires or user.password_reset_expires < datetime.utcnow():
        # Clear expired token
        user.password_reset_token = None
        user.password_reset_expires = None
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Este enlace ya venció. Pide uno nuevo."
        )

    # Validate new password strength (must match frontend rules)
    if len(request.new_password) < 8:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="La contraseña debe tener al menos 8 caracteres."
        )

    import re
    if not re.search(r'[A-Z]', request.new_password):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="La contraseña debe tener al menos una letra mayúscula."
        )
    if not re.search(r'[0-9]', request.new_password):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="La contraseña debe tener al menos un número."
        )

    # Update password and clear reset token
    user.hashed_password = get_password_hash(request.new_password)
    user.password_reset_token = None
    user.password_reset_expires = None
    db.commit()

    return {"message": "Contraseña actualizada exitosamente. Ya puedes iniciar sesión."}
