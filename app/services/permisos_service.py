"""Qué puede usar un usuario · plan (D-1) × grado × la matriz de `app/data/permisos.py` (D-2).

Una sola pregunta y una sola función: `permisos(db, user)`. El front la lee por
`GET /me/permisos` para mostrar candados (D-4) y el backend la usa para negar
(D-3). Ninguno de los dos decide por su cuenta.

Cada función y cada test dice si se puede usar y, si no, por qué:

- `plan`               · su plan no lo incluye (`plan_requerido` dice cuál sí).
- `no_es_de_su_grado`  · existe, pero no es de su etapa (D1: cada grado ve lo suyo).
- `no_disponible`      · el demo lo pide y todavía no existe en la plataforma.

## Tests: recomendados, no encerrados (2026-12-07)

Probando el flujo de 9°, AH quiso llenar un test que no era de su grado y se
encontró con "Esto llega más adelante en tu camino". La lista de cada grado
(`TESTS_POR_TRAMO`) pasa a ser la de los RECOMENDADOS, la que arma su ruta, y
deja de ser una llave: cualquier estudiante puede hacer cualquier test que su
plan incluya. El plan sigue mandando (un gratis solo tiene su test gratis).

Solo quedan cerrados por grado los instrumentos hechos para UN grado
(`gradeRoutes`: el re-chequeo de 12°, que pregunta por una decisión que en 9°
no existe, y las habilidades blandas de 10°). Eso no es la matriz: es el
instrumento, y ya lo hace cumplir el submit con `disponible_para_grado`.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Optional

from app.data import permisos as matriz
from app.services import plan_service


@dataclass(frozen=True)
class Acceso:
    permitido: bool
    motivo: Optional[str] = None          # plan · no_es_de_su_grado · no_disponible
    plan_requerido: Optional[str] = None


@dataclass
class Permisos:
    plan: str
    origen: str
    tramo: Optional[str]
    funciones: Dict[str, Acceso] = field(default_factory=dict)
    tests: Dict[str, Acceso] = field(default_factory=dict)
    ingles: Acceso = field(default_factory=lambda: Acceso(False))
    # 2026-11-27 · los tests que su plan gratis sí incluye (con su lectura) ·
    # vacío si no es gratis o no se sabe su grado. Ver `TESTS_GRATIS_POR_TRAMO`.
    tests_gratis: tuple = ()
    # Los tests de su grado, en el orden de la matriz · los que arman su ruta.
    # Los demás se pueden hacer igual; el front los muestra aparte.
    tests_recomendados: tuple = ()


def tramo_de(user: Any) -> Optional[str]:
    """La ruta de la malla (grado_9…12, profesional) o None si no se sabe."""
    from app.api.v1.onboarding_chat import _hechos_del_usuario
    from app.data import onboarding_hechos as catalogo

    hechos = _hechos_del_usuario(user)
    if not hechos.get("grade") and getattr(user, "grade", None):
        hechos["grade"] = str(user.grade)
    # QA 2026-12-21 #9 · un estudiante con grado de colegio en su cuenta (lo pone el
    # colegio o la siembra) pero sin la etapa de la conversación inicial quedaba sin
    # ruta, y sin ruta no hay tests gratis: el plan gratis no podía hacer ninguno. Un
    # grado de colegio ya dice que está en el colegio.
    if not hechos.get("life_stage") and getattr(user, "grade", None):
        hechos["life_stage"] = "high_school"
    return catalogo.ruta(hechos)


def _alcanza(plan: str, requerido: str) -> bool:
    return matriz.ORDEN_PLAN.get(plan, 0) >= matriz.ORDEN_PLAN[requerido]


def _todos_los_tests() -> tuple:
    vistos: list = []
    for ids in matriz.TESTS_POR_TRAMO.values():
        for t in ids:
            if t not in vistos:
                vistos.append(t)
    return tuple(vistos)


def _instrumento_sirve_en(test_id: str, tramo: Optional[str]) -> bool:
    """¿El instrumento sirve en este tramo? Solo mira `gradeRoutes` del test.

    Es la misma regla que aplica el submit (`disponible_para_grado`); aquí se
    repite la pregunta para que el candado del front y la respuesta del back
    digan lo mismo, no para decidir distinto.
    """
    from app.data.vocational_tests import disponible_para_grado, get_test_by_id

    test = get_test_by_id(test_id)
    if not test:
        return True
    grado = None
    if tramo and tramo.startswith("grado_"):
        grado = tramo.split("_", 1)[1]
    return disponible_para_grado(test, grado)


def permisos(db: Any, user: Any) -> Permisos:
    from app.db.models import UserRole

    p = plan_service.plan_vigente(db, user)
    tramo = tramo_de(user) if user.role == UserRole.STUDENT else None
    # Quien no es estudiante (equipo, colegio, acudiente) no se filtra por grado.
    sin_filtro_de_grado = user.role != UserRole.STUDENT or tramo is None
    resultado = Permisos(plan=p.plan, origen=p.origen, tramo=tramo)

    for clave, spec in matriz.FUNCIONES.items():
        requerido = spec["plan"]
        if clave in matriz.NO_DISPONIBLE:
            acceso = Acceso(False, "no_disponible", requerido)
        elif not _alcanza(p.plan, requerido):
            acceso = Acceso(False, "plan", requerido)
        elif (
            not sin_filtro_de_grado
            and clave in matriz.FUNCION_SOLO_EN_TRAMOS
            and tramo not in matriz.FUNCION_SOLO_EN_TRAMOS[clave]
        ):
            acceso = Acceso(False, "no_es_de_su_grado", requerido)
        else:
            acceso = Acceso(True)
        resultado.funciones[clave] = acceso

    puede_tests = _alcanza(p.plan, matriz.FUNCIONES["tests"]["plan"])
    de_su_grado = matriz.TESTS_POR_TRAMO.get(tramo, ()) if tramo else ()
    if not puede_tests and tramo:
        resultado.tests_gratis = tuple(
            t for t in matriz.TESTS_GRATIS_POR_TRAMO.get(tramo, ()) if t in de_su_grado
        )
    resultado.tests_recomendados = tuple(de_su_grado)
    for test_id in _todos_los_tests():
        # Ver "Tests: recomendados, no encerrados" arriba · la matriz ya no
        # cierra; solo el instrumento hecho para un grado.
        if not sin_filtro_de_grado and not _instrumento_sirve_en(test_id, tramo):
            resultado.tests[test_id] = Acceso(False, "no_es_de_su_grado", "pago")
        elif not puede_tests and test_id not in resultado.tests_gratis:
            resultado.tests[test_id] = Acceso(False, "plan", "pago")
        else:
            resultado.tests[test_id] = Acceso(True)

    # El inglés tampoco se cierra por grado: en 9° no es parte de su ruta
    # (`INGLES_EN_TRAMOS` lo sigue diciendo, y la guía lo lee de ahí), pero si
    # quiere medirse, puede.
    if not puede_tests:
        resultado.ingles = Acceso(False, "plan", "pago")
    else:
        resultado.ingles = Acceso(True)
    return resultado


def ingles_en_su_ruta(p: Permisos) -> bool:
    """¿El inglés es parte de SU ruta? Distinto de poder hacerlo (`p.ingles`).

    Desde el 2026-12-07 cualquiera puede medirse, pero a 9° no se le pone como
    paso ni se le escribe para recordárselo: no es de su momento.
    """
    return p.tramo is None or p.tramo in matriz.INGLES_EN_TRAMOS


def puede(db: Any, user: Any, funcion: str) -> Acceso:
    """Atajo para el bloqueo en el backend (D-3)."""
    return permisos(db, user).funciones[funcion]


def puede_lectura(db: Any, user: Any, test_id: Optional[str] = None) -> Acceso:
    """La lectura de un test · la del plan, o la de uno de SUS tests gratis."""
    p = permisos(db, user)
    acceso = p.funciones["lectura_tests"]
    if acceso.permitido or (test_id and test_id in p.tests_gratis):
        return Acceso(True)
    return acceso


def puede_test(db: Any, user: Any, test_id: str) -> Acceso:
    """Atajo para el bloqueo en el backend (D-3). Un test fuera de la matriz no se bloquea."""
    return permisos(db, user).tests.get(test_id, Acceso(True))


# ---------------------------------------------------------------------------
# Pantalla de pago (2026-11-29) · qué incluye cada plan, para SU etapa
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ItemDelPlan:
    clave: str
    nombre: str
    # El plan mínimo que lo abre · para marcar lo que es solo de VIP.
    plan: str
    # El demo lo pide y todavía no existe (`NO_DISPONIBLE`) · se muestra "pronto".
    pronto: bool = False


def _nombre_test(test_id: str) -> str:
    from app.data.vocational_tests import get_test_by_id

    t = get_test_by_id(test_id) or {}
    return t.get("shortName") or t.get("name") or test_id


def _lista(nombres: list) -> str:
    if len(nombres) <= 1:
        return "".join(nombres)
    return ", ".join(nombres[:-1]) + " y " + nombres[-1]


def incluye(plan: str, tramo: Optional[str]) -> list:
    """Lo que `plan` abre por encima del gratis, para la etapa `tramo`.

    Sale de la misma matriz que decide los candados (`app/data/permisos.py`):
    si Verónica mueve una función de plan o de grado, la pantalla de pago lo
    refleja sola. Nada de esto se escribe a mano en el front.
    """
    items: list = []
    de_su_grado = matriz.TESTS_POR_TRAMO.get(tramo, ()) if tramo else _todos_los_tests()
    for clave, spec in matriz.FUNCIONES.items():
        requerido = spec["plan"]
        if requerido == "gratis" or not _alcanza(plan, requerido):
            continue
        if tramo and clave in matriz.FUNCION_SOLO_EN_TRAMOS and tramo not in matriz.FUNCION_SOLO_EN_TRAMOS[clave]:
            continue
        nombre = spec["nombre"]
        if clave == "tests" and de_su_grado:
            nombre = f"{nombre}: {_lista([_nombre_test(t) for t in de_su_grado])}"
        items.append(ItemDelPlan(clave, nombre, requerido, clave in matriz.NO_DISPONIBLE))
        if clave == "tests" and (tramo is None or tramo in matriz.INGLES_EN_TRAMOS):
            items.append(ItemDelPlan("ingles", "Test de inglés", requerido))
    return items
