"""Correos que manda el equipo · invitación, recordatorio y contraseña temporal.

Los tres se armaban a mano (o no se armaban: el de la contraseña temporal
llamaba una función que no existía, así que nunca salió). Aquí comparten una
plantilla y una regla: **el resultado dice si el correo salió**. Sin proveedor
configurado `delivered` es False y quien llama se lo cuenta a la interfaz, en
vez de prometer un correo que nadie va a recibir.

Todo lo que escribe una persona (nombre del colegio, mensaje) va escapado.
La contraseña temporal viaja solo en el cuerpo: `email_service` no registra
cuerpos, y este módulo no registra nada.
"""
from __future__ import annotations

import logging
import time
from html import escape
from typing import Iterable, List, Optional, Tuple

from app.config import get_settings
from app.core.hora_colombia import en_colombia
from app.db.models import Invitation, School, User
from app.services import brand, email_service
from app.services.email_service import EmailSendResult

logger = logging.getLogger(__name__)

# (para, asunto, html, texto)
Correo = Tuple[str, str, str, str]

_ROL = {
    "student": "estudiante",
    "psychologist": "psicóloga o psicólogo",
    "parent": "acudiente",
    "school_admin": "administrador del colegio",
}


def hay_proveedor() -> bool:
    """False = modo sin correo: los envíos no salen y la interfaz debe decirlo."""
    return email_service.get_backend().name != "stub"


def _plantilla(parrafos: Iterable[str], boton: Optional[str] = None, enlace: Optional[str] = None) -> str:
    """`parrafos` llega ya escapado (puede traer <b>)."""
    cuerpo = "".join(
        f'<p style="margin:0 0 16px;font-size:15px;line-height:1.6;">{p}</p>' for p in parrafos
    )
    accion = ""
    if boton and enlace:
        url = escape(enlace, quote=True)
        accion = (
            f'<p style="margin:8px 0 24px;"><a href="{url}" style="display:inline-block;'
            f"background:{brand.MAGENTA};color:{brand.BLANCO};text-decoration:none;font-weight:700;"
            f'padding:12px 20px;border-radius:10px;">{escape(boton)}</a></p>'
            f'<p style="margin:0;font-size:13px;line-height:1.5;color:{brand.GRIS};">Si el botón no abre, '
            f'copia esta dirección en tu navegador:<br/><span style="word-break:break-all;">{url}</span></p>'
        )
    return (
        f'<div style="margin:0;padding:32px 16px;background:{brand.FONDO};'
        f'font-family:Lato,Helvetica,Arial,sans-serif;color:{brand.TINTA};">'
        f'<div style="max-width:520px;margin:0 auto;background:{brand.BLANCO};'
        f'border:1px solid {brand.BORDE};border-radius:12px;padding:32px;">'
        f"{brand.MARCA_CORREO}{cuerpo}{accion}</div></div>"
    )


def _saludo(nombre: Optional[str]) -> str:
    primero = (nombre or "").strip().split()
    return f"Hola, {primero[0]}." if primero else "Hola."


def solo_primer_nombre(nombre: Optional[str]) -> str:
    """Antes de aceptar, quien recibe la invitación puede no ser la familia (un
    correo mal escrito): le basta el primer nombre, no la identidad del menor."""
    primero = (nombre or "").strip().split()
    return primero[0] if primero else "un estudiante"


def invitacion(inv: Invitation, school: School, enlace: str, estudiante: Optional[str] = None) -> Correo:
    rol = _ROL.get(inv.role, "parte del equipo")
    vence = en_colombia(inv.expires_at).strftime("%d/%m/%Y")
    motivo = f"te invita a unirte a Mentoring como {rol}"
    if inv.role == "parent" and estudiante:
        motivo = f"te invita a seguir en Mentoring el proceso de {solo_primer_nombre(estudiante)}"
    html = _plantilla(
        [
            "Hola.",
            f"El equipo de <b>{escape(school.name)}</b> {escape(motivo)}.",
            f"Activa tu cuenta antes del {vence}.",
            "Si no esperabas este correo, puedes ignorarlo.",
        ],
        "Activar mi cuenta",
        enlace,
    )
    texto = (
        f"Hola.\n\nEl equipo de {school.name} {motivo}. Activa tu cuenta antes del {vence}: {enlace}\n\n"
        "Si no esperabas este correo, puedes ignorarlo."
    )
    return inv.email, f"Invitación de {school.name} · Mentoring", html, texto


def recordatorio(user: User, school: School, mensaje: Optional[str]) -> Correo:
    enlace = f"{get_settings().frontend_base_url.rstrip('/')}/home"
    texto_libre = (mensaje or "").strip()
    parrafos = [
        escape(_saludo(user.name)),
        f"Desde <b>{escape(school.name)}</b> te recordamos que tu proceso en Mentoring sigue abierto. "
        "Puedes retomarlo donde lo dejaste.",
    ]
    if texto_libre:
        parrafos.append(escape(texto_libre).replace("\n", "<br/>"))
    texto = (
        f"{_saludo(user.name)}\n\nDesde {school.name} te recordamos que tu proceso en Mentoring sigue abierto. "
        f"Puedes retomarlo donde lo dejaste: {enlace}\n"
        + (f"\n{texto_libre}\n" if texto_libre else "")
    )
    return user.email, "Tu proceso en Mentoring te espera", _plantilla(parrafos, "Continuar", enlace), texto


def contrasena_temporal(user: User, contrasena: str) -> Correo:
    enlace = f"{get_settings().frontend_base_url.rstrip('/')}/login"
    html = _plantilla(
        [
            escape(_saludo(user.name)),
            "El equipo de Mentoring te creó una contraseña temporal:",
            f'<b style="font-family:monospace;font-size:17px;">{escape(contrasena)}</b>',
            "Entra con ella y cámbiala por una tuya. La anterior ya no funciona.",
        ],
        "Entrar a Mentoring",
        enlace,
    )
    texto = (
        f"{_saludo(user.name)}\n\nEl equipo de Mentoring te creó una contraseña temporal: {contrasena}\n\n"
        f"Entra con ella en {enlace} y cámbiala por una tuya. La anterior ya no funciona."
    )
    return user.email, "Tu contraseña temporal de Mentoring", html, texto


def enviar(correo: Correo) -> EmailSendResult:
    """Manda uno · nunca levanta: un proveedor caído no puede tumbar la acción."""
    para, asunto, html, texto = correo
    try:
        return email_service.send_email(to=para, subject=asunto, html_body=html, text_body=texto)
    except Exception as exc:  # noqa: BLE001
        # Solo el tipo del error: el mensaje podría traer el cuerpo del correo.
        logger.warning("correos_equipo · no salió el correo · %s", type(exc).__name__)
        return EmailSendResult(provider="error", delivered=False, reason="error")


def enviar_varios(correos: List[Correo]) -> None:
    """Para segundo plano · sin prisa: el proveedor acepta pocos envíos por segundo."""
    for i, correo in enumerate(correos):
        if i and hay_proveedor():
            time.sleep(0.5)
        enviar(correo)
