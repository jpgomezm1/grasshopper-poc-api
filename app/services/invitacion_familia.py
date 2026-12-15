"""El enlace con el que papá o mamá invita a su hijo (entrada por público, 2026-12-15).

Quien llena el perfil gratis como papá o mamá no crea una cuenta: el registro
solo crea estudiantes, y la cuenta tiene que ser de quien va a decidir. Al
terminar recibe un enlace para mandárselo a su hijo, que se registra con lo que
la familia ya contó (ver `bot_gratuito_traspaso.perfil_de`).

## Por qué el token va firmado y no es el id del prospecto

El id ya viaja al navegador, pero solo sirve dos horas (X-5). Este enlace se
manda por WhatsApp y puede abrirse días después, así que necesita una llave
propia: el id más una firma que solo el servidor sabe hacer. No se guarda nada
nuevo en la base y no se puede adivinar el de otra familia.

Sirve para UNA cuenta (la primera que lo usa, `converted_user_id`) y vence.
"""
from __future__ import annotations

import hashlib
import hmac
from datetime import datetime, timedelta
from typing import Any, Optional
from uuid import UUID

from app.config import get_settings
from app.db.models import BotConversation

VIGENCIA = timedelta(days=60)
_LARGO_FIRMA = 24


def _firma(lead_id: UUID) -> str:
    # El prefijo separa este uso de cualquier otra cosa firmada con la misma llave.
    mensaje = f"invitacion-familia:{lead_id.hex}".encode()
    llave = get_settings().jwt_secret_key.encode()
    return hmac.new(llave, mensaje, hashlib.sha256).hexdigest()[:_LARGO_FIRMA]


def crear(lead_id: UUID) -> str:
    return f"{lead_id.hex}{_firma(lead_id)}"


def prospecto_de(db: Any, token: Optional[str]) -> Optional[BotConversation]:
    """El prospecto de esa invitación, o None si no es válida, venció o no es de un papá."""
    token = (token or "").strip().lower()
    if len(token) != 32 + _LARGO_FIRMA or not token.isascii():
        return None
    try:
        lead_id = UUID(hex=token[:32])
    except ValueError:
        return None
    if not hmac.compare_digest(token[32:], _firma(lead_id)):
        return None
    lead = db.query(BotConversation).filter(BotConversation.id == lead_id).first()
    if lead is None:
        return None
    hechos = lead.hechos or {}
    if hechos.get("_fuente") != "bot_gratuito" or (hechos.get("respuestas") or {}).get("who") != "padre":
        return None
    if lead.created_at and datetime.utcnow() - lead.created_at > VIGENCIA:
        return None
    return lead
