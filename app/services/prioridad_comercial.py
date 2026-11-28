"""La prioridad de cada institución en 3 niveles, como la pidió la agencia · S5-28.

Verónica (26-11 [55:46]): *"otra columna como de los preferidos uno, los
preferidos dos… que los uno sean los primeros que salgan"*. Sandra propuso
estrellas 3 / 2 / 1 [56:11]. Y el caso que la motivó [01:08:05]: *"me está sacando
Roehampton University, que yo casi ni trabajo con ellos… sácame los que más
necesito promover"*. O sea, tres niveles, y el 3 es para bajar, no para subir:

  - Prioridad 1 · sale primero (★★★)
  - Prioridad 2 · normal (★★)
  - Prioridad 3 · casi no trabajamos con ellos, sale después (★)
  - Sin priorizar · neutro: cuenta igual que la prioridad 2.

## Por qué se guarda en la escala 1-10 de siempre

`programs.priority` ya existía (A8) con 1-10, ya la suma el puntaje del
recomendador (`priority × 0.09`) y ya ordena `/v1/ofertas`. Cambiarle la escala
obligaba a reescribir ese contrato y sus pruebas sin ganar nada. Esta función es
la ÚNICA traducción entre los dos mundos: el panel escribe con `VALOR_POR_NIVEL`
y todo lo que lee usa `nivel()`.

"Sin priorizar" (NULL) **no** es prioridad baja: hoy las 2.508 fichas están en
NULL, y si contara como la más baja, priorizar una sola institución hundiría al
resto del catálogo.
"""
from __future__ import annotations

from typing import Any, Optional

PRIORIDAD_1 = 1
PRIORIDAD_2 = 2
PRIORIDAD_3 = 3

# Lo que escribe el panel en `programs.priority` para cada nivel.
VALOR_POR_NIVEL = {PRIORIDAD_1: 10, PRIORIDAD_2: 6, PRIORIDAD_3: 2}


def nivel(priority: Any) -> Optional[int]:
    """1, 2, 3 o None (sin priorizar). Rangos, no valores exactos: lo que haya
    cargado un import o un script con otro número cae en su nivel natural."""
    if not isinstance(priority, int) or isinstance(priority, bool):
        return None
    if not 1 <= priority <= 10:
        return None  # fuera de rango: se ignora, como en el puntaje (A8)
    if priority >= 8:
        return PRIORIDAD_1
    if priority >= 4:
        return PRIORIDAD_2
    return PRIORIDAD_3


# El valor que cuenta como "sin priorizar" donde hace falta un número: en el
# orden del catálogo y en el puntaje. Cae entre la prioridad 2 (6) y la 3 (2),
# así la 3 queda DEBAJO de lo no priorizado, que es para lo que la pidieron.
NEUTRO = 5
# Peso por punto sobre el neutro en el puntaje del recomendador. Con 10 suma
# 0.9, el mismo techo que tenía A8: la prioridad desempata entre opciones
# parecidas, no le gana a un encaje claro con la persona.
PESO_EN_PUNTAJE = 0.18


def ajuste_de_puntaje(priority: Any) -> float:
    """Lo que suma (o resta) la prioridad al puntaje heurístico del catálogo."""
    if nivel(priority) is None:
        return 0.0
    return (priority - NEUTRO) * PESO_EN_PUNTAJE


SIN_PRIORIZAR = "sin"


def filtro_sql(columna: Any, nivel_pedido: Any):
    """La condición SQL para filtrar el panel por nivel · mismos rangos que `nivel()`.

    `nivel_pedido`: 1, 2, 3 o "sin". Devuelve None si no es ninguno de esos.
    """
    from sqlalchemy import and_, or_

    rangos = {PRIORIDAD_1: (8, 10), PRIORIDAD_2: (4, 7), PRIORIDAD_3: (1, 3)}
    if str(nivel_pedido) == SIN_PRIORIZAR:
        return or_(columna.is_(None), columna < 1, columna > 10)
    try:
        lo, hi = rangos[int(nivel_pedido)]
    except (KeyError, TypeError, ValueError):
        return None
    return and_(columna >= lo, columna <= hi)


def orden(nivel_prioridad: Optional[int]) -> int:
    """Clave de orden: 0 primero. Sin priorizar va con la prioridad 2."""
    return {PRIORIDAD_1: 0, PRIORIDAD_2: 1, None: 1, PRIORIDAD_3: 2}.get(nivel_prioridad, 1)
