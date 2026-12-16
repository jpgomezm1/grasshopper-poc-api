"""RM-1 · Manda el mensaje, o registra por qué no salió.

Aquí es donde `consent_service.can_send_communications()` **por fin se llama
desde producción**: existía desde el 05-08 con sus tests, y ningún camino real
la consultaba. Ese era el trabajo a medias que RM-1 vino a cerrar.

## Todo se registra, incluido lo que no salió

Cada intento escribe una fila en `OutreachLog`, tanto si se entregó como si no.
Un log que sólo guarda los éxitos no sirve para auditar, y aquí hay menores de
edad: tiene que poder responderse "¿qué se le mandó a esta persona y con qué
permiso?" sin adivinar.

## El orden de las comprobaciones no es casual

1. Kill switch · si está apagado, no se toca ni el modelo (no se gastan tokens
   en mensajes que no van a salir).
2. Consentimiento · antes de redactar, por lo mismo.
3. Redacción.
4. Envío.

Un simulacro (`simulacro=True`) hace todo menos el paso 4.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from html import escape
from typing import Optional

from sqlalchemy.orm import Session as DBSession

from app.config import get_settings
from app.db.models import OutreachLog, User
from app.services import brand, plantilla_correo
from app.services.consent_service import can_send_communications
from app.services.outreach_service import Motivo
from app.services.outreach_writer import Mensaje, redactar

logger = logging.getLogger(__name__)

# Valores de OutreachLog.resultado
ENVIADO = "enviado"
SIN_CONSENTIMIENTO = "sin_consentimiento"
FALLO_ENVIO = "fallo_envio"
SIMULACRO = "simulacro"
APAGADO = "apagado"


@dataclass(frozen=True)
class Resultado:
    resultado: str
    detalle: Optional[str] = None
    mensaje: Optional[Mensaje] = None


def _html(nombre: Optional[str], mensaje: Mensaje, destino: str) -> str:
    base = get_settings().frontend_base_url.rstrip("/")
    return plantilla_correo.armar(
        titulo=f"Hola, {nombre.split(' ')[0]}" if nombre else "Hola",
        parrafos=[escape(mensaje.cuerpo).replace("\n", "<br/>")],
        boton=mensaje.cta,
        enlace=f"{base}{destino}",
        pie="Recibes este mensaje porque aceptaste que te acompañemos en tu proceso. Puedes dejar de "
        f'recibirlos cuando quieras desde <a href="{base}/preferencias" style="color:{brand.INDIGO};">'
        "tus preferencias</a>.",
    )


def _registrar(
    db: DBSession,
    user: User,
    motivo: Motivo,
    resultado: str,
    *,
    canal: str = "email",
    mensaje: Optional[Mensaje] = None,
    detalle: Optional[str] = None,
) -> OutreachLog:
    fila = OutreachLog(
        user_id=user.id,
        motivo=motivo.clave,
        canal=canal,
        resultado=resultado,
        asunto=motivo.asunto,
        cuerpo=mensaje.cuerpo if mensaje else None,
        es_plantilla=mensaje.es_plantilla if mensaje else None,
        detalle=detalle,
    )
    db.add(fila)
    db.commit()
    return fila


def enviar(
    db: DBSession,
    user: User,
    motivo: Motivo,
    *,
    simulacro: bool = False,
) -> Resultado:
    """Manda el acompañamiento a una persona · nunca lanza.

    Un fallo con un destinatario no puede tumbar la corrida entera: son cientos
    de personas y un correo rebotado es normal.
    """
    settings = get_settings()

    # 1 · Kill switch. Antes que nada, para no gastar tokens en algo que no sale.
    if not simulacro and not settings.outreach_enabled:
        _registrar(db, user, motivo, APAGADO, detalle="outreach_enabled=false")
        return Resultado(APAGADO, "El envío está apagado por configuración")

    # 2 · Consentimiento · el gate que llevaba desde el 05-08 sin que nadie lo
    # llamara. Cubre menores sin consentimiento parental (fail-closed: sin fecha
    # de nacimiento se asume menor).
    puede, motivo_no = can_send_communications(user)
    if not puede:
        _registrar(db, user, motivo, SIN_CONSENTIMIENTO, detalle=motivo_no)
        return Resultado(SIN_CONSENTIMIENTO, motivo_no)

    # 3 · Redacción · cae en plantilla determinista si el modelo falla.
    mensaje = redactar(motivo, nombre=user.name, user_id=str(user.id), db=db)

    if simulacro:
        _registrar(db, user, motivo, SIMULACRO, mensaje=mensaje)
        return Resultado(SIMULACRO, mensaje=mensaje)

    # 4 · Envío. El aviso en la app es best-effort: que falle no invalida el
    # correo, que es el canal que trae de vuelta a quien no ha entrado.
    try:
        from app.services.email_service import send_email

        envio = send_email(
            to=user.email,
            subject=motivo.asunto,
            html_body=_html(user.name, mensaje, motivo.destino),
            text_body=f"{mensaje.cuerpo}\n\n{mensaje.cta}: "
            f"{get_settings().frontend_base_url.rstrip('/')}{motivo.destino}",
        )
    except Exception as exc:  # pragma: no cover · defensivo
        _registrar(db, user, motivo, FALLO_ENVIO, mensaje=mensaje, detalle=str(exc)[:255])
        return Resultado(FALLO_ENVIO, str(exc))

    if not envio.delivered:
        _registrar(
            db, user, motivo, FALLO_ENVIO, mensaje=mensaje, detalle=envio.reason
        )
        return Resultado(FALLO_ENVIO, envio.reason)

    try:
        from app.services.notifications_service import create_notification

        create_notification(
            db,
            user_id=user.id,
            type="outreach.nudge",
            title=motivo.asunto,
            body=mensaje.cuerpo,
            # J-4 · la campana navega con `navigate_to` (`NotificationBell`):
            # con solo `href` el aviso se veía pero tocarlo no llevaba a nada.
            # `href` se deja por los avisos que ya están guardados así.
            data={"navigate_to": motivo.destino, "href": motivo.destino, "motivo": motivo.clave},
        )
    except Exception as exc:  # pragma: no cover · best-effort
        logger.warning("RM-1 · aviso in-app falló · %s", exc)

    _registrar(db, user, motivo, ENVIADO, mensaje=mensaje)
    return Resultado(ENVIADO, mensaje=mensaje)
