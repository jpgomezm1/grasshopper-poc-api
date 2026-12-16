"""Fechas que el backend escribe como TEXTO para una persona, en hora de Colombia.

La API entrega las fechas en UTC y el navegador las muestra en la hora de quien
mira (ver `app/core/json_utc.py`). Pero hay textos que el backend arma solo
("agendó una sesión para el 29/11/2026 15:00", "Ya tienes este plan hasta el…",
el correo de la invitación) y ahí no hay navegador que convierta: con
`strftime` sobre la hora guardada (UTC) la sesión de las 10 a. m. decía 15:00 y
cerca de la medianoche la fecha se corría un día.

Colombia no tiene horario de verano, así que basta un desfase fijo de -5 h; no
se usa `zoneinfo` porque en Windows depende del paquete `tzdata`.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

COLOMBIA = timezone(timedelta(hours=-5), "COT")


def en_colombia(momento: datetime) -> datetime:
    """El mismo instante, expresado en hora de Colombia.

    Una fecha sin zona se entiende como UTC, que es como la guarda la base.
    """
    if momento.tzinfo is None:
        momento = momento.replace(tzinfo=timezone.utc)
    return momento.astimezone(COLOMBIA)


def hora_para_leer(momento: datetime) -> str:
    """«3:05 p. m.», como la muestran las pantallas."""
    h = en_colombia(momento)
    return f"{h.hour % 12 or 12}:{h.minute:02d} {'a. m.' if h.hour < 12 else 'p. m.'}"
