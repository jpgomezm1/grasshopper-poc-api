"""La posición de cada institución en los rankings mundiales · S5-27.

## Por qué existe

Verónica quiere que la recomendación mezcle universidades de ranking alto con
opciones "normales" (26-11 [01:06:33]). JP y Agustín pidieron que el ranking no
quede a criterio de la IA [01:02:41, 01:03:34]: un modelo que "sabe" que Babson es
top se equivoca con la universidad número 400. Por eso la posición es un **dato**,
con su fuente y su edición, cruzado una vez con `scripts/cargar_rankings.py` y
guardado en `programs.ranking`. Los importadores del Excel no tocan esa columna.

## Fuentes

- **THE** · Times Higher Education World University Rankings 2027 (la tabla pública
  de su sitio).
- **ARWU** · Academic Ranking of World Universities 2025, "Shanghai" (su API pública).
- **QS** · pendiente: su sitio bloquea la descarga automática.

Los archivos quedan tal como se bajaron en `data/rankings/`, para poder auditar
cada posición.

## Cómo se cruza y qué NO se cruza

Solo por nombre exacto (normalizado) y dentro del mismo país, o por la sede de una
universidad ("Arizona State University - Tempe"). **Nunca por parecido**: probado
el 2026-11-28, la coincidencia aproximada unía Edinburgh College con la University
of Edinburgh (puesto 29), BCIT con la UBC, NYIT con NYU y "Oxford International"
(una academia de inglés) con Oxford (puesto 1). Tampoco se le pasa el ranking de
una universidad a lo que vive a su nombre: pathways (Kaplan, INTO, Navitas),
academias de inglés, educación continua.

## La forma del dato

    programs.ranking = {
      "fuentes": {
        "the":  {"posicion": "29", "edicion": "THE 2027",
                 "nombre_en_ranking": "University of Edinburgh", "coincidencia": "exacta"},
        "arwu": {"posicion": "101-150", ...}
      },
      "cruzado": "2026-11-28"
    }

El "nivel" (top 100, top 200…) no se guarda: se deriva aquí, para que cambiar el
corte no exija volver a escribir 300 filas.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any, Dict, Optional

EDICIONES = {
    "the": "THE World University Rankings 2027",
    "arwu": "ARWU (Shanghai) 2025",
}

TOP_100 = "top_100"
TOP_200 = "top_200"
TOP_500 = "top_500"
RANKEADA = "rankeada"

ETIQUETAS = {
    TOP_100: "Top 100 mundial",
    TOP_200: "Top 200 mundial",
    TOP_500: "Top 500 mundial",
    RANKEADA: "En rankings mundiales",
}

# Lo que va después de " - " y delata que la ficha NO es la universidad sino algo
# que vive en ella o a su nombre. Mostrarle "Top 100" a la academia de inglés de
# una universidad sería exactamente la confianza que Verónica pide no traicionar.
NO_ES_LA_UNIVERSIDAD = re.compile(
    r"kaplan|\binto\b|navitas|study group|oncampus|english|language|extension|"
    r"continuing studies|real institute|international (study )?(college|centre|center)|"
    r"\bisc\b|pathway|foundation|\belc\b|\beli\b|\besl\b",
    re.I,
)

# Sedes que en realidad son otra universidad, con su propio ranking (o sin él).
# Revisadas a mano el 2026-11-28, una por una, sobre las 148 coincidencias por sede.
OTRA_UNIVERSIDAD = {
    "colorado state university - pueblo",
    "texas a and m university - corpus christi",
    "university of alabama - birmingham",
}

# Mismo lugar, otro nombre · revisadas a mano. Solo entran casos inequívocos.
EQUIVALENCIAS = {
    "swinburne university": "swinburne university of technology",
    "milan polytechnic university mip polimi": "polytechnic university of milan",
    "deusto": "university of deusto",
    "university western australia uwa": "university of western australia",
}

# País del catálogo → país como lo escriben los rankings.
PAISES = {
    "USA": "united states", "UK": "united kingdom", "Canada": "canada",
    "Australia": "australia", "New Zealand": "new zealand", "Ireland": "ireland",
    "Irlanda": "ireland", "Spain": "spain", "France": "france", "Germany": "germany",
    "Italy": "italy", "Italia": "italy", "Suiza": "switzerland",
    "Paises Bajos": "netherlands", "Austria": "austria", "Malta": "malta",
    "UAE": "united arab emirates", "China": "china", "Polonia": "poland",
    "Bulgaria": "bulgaria", "Republica Checa": "czech",
}


def normalizar(nombre: Optional[str]) -> str:
    s = unicodedata.normalize("NFKD", nombre or "").encode("ascii", "ignore").decode().lower()
    s = re.sub(r"\(.*?\)", "", s).replace("&", " and ")
    s = re.sub(r"[^a-z0-9 -]", " ", s)
    s = re.sub(r"\bthe\b", " ", s)
    return " ".join(s.split())


def _sin_guion(s: str) -> str:
    return " ".join(s.replace("-", " ").split())


def claves_de_ficha(nombre: str) -> list:
    """Las formas de nombre con las que se busca la ficha, en orden: exacta, sede."""
    completo = normalizar(nombre)
    if completo in OTRA_UNIVERSIDAD:
        return []
    claves = [(_sin_guion(completo), "exacta")]
    plano = _sin_guion(completo)
    if plano in EQUIVALENCIAS:
        claves.append((EQUIVALENCIAS[plano], "exacta"))
    partes = (nombre or "").split(" - ", 1)
    if len(partes) == 2 and not NO_ES_LA_UNIVERSIDAD.search(partes[1]):
        claves.append((_sin_guion(normalizar(partes[0])), "sede"))
    return claves


def _numero(posicion: Any) -> Optional[int]:
    """La mejor posición de un rango: '101-150' → 101, '=29' → 29."""
    m = re.search(r"\d+", str(posicion or ""))
    return int(m.group()) if m else None


def mejor_posicion(ranking: Any) -> Optional[int]:
    if not isinstance(ranking, dict):
        return None
    posiciones = [
        _numero(f.get("posicion"))
        for f in (ranking.get("fuentes") or {}).values()
        if isinstance(f, dict)
    ]
    posiciones = [p for p in posiciones if p]
    return min(posiciones) if posiciones else None


def nivel(ranking: Any) -> Optional[str]:
    """Top 100 / 200 / 500 / rankeada, o None si no aparece en ningún ranking."""
    p = mejor_posicion(ranking)
    if p is None:
        return None
    if p <= 100:
        return TOP_100
    if p <= 200:
        return TOP_200
    if p <= 500:
        return TOP_500
    return RANKEADA


def resumen(ranking: Any) -> Optional[str]:
    """'THE 2027: 29 · ARWU 2025: 101-150' · para el prompt y para la tarjeta."""
    if not isinstance(ranking, dict):
        return None
    partes = []
    for clave, corto in (("the", "THE 2027"), ("arwu", "ARWU 2025")):
        f = (ranking.get("fuentes") or {}).get(clave)
        if isinstance(f, dict) and f.get("posicion"):
            partes.append(f"{corto}: {f['posicion']}")
    return " · ".join(partes) or None
