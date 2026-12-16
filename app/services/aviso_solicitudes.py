"""Aviso al equipo cuando un estudiante pide un consultor · S5-18, Sprint 5.

Validación del 26-11. Sandra, ante "un orientador de Mentoring te escribirá
pronto": *"¿cómo mentoring se va a dar cuenta de eso? ¿nos va a llegar un pop
up?"*. No: la solicitud solo quedaba en el panel (`/gh/contact-requests`) y
nadie se enteraba sin abrirlo. Ahora, al pedirla:

- **Correo** a `AVISO_SOLICITUDES_EMAIL` (o, si está vacía, a cada comercial
  activo · misma regla que `aviso_prospectos`). JP pidió el 2026-11-27 que por
  ahora llegue a su correo.
- **Notificación en la campana** de cada comercial activo.

Una vez por solicitud: si el estudiante vuelve a tocar el botón con una ya
pendiente, no se avisa otra vez (el endpoint es idempotente y la refresca).
Bitrix (lo que pidió Verónica) queda para cuando autoricen escribir en su CRM.

Nunca lanza: un aviso que falla no puede romper la solicitud del estudiante.
"""
from __future__ import annotations

import logging
from html import escape
from typing import List, Optional, Tuple
from uuid import UUID

from sqlalchemy.orm import Session as DBSession

from app.config import get_settings
from app.db.models import User
from app.services import plantilla_correo
from app.services.aviso_prospectos import _comerciales

logger = logging.getLogger(__name__)

RUTA_PANEL = "/gh/contact-requests"


def destinatarios(db: DBSession) -> List[str]:
    fijo = (get_settings().aviso_solicitudes_email or "").strip()
    if fijo:
        return [c.strip() for c in fijo.split(",") if "@" in c]
    return [u.email for u in _comerciales(db) if u.email]


def _enlace() -> str:
    return f"{get_settings().frontend_base_url.rstrip('/')}{RUTA_PANEL}"


def _etapa(user: User) -> Optional[str]:
    r = user.onboarding_answers or {}
    if r.get("grade"):
        return f"Grado {r['grade']}"
    if r.get("life_stage") == "professional":
        return "Profesional"
    return None


def _plan(db: DBSession, user: User) -> Optional[str]:
    try:
        from app.services import plan_service

        return {"gratis": "Gratis", "pago": "Pago", "vip": "VIP"}.get(plan_service.plan_vigente(db, user).plan)
    except Exception:  # noqa: BLE001 · un dato de contexto no tumba el aviso
        return None


def correo(db: DBSession, user: User) -> Tuple[str, str, str]:
    """(asunto, html, texto) · lo que el asesor necesita para escribirle."""
    escuela = getattr(getattr(user, "school", None), "name", None)
    filas = [
        ("Correo", user.email),
        ("Teléfono", getattr(user, "phone", None)),
        ("Etapa", _etapa(user)),
        ("Colegio", escuela),
        ("Plan", _plan(db, user)),
        ("Su mensaje", user.gh_contact_message),
    ]
    filas = [(k, v) for k, v in filas if v]
    # Sin saltos de línea en el asunto: el nombre lo escribe el estudiante.
    nombre = " ".join((user.name or user.email or "Un estudiante").split())
    asunto = f"Pide un consultor: {nombre}"
    html = plantilla_correo.armar(
        titulo="Pide un consultor",
        parrafos=[
            f"<strong>{escape(nombre)}</strong> pidió que un consultor de Mentoring le ayude con el "
            "análisis de sus pruebas."
        ],
        datos=filas,
        boton="Verla en Solicitudes de contacto",
        enlace=_enlace(),
    )
    texto = "\n".join(
        [f"{nombre} pidió que un consultor de Mentoring le ayude con el análisis de sus pruebas."]
        + [f"{k}: {v}" for k, v in filas]
        + [f"Verla en Solicitudes de contacto: {_enlace()}"]
    )
    return asunto, html, texto


def avisar(db: DBSession, user: User) -> bool:
    """Correo + campana · devuelve True si avisó. **Nunca lanza.**"""
    from app.services import email_service
    from app.services.notifications_service import create_notification

    try:
        nombre = user.name or user.email or "Un estudiante"
        for u in _comerciales(db):
            create_notification(
                db,
                user_id=u.id,
                type="solicitud.consultor",
                title=f"Pide un consultor: {nombre}",
                body=_etapa(user),
                # `navigate_to`: es la clave que lee la campana (NotificationBell).
                data={"user_id": str(user.id), "navigate_to": RUTA_PANEL},
                commit=False,
            )
        db.commit()

        asunto, html, texto = correo(db, user)
        for c in destinatarios(db):
            r = email_service.send_email(to=c, subject=asunto, html_body=html, text_body=texto)
            # Solo el id y el resultado · nunca el correo completo.
            logger.info(
                "solicitud.consultor.aviso user_id=%s provider=%s delivered=%s reason=%s",
                str(user.id), r.provider, r.delivered, r.reason,
            )
        return True
    except Exception:  # noqa: BLE001 · el aviso es best-effort
        logger.exception("No se pudo avisar de la solicitud de consultor de %s", getattr(user, "id", None))
        db.rollback()
        return False


def avisar_en_segundo_plano(user_id: UUID) -> None:
    """Para `BackgroundTasks`: abre su propia sesión (la del request ya cerró).

    `SessionLocal` se lee del módulo al llamar, no al importar, para que las
    pruebas que sustituyen la base la usen (mismo patrón que `aviso_prospectos`).
    """
    from app.db import database as dbmod

    db = dbmod.SessionLocal()
    try:
        user = db.query(User).filter(User.id == user_id).first()
        if user is not None:
            avisar(db, user)
    finally:
        db.close()
