"""Pasarelas de pago · ver `base.py` para la interfaz y cómo enchufar una real.

`obtener_pasarela()` es el único sitio que elige el proveedor. Lo decide la
variable de entorno `PASARELA_PROVEEDOR`:

- `simulada` (por defecto) · `PasarelaSimulada`, no cobra nada.
- `ninguna` · apaga la compra: `GET /planes/oferta` dice `pagos_activos=false`,
  `POST /me/pagos` responde 503 y el muro vuelve a ofrecer solo "Quiero que me
  contacten". Es el interruptor por si el pago simulado hay que cerrarlo sin
  desplegar (`heroku config:set PASARELA_PROVEEDOR=ninguna`).

Para un proveedor real: crear `wompi.py` (o el que sea) con una clase que
implemente `Pasarela`, y agregarla al diccionario de abajo.
"""
from __future__ import annotations

import os
from typing import Dict, Optional, Type

from app.services.pasarela.base import Pasarela
from app.services.pasarela.simulada import PasarelaSimulada

PASARELAS: Dict[str, Type[Pasarela]] = {
    "simulada": PasarelaSimulada,
}


def obtener_pasarela() -> Optional[Pasarela]:
    """La pasarela activa · None si la compra está apagada (`ninguna`)."""
    nombre = (os.getenv("PASARELA_PROVEEDOR") or "simulada").strip().lower()
    clase = PASARELAS.get(nombre)
    return clase() if clase else None
