"""El avance de un estudiante · UNA cifra para toda la app (29-11-2026).

## Por qué existe

La auditoría del 29-11 encontró al mismo estudiante con **cuatro** avances
distintos: 20 % en el portal del colegio, 30 % para el acudiente, 17 % en su
propio Journey y 10 % en el resumen descargable. Eran cuatro fórmulas que
nadie había cruzado:

- colegio (`school_panel_service.compute_completion_pct`): onboarding 20 +
  12 por test (tope 5) + perfil IA 12 + oferta guardada 4 + reporte 4;
- acudiente (`school_admin_service.list_children_for_parent`): onboarding 30
  (15 si va a medias) + 12,5 por test (tope 50) + perfil IA 20;
- CRM y score de leads (`student_lead_scoring._journey_progress_ratio`):
  pasos del wizard viejo / 12;
- resumen (`profileUtils.calculateCompleteness`, en el navegador): campos del
  onboarding viejo 40 + inglés 20 + tests 25 + rutas 15.

Un rector y un papá comparan pantallas y el número no cuadra: le quita
credibilidad a todo el tablero.

## La fórmula · la escalera del propio estudiante

Se adopta la del Journey del estudiante (`journey-compass/src/lib/nextStep.ts`,
`progresoDelJourney`), por tres razones:

1. **Es la que el estudiante ya ve** y la que le dice qué sigue: la barra y
   el botón "tu siguiente paso" salen de los mismos pasos, así que no se
   pueden contradecir.
2. **Se explica en una frase**: *"de los pasos de su proceso, cuántos ha
   hecho"*. Todos pesan lo mismo; no hay pesos que defender (¿por qué el
   perfil IA vale 12 y el reporte 4?).
3. **Respeta su grado**: a uno de 9° no se le cuenta el inglés (no le toca) y
   cada grado cuenta SUS tests, los de la matriz de `app/data/permisos.py`.
   Las otras fórmulas contaban cualquier test y premiaban cosas que el
   estudiante no tiene por qué hacer (guardar una oferta, bajar un PDF).

Los pasos que cuentan, todos con el mismo peso:

    1. Terminó el onboarding (contarnos quién es).
    2. Cada test de su grado (p. ej. 11°: iStrong, MBTI, Big Five).
       Si todavía no sabemos su grado: "primer test" (≥1) y "otro test" (≥3).
    3. El test de inglés, si es de su grado (10° en adelante, o grado
       desconocido).
    4. Tiene al menos una ruta activa.

    avance = pasos hechos / pasos que le tocan · redondeado a entero.

Ejemplo para un rector: estudiante de 11° con el onboarding hecho y nada más
→ 1 de 6 pasos → 17 %.

Lo que NO cuenta, a propósito (igual que en el front): la hoja de vida (no
sabemos si la armó; un avance clavado en 83 % para siempre se lee como
error) y los extras de cada grado (videos, práctica, programas), que son
opcionales.

El candado del plan no cambia el total: un test con candado sigue siendo un
paso de su proceso, todavía no hecho. Así el número no depende de quién lo
mire.

## Quién lo usa

El dashboard del estudiante (`GET /me/dashboard` → `avance`), el portal del
colegio (`completion_pct` de la lista, el detalle, el CSV y la clasificación
no iniciado / en progreso / completado / perdido), el panel del acudiente
(`progress_pct`), el CRM y el score de leads (`journey_progress` = avance/100).
El front deja de calcularlo: `progresoDelJourney` lee `avance.porcentaje`
cuando el backend lo manda.

Si cambias un paso, cámbialo aquí Y en `nextStep.ts` (la escalera que pinta
el mapa): `tests/test_avance_unico.py` compara las cifras de los cuatro
portales para el mismo estudiante.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Set
from uuid import UUID

from sqlalchemy import func
from sqlalchemy.orm import Session as DBSession

from app.db.models import (
    OnboardingStatus,
    Route,
    RouteStatus,
    Session as JourneySession,
    User,
    VocationalTestResult,
)


@dataclass(frozen=True)
class Paso:
    id: str
    titulo: str
    hecho: bool


@dataclass
class Avance:
    porcentaje: int
    hechos: int
    total: int
    pasos: List[Paso] = field(default_factory=list)

    @property
    def proporcion(self) -> float:
        """0..1 · lo que usan el CRM y el score de leads."""
        return self.porcentaje / 100.0

    def como_dict(self) -> dict:
        return {
            "porcentaje": self.porcentaje,
            "hechos": self.hechos,
            "total": self.total,
            "pasos": [
                {"id": p.id, "titulo": p.titulo, "hecho": p.hecho} for p in self.pasos
            ],
        }


def _redondear(hechos: int, total: int) -> int:
    """Igual que `Math.round` del front (mitad hacia arriba), sin flotantes.

    `round()` de Python redondea al par (62,5 → 62) y el front daría 63: con
    eso bastaba para que las dos pantallas volvieran a no cuadrar.
    """
    if total <= 0:
        return 0
    return (200 * hechos + total) // (2 * total)


def _nombres_de_tests() -> Dict[str, str]:
    from app.data.vocational_tests import VOCATIONAL_TESTS

    return {t["id"]: t.get("shortName") or t["name"] for t in VOCATIONAL_TESTS}


def calcular(
    *,
    tramo: Optional[str],
    onboarding_completo: bool,
    tests_hechos: Set[str],
    tests_hechos_n: int,
    ingles_hecho: bool,
    rutas_activas: int,
) -> Avance:
    """La fórmula pura · sin base de datos, para poder probarla paso a paso.

    `tramo` es la ruta de la malla (`permisos_service.tramo_de`): grado_9…12,
    profesional o None si no sabemos el grado. `tests_hechos` son los ids de
    tests vocacionales que tiene guardados; `tests_hechos_n`, cuántos
    resultados (la escalera común, sin grado, cuenta resultados igual que el
    dashboard: `vocational_tests_completed`).
    """
    from app.data import permisos as matriz

    pasos: List[Paso] = [
        Paso("onboarding", "Terminó su presentación inicial", onboarding_completo)
    ]

    de_su_grado = matriz.TESTS_POR_TRAMO.get(tramo, ()) if tramo else ()
    if de_su_grado:
        nombres = _nombres_de_tests()
        for test_id in de_su_grado:
            pasos.append(
                Paso(
                    f"test:{test_id}",
                    f"Test de {nombres.get(test_id, test_id)}",
                    test_id in tests_hechos,
                )
            )
    else:
        pasos.append(Paso("primer-test", "Hizo su primer test", tests_hechos_n >= 1))

    # Mismo criterio que `permisos_service.permisos` → `ingles_aplica` del
    # dashboard: sin grado conocido se le pide; con grado, solo de 10° en adelante.
    ingles_aplica = tramo is None or tramo in matriz.INGLES_EN_TRAMOS
    if ingles_aplica:
        pasos.append(Paso("ingles", "Test de inglés", ingles_hecho))

    if not de_su_grado:
        # En la escalera común "otro test" va después del inglés (nextStep.ts).
        pasos.append(Paso("mas-tests", "Completó tres tests", tests_hechos_n >= 3))

    pasos.append(Paso("rutas", "Tiene al menos una ruta", rutas_activas >= 1))

    hechos = sum(1 for p in pasos if p.hecho)
    return Avance(
        porcentaje=_redondear(hechos, len(pasos)),
        hechos=hechos,
        total=len(pasos),
        pasos=pasos,
    )


def _tramo(user: User) -> Optional[str]:
    from app.services.permisos_service import tramo_de

    try:
        return tramo_de(user)
    except Exception:
        # Respuestas viejas o mal formadas no pueden tumbar el portal del
        # colegio: sin grado se cae a la escalera común, la misma que ve el
        # estudiante cuando no sabemos su grado.
        return None


def _desde_datos(user: User, tests: Set[str], tests_n: int, rutas: int) -> Avance:
    return calcular(
        tramo=_tramo(user),
        onboarding_completo=user.onboarding_status == OnboardingStatus.COMPLETED,
        tests_hechos=tests,
        tests_hechos_n=tests_n,
        ingles_hecho=bool(getattr(user, "english_test_completed", False)),
        rutas_activas=rutas,
    )


def avances_de(db: DBSession, users: Iterable[User]) -> Dict[UUID, Avance]:
    """El avance de varios estudiantes con dos consultas (listas del colegio, CRM)."""
    users = list(users)
    ids = [u.id for u in users]
    if not ids:
        return {}

    tests: Dict[UUID, Set[str]] = {}
    tests_n: Dict[UUID, int] = {}
    for uid, test_id in (
        db.query(VocationalTestResult.user_id, VocationalTestResult.test_id)
        .filter(VocationalTestResult.user_id.in_(ids))
        .all()
    ):
        tests_n[uid] = tests_n.get(uid, 0) + 1
        if test_id:
            tests.setdefault(uid, set()).add(test_id)

    # Rutas activas por estudiante · cuelgan de la sesión, no del usuario. Es
    # el mismo conteo que `me._evaluate_journey_complete` (→ `routes_count`).
    rutas = dict(
        db.query(JourneySession.user_id, func.count(Route.id))
        .join(Route, Route.session_id == JourneySession.id)
        .filter(
            JourneySession.user_id.in_(ids),
            Route.status == RouteStatus.ACTIVE,
        )
        .group_by(JourneySession.user_id)
        .all()
    )

    return {
        u.id: _desde_datos(
            u, tests.get(u.id, set()), tests_n.get(u.id, 0), int(rutas.get(u.id, 0))
        )
        for u in users
    }


def avance_de(db: DBSession, user: User) -> Avance:
    """El avance de un estudiante · la cifra que ven él, su colegio y su familia."""
    return avances_de(db, [user])[user.id]
