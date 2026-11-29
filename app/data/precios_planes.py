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

# ---------------------------------------------------------------------------
# Subir de plan · el crédito por lo que ya pagó (auditoría de pagos 29-11, #1)
# ---------------------------------------------------------------------------
#
# Quien pagaba Pago ($490.000) y al minuto subía a VIP pagaba el VIP entero
# ($1.290.000): $1.780.000 por algo que vale $1.290.000. Con la pasarela real
# eso llega como reclamo o contracargo.
#
# **Regla definitiva** (JP, 29-11: deja de ser provisional; los PRECIOS siguen
# siendo de ejemplo, ver `PROVISIONAL`). Decidida por JP el 2026-11-29:
#
#   "prorrateo_por_dias" · se descuenta lo NO usado del plan Pago pagado:
#       crédito = precio pagado × días que le quedan / días totales del plan,
#       redondeado a pesos (el día empezado cuenta como no usado). El VIP
#       arranca hoy con su duración completa y el Pago queda cerrado (no vuelve
#       a regir si el VIP vence antes: ya se le devolvió en el descuento).
#   "ninguno" · sin descuento: el VIP cuesta el valor completo y el Pago vuelve
#       a regir si el VIP vence antes (lo de antes del 29-11).
#
# Solo cuenta lo pagado por la pasarela (tabla `pagos`). Un plan que da el
# colegio (licencia) o que activó la agencia a mano no genera crédito: no hay
# un precio pagado que prorratear (la agencia lo arregla a mano si hace falta).
CREDITO_AL_SUBIR = "prorrateo_por_dias"
