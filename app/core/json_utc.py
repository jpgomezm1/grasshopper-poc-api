"""Toda fecha-hora que sale por la API lleva su zona (UTC).

Por qué existe: la base guarda las horas con `datetime.utcnow()`, sin zona
(columnas `timestamp without time zone`), y la API las devolvía así:
`"2026-11-29T15:00:00"`. El navegador lee una fecha-hora ISO sin zona como
hora LOCAL, así que en Colombia (UTC-5) cada "Última actividad", "Cacheado a
las…" o "Pagado el…" salía cinco horas adelantada.

Por qué aquí y no en cada esquema: las fechas salen por tres caminos
distintos y hay que cubrirlos todos de una vez:

1. modelos de Pydantic (`response_model`), que las serializa pydantic-core;
2. diccionarios armados a mano con objetos `datetime` (FastAPI los pasa por
   `jsonable_encoder`);
3. diccionarios con la fecha ya convertida a texto con `.isoformat()`
   (casi un centenar de sitios en `api/` y `services/`).

Los tres terminan como texto en el contenido que recibe la clase de
respuesta, así que la corrección se hace en un solo punto: justo antes de
convertir a JSON se le agrega `Z` a todo texto que sea EXACTAMENTE una
fecha-hora ISO 8601 sin zona. Lo que ya trae zona (`Z`, `+00:00`), las
fechas sin hora (`2026-11-29`) y cualquier otro texto no se tocan.

Es seguro tratar toda fecha-hora sin zona como UTC porque en el backend no se
guarda ninguna hora local: todo sale de `utcnow()`, y el front manda las
fechas con `toISOString()` (UTC) o, en el plan del estudiante, con la hora
ya pensada en UTC.

Las respuestas `JSONResponse` construidas a mano dentro de un endpoint no
pasan por la clase por defecto; para esas se usa `UTCJSONResponse`
directamente.
"""

from __future__ import annotations

import re
from typing import Any

from fastapi.responses import JSONResponse

# Fecha-hora completa sin zona: "2026-11-29T15:00", "…T15:00:07",
# "…T15:00:07.123456". `fullmatch` exige que sea el texto entero, para no
# tocar una frase que mencione una fecha.
_FECHA_HORA_SIN_ZONA = re.compile(
    r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?"
)


def _es_fecha_hora_sin_zona(texto: str) -> bool:
    # Filtro barato antes de la expresión regular: la lista de /ofertas trae
    # miles de textos y casi ninguno es una fecha.
    n = len(texto)
    if n < 16 or n > 26 or texto[10] != "T" or texto[4] != "-":
        return False
    return _FECHA_HORA_SIN_ZONA.fullmatch(texto) is not None


def marcar_utc(contenido: Any) -> Any:
    """Devuelve `contenido` con cada fecha-hora sin zona terminada en `Z`.

    Recorre diccionarios y listas (no cambia las llaves). Lo que no es texto,
    lista o diccionario se devuelve igual.
    """
    if isinstance(contenido, str):
        return contenido + "Z" if _es_fecha_hora_sin_zona(contenido) else contenido
    if isinstance(contenido, dict):
        return {llave: marcar_utc(valor) for llave, valor in contenido.items()}
    if isinstance(contenido, (list, tuple)):
        return [marcar_utc(valor) for valor in contenido]
    return contenido


class UTCJSONResponse(JSONResponse):
    """`JSONResponse` que entrega las fechas-hora en UTC explícito.

    Es la clase por defecto de la app (`FastAPI(default_response_class=…)`).
    """

    def render(self, content: Any) -> bytes:
        return super().render(marcar_utc(content))
