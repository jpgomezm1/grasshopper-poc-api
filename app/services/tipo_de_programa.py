"""Qué tipo de programa es cada ficha del catálogo, en palabras del estudiante · S5-25.

## Por qué existe

En la reunión del 26-11, Verónica vio *Summer Discovery* (un campamento de verano)
entre los pregrados recomendados, rotulado como "Cursos de idiomas" [56:21, 56:58].
Lo acordado fue que pueden salir juntos, pero **cada uno con su etiqueta visible**
(*"este es un curso de dos años, esta es una carrera, este es un campamento de
verano"*, Sandra [59:25]).

El rótulo "Idiomas" salía de `_TYPE_TO_CATEGORY`, que manda todo `vacacional` a la
categoría vieja `curso_idiomas`. Pero no basta con arreglar ese diccionario, porque
**`programs.type` no es confiable por sí solo** (medido en producción el 28-11):

  - 501 universidades están como `curso_corto` (California State, Dundee…);
  - 23 universidades están como `vacacional` (Curtin, Bridgeport…);
  - los campamentos (IMG Academy, Rafa Nadal Academy, Summer Discovery) y las
    academias de inglés comparten el tipo `vacacional`.

Por eso el tipo visible se decide con las tres señales que trae la fila: el
`type`, la clase de institución (`raw.category`, que viene del Excel de la
agencia) y lo que la agencia vende ahí (`subject`). Una sola función, para que la
tarjeta, la ficha y el recomendador no puedan decir cosas distintas.

## Lo que NO hace

No corrige la base: el Excel de la agencia sigue siendo la fuente y una
reimportación no debe pisar nada nuestro. Si una ficha no da señales claras, la
etiqueta dice lo que sí se sabe ("Universidad", "Curso corto") en vez de
adivinar un nivel.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from app.data.onboarding_hechos import RUTA_GRADO_12

CAMPAMENTO = "campamento"
IDIOMAS = "idiomas"
COLEGIO = "colegio"
PREGRADO = "pregrado"
POSGRADO = "posgrado"
TECNICO = "tecnico"
UNIVERSIDAD = "universidad"
COLLEGE = "college"
VACACIONES = "vacaciones"
CURSO_CORTO = "curso_corto"

ETIQUETAS: Dict[str, str] = {
    CAMPAMENTO: "Campamento de verano",
    IDIOMAS: "Curso de idiomas",
    COLEGIO: "Colegio en el exterior",
    PREGRADO: "Pregrado",
    POSGRADO: "Posgrado",
    TECNICO: "Técnico o tecnológico",
    UNIVERSIDAD: "Universidad",
    COLLEGE: "College",
    VACACIONES: "Programa de vacaciones",
    CURSO_CORTO: "Curso corto",
}

# Lo que no es una carrera: el recomendador lo pone después de los estudios
# formales para que un campamento no quede en el puesto 1 entre pregrados.
NO_SON_ESTUDIOS = frozenset({CAMPAMENTO, IDIOMAS, VACACIONES})

# S5-26 · Verónica (26-11 [01:01:58]): el campamento le interesa al estudiante
# "hasta once, o sea un año antes de graduarse"; al que está a punto de
# graduarse, "solo las opciones de universidades". Los programas de vacaciones
# de una universidad caen en lo mismo. Los cursos de idiomas NO: prepararse el
# inglés antes de entrar es parte del camino a la universidad.
SOLO_ANTES_DEL_ULTIMO_ANO = frozenset({CAMPAMENTO, VACACIONES})
TRAMOS_SIN_CAMPAMENTOS = frozenset({RUTA_GRADO_12})


def no_es_para_su_grado(codigo: Optional[str], tramo: Optional[str]) -> bool:
    """¿Este tipo de programa sobra para el grado de la persona?

    Sin tramo conocido no se descarta nada: esconderle oferta a alguien por un
    dato que no tenemos sería peor que mostrarle un campamento de más.
    """
    return tramo in TRAMOS_SIN_CAMPAMENTOS and codigo in SOLO_ANTES_DEL_ULTIMO_ANO

_POSGRADOS = {"maestria", "mba", "posgrado", "doctorado", "especializacion"}
_PREGRADOS = {"pregrado", "bachelor"}
_CORTOS = {"curso_corto", "diplomado", "bootcamp"}

# Clases de institución del Excel (`raw.category`), en minúscula.
_CLASE_CAMPAMENTO = {"camps", "summer school"}
_CLASE_IDIOMAS = {"instituto idiomas", "english institute"}
_CLASE_TECNICA = {"tafe", "polytechnic"}
_PALABRAS_CAMPAMENTO = ("camp", "summer", "campament", "verano")


def _limpio(valor: Any) -> str:
    return str(valor or "").strip().lower()


def tipo_de_ficha(
    program_type: Optional[str],
    raw: Optional[Dict[str, Any]] = None,
    subject: Optional[str] = None,
    country: Optional[str] = None,
) -> Optional[str]:
    """El código del tipo visible, o None si la fila no trae ni el tipo.

    El orden de las reglas importa: lo que delata a un campamento o a una
    academia de idiomas (la clase de institución) gana sobre el `type`, que es
    la señal menos confiable.
    """
    tipo = _limpio(program_type)
    clase = _limpio((raw or {}).get("category")) if isinstance(raw, dict) else ""
    materia = _limpio(subject)

    if clase in _CLASE_CAMPAMENTO or any(p in materia for p in _PALABRAS_CAMPAMENTO):
        return CAMPAMENTO
    if clase in _CLASE_IDIOMAS or (materia == "idiomas" and tipo in ({"vacacional"} | _CORTOS)):
        return IDIOMAS
    if tipo in {"intercambio", "secundaria"} or clase == "high school":
        return COLEGIO
    if tipo in _POSGRADOS:
        return POSGRADO
    if tipo in _PREGRADOS:
        return PREGRADO
    if tipo == "vacacional":
        return VACACIONES
    if "vocacional" in materia or clase in _CLASE_TECNICA:
        return TECNICO
    if clase.startswith("college"):
        # Un college canadiense da diplomas y certificados: lo que aquí es un
        # técnico o tecnológico. Fuera de Canadá "College" mezcla escuelas de
        # negocios (Neoma), programas puente (Monash College) y colleges de
        # cuatro años (LIM College): se dice lo que se sabe, no un nivel.
        return TECNICO if _limpio(country) == "canada" else COLLEGE
    if clase.startswith("universi") or clase == "university":
        # Una universidad entera marcada como curso corto: no se le inventa nivel.
        return UNIVERSIDAD
    if tipo in _CORTOS:
        return CURSO_CORTO
    return None


def etiqueta(codigo: Optional[str]) -> Optional[str]:
    return ETIQUETAS.get(codigo) if codigo else None
