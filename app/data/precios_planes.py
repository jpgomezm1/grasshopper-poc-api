"""Los precios de los planes que se pueden comprar · UN solo sitio (pantalla de pago, 29-11).

**PROVISIONALES.** Son los precios de ejemplo que puso JP el 2026-11-29 para
construir la pantalla de pago mientras Verónica define D-8 (precio por plan y
por grado). Cuando ella los defina se cambian AQUÍ y en ningún otro lado: el
front los lee de `GET /planes/oferta` y no tiene ninguno escrito.

Mientras `PROVISIONAL` sea True, la pantalla de pago muestra el sello "Precio
de ejemplo". Ponerlo en False cuando los precios sean los reales.

La duración NO está aquí: es la misma que usa la agencia al activar a mano
(`MESES_POR_DEFECTO` y `MESES_PROFESIONAL` en `app/api/v1/admin_planes.py`),
para que un plan comprado y uno activado por un asesor duren lo mismo.
"""
from __future__ import annotations

from typing import Dict

# Precios de ejemplo de JP 29-11 hasta que Verónica defina D-8.
PROVISIONAL = True

MONEDA = "COP"

# Pesos colombianos, valor total que paga la familia por el periodo del plan.
PRECIOS_PLANES: Dict[str, int] = {
    "pago": 490_000,
    "vip": 1_290_000,
}

# El nombre que ve la persona.
NOMBRE_PLAN: Dict[str, str] = {
    "pago": "Pago",
    "vip": "VIP",
}
