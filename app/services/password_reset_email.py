"""Correo de recuperación de contraseña · S5-09 (2026-11-27).

`POST /auth/forgot-password` generaba el token y el enlace, respondía
"recibirás instrucciones…" y **no mandaba nada**: su docstring decía literal
"simulates sending it". En la validación del 26-11 Sandra lo pidió tres veces y
quedó por fuera de su cuenta (*"me dijo que me iba a enviar un correo y nunca me
llegó, lo hice tres veces"*).

Mismo criterio que `welcome_email`: estilo en línea (los clientes de correo no
soportan CSS moderno), colores de `brand.py`, y sin prometer nada.
"""
from __future__ import annotations

import logging
from typing import Optional

from app.db.models import User
from app.services import brand, email_service

logger = logging.getLogger(__name__)

ASUNTO = "Recupera tu contraseña de Mentoring"
HORAS_VALIDEZ = 1  # igual que `password_reset_expires` en auth.forgot_password


def _primer_nombre(user: User) -> Optional[str]:
    nombre = (getattr(user, "name", None) or "").strip()
    return nombre.split()[0] if nombre else None


def construir_html(user: User, enlace: str) -> str:
    nombre = _primer_nombre(user)
    saludo = f"Hola, {nombre}." if nombre else "Hola."
    return f"""\
<div style="margin:0;padding:32px 16px;background:{brand.CREMA};
            font-family:Lato,Helvetica,Arial,sans-serif;color:{brand.TINTA};">
  <div style="max-width:520px;margin:0 auto;background:{brand.BLANCO};
              border:1px solid {brand.BORDE};border-radius:12px;padding:32px;">
    <p style="margin:0 0 20px;font-size:20px;font-weight:700;color:{brand.NARANJA_HONDO};">Mentoring</p>
    <p style="margin:0 0 12px;font-size:16px;">{saludo}</p>
    <p style="margin:0 0 20px;font-size:15px;line-height:1.6;">
      Pediste recuperar tu contraseña. Para crear una nueva, abre este enlace
      (sirve durante {HORAS_VALIDEZ} hora):
    </p>
    <p style="margin:0 0 24px;">
      <a href="{enlace}" style="display:inline-block;background:{brand.NARANJA};color:{brand.TINTA};
         text-decoration:none;font-weight:700;padding:12px 20px;border-radius:10px;">
        Crear una contraseña nueva
      </a>
    </p>
    <p style="margin:0 0 8px;font-size:13px;color:{brand.GRIS};line-height:1.5;">
      Si el botón no abre, copia esta dirección en tu navegador:<br/>
      <span style="word-break:break-all;">{enlace}</span>
    </p>
    <p style="margin:16px 0 0;font-size:13px;color:{brand.GRIS};">
      Si no lo pediste tú, ignora este correo: tu contraseña no cambia.
    </p>
  </div>
</div>"""


def construir_texto(user: User, enlace: str) -> str:
    nombre = _primer_nombre(user)
    return (
        f"{'Hola, ' + nombre + '.' if nombre else 'Hola.'}\n\n"
        f"Para crear una contraseña nueva en Mentoring abre este enlace "
        f"(sirve durante {HORAS_VALIDEZ} hora):\n{enlace}\n\n"
        "Si no lo pediste tú, ignora este correo."
    )


def enviar(user: User, enlace: str) -> email_service.EmailSendResult:
    """Best-effort · si el proveedor falla, el token ya quedó creado y se registra el fallo."""
    resultado = email_service.send_email(
        to=user.email,
        subject=ASUNTO,
        html_body=construir_html(user, enlace),
        text_body=construir_texto(user, enlace),
    )
    # Solo el id y el resultado · NUNCA el correo completo ni el token.
    logger.info(
        "auth.forgot_password.email user_id=%s provider=%s delivered=%s reason=%s",
        str(user.id), resultado.provider, resultado.delivered, resultado.reason,
    )
    return resultado
