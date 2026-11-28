"""Catálogo real (tabla `programs`) para el recomendador IA · Fase C/C1.

Hasta C1, el recomendador (`recommendation_service.filter_catalog`) leía el
catálogo DEMO estático `app/data/ofertas.py` (~17 ofertas falsas) mientras la
tabla `Program` ya tiene el catálogo real importado (2.511 programas, con
`cost_total`/`duration_months`/`budget_tier` NULL = "a confirmar").

Este servicio expone `get_catalog_for_recommender(db)`: lee SOLO columnas
slim de los programas activos (sin los JSON pesados: description_long,
testimonials, syllabus, raw, ...) y mapea cada fila al MISMO shape dict que
consume `filter_catalog` (el shape de una oferta demo). Así el recomendador
no cambia de contrato — solo de fuente.

Nota de acoplamiento: `_TYPE_TO_CATEGORY`, `_BUDGET_TIER_DB_TO_OFERTA` y
`_language_level` son COPIAS deliberadas de `app/api/v1/ofertas.py` — un
servicio no debe importar desde `app/api` (acoplaría servicio→api). Si esos
mapeos cambian allá, hay que actualizarlos acá (son chicos y estables).
"""
from __future__ import annotations

import logging
import time
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session as DBSession, load_only

from app.db.models import Program
from app.services.tipo_de_programa import tipo_de_ficha

logger = logging.getLogger(__name__)


# COPIA de app/api/v1/ofertas.py::_TYPE_TO_CATEGORY (ver docstring del módulo).
# Program.type viene del Excel import; category es el enum legacy del POC que
# el front (y el scoring del recomendador) ya entienden.
_TYPE_TO_CATEGORY = {
    # `semestre_academico` es el balde existente mas cercano · un bachillerato
    # completo no es un semestre, pero crear una categoria nueva obliga a tocar
    # el front (tabs, filtros, labels). Si se hace, cambiar aqui Y en ofertas.py.
    "secundaria": "semestre_academico",
    "pregrado": "carrera_completa",
    "maestria": "carrera_completa",
    "mba": "carrera_completa",
    "posgrado": "carrera_completa",
    "doctorado": "carrera_completa",
    "especializacion": "carrera_completa",
    "diplomado": "certificacion_corta",
    "curso_corto": "certificacion_corta",
    "bootcamp": "certificacion_corta",
    "vacacional": "curso_idiomas",
    "intercambio": "semestre_academico",
}

# COPIA de app/api/v1/ofertas.py::_BUDGET_TIER_DB_TO_OFERTA.
# budget_tier NULL = "a confirmar" → se deja None (dato honesto, no inventar).
_BUDGET_TIER_DB_TO_OFERTA = {
    "low": "bajo",
    "medium": "medio",
    "high": "alto",
    "premium": "alto",
}


def _language_level(req: Optional[str]) -> str:
    """Heurística para mapear language_requirement (texto libre) a nivel.

    COPIA de app/api/v1/ofertas.py::_language_level.
    """
    if not req:
        return "ninguno"
    s = req.lower()
    if any(x in s for x in ["c1", "c2", "avanzado", "advanced", "native", "nativo"]):
        return "avanzado"
    if any(x in s for x in ["b1", "b2", "intermedio", "intermediate"]):
        return "intermedio"
    if any(x in s for x in ["a1", "a2", "básico", "basico", "basic"]):
        return "basico"
    return "ninguno"


# Columnas slim que sí cargamos (2.511 filas → evitar los JSON pesados).
# area/subject se incluyen además de la lista mínima del diseño: son strings
# cortos y alimentan el match por intereses (vía short_description).
_SLIM_COLUMNS = [
    Program.id,
    Program.program_id,
    Program.slug,
    Program.name,
    Program.country,
    Program.city,
    Program.institution,
    Program.type,
    Program.area,
    Program.subject,
    Program.duration_months,
    Program.cost_total,
    Program.currency,
    Program.budget_tier,
    Program.language_requirement,
    Program.tags,
    Program.scholarships_for_latam,
    # A8 · prioridad comercial · la lee el scoring del recomendador.
    Program.priority,
    # P2-5 · `raw` trae `programs_offered`: lo que la agencia está AUTORIZADA a
    # vender de esa institución. Verónica: "en el archivo dice que de la institución
    # A puedo vender Foundations, pregrados y maestrías". El dato ya venía en el
    # Excel y quedaba enterrado en esta columna, que el query slim no cargaba.
    #
    # `load_only` exige atributos mapeados, así que no se puede pedir solo la clave
    # (`Program.raw["programs_offered"]` rompe con "Label object has no attribute
    # is_property"). Se carga la columna entera, que MEDIDA contra la BD pesa 344 KB
    # en total / 137 bytes por fila — despreciable, y se paga una vez por TTL de la
    # caché, no por request.
    #
    # Cobertura real: 586 de 2562 filas (23%). Las otras 1976 se propagan como None
    # — que no es lo mismo que "no vende nada".
    Program.raw,
    # S5-27 · la posición en THE / ARWU, cruzada con scripts/cargar_rankings.py.
    Program.ranking,
]

# Cache módulo-level con TTL · evita re-mapear 2.511 filas en cada request.
# Los tests lo bypassean con use_cache=False (o invalidate_catalog_cache()).
_CACHE_TTL_SECONDS = 300  # 5 min
_cache: Dict[str, Any] = {"ts": 0.0, "data": None}


def invalidate_catalog_cache() -> None:
    """Resetea el cache (tests · o tras un import masivo de catálogo)."""
    _cache["ts"] = 0.0
    _cache["data"] = None


# R3-01 · etiquetas legibles por tipo de programa, para componer un nombre de
# oferta cuando la fila del catálogo real viene a nivel INSTITUCIÓN (el Excel
# del cliente de junio trae 2.511 filas con name == institution y area NULL).
_TYPE_LABEL = {
    "secundaria": "Bachillerato",
    "pregrado": "Pregrado",
    "maestria": "Maestría",
    "mba": "MBA",
    "posgrado": "Posgrado",
    "doctorado": "Doctorado",
    "especializacion": "Especialización",
    "diplomado": "Diplomado",
    "curso_corto": "Curso corto",
    "bootcamp": "Bootcamp",
    "vacacional": "Programa vacacional",
    "intercambio": "Intercambio",
}


def display_name_for_program(
    name: Optional[str],
    institution: Optional[str],
    subject: Optional[str] = None,
    area: Optional[str] = None,
    program_type: Optional[str] = None,
) -> str:
    """Nombre legible de una oferta (R3-01 · feedback clienta 2026-07-08).

    El catálogo real viene a nivel institución (name == institution), así que
    las recomendaciones/cards mostraban "YMCA" como si fuera un programa. Hasta
    que llegue el Excel a nivel programa, componemos un nombre honesto con lo
    que sí existe: área/subject o el tipo de programa + la institución.
    NO inventa programas: solo re-etiqueta con datos reales de la fila.
    """
    name = (name or "").strip()
    institution = (institution or "").strip()
    if name and (not institution or name.lower() != institution.lower()):
        return name  # fila con nombre de programa real → no tocar

    what = (area or "").strip() or (subject or "").strip() or _TYPE_LABEL.get(
        program_type or "", "Programa"
    )
    base = institution or name or "Programa"
    return f"{what} · {base}"


def _normalize_programs_offered(value: Any) -> Optional[List[str]]:
    """Limpia la lista de "qué podemos vender de esta institución".

    El Excel del cliente trae duplicados y mezcla idiomas ("High School" y
    "High school" conviven, "Idiomas" se repite dentro de la misma fila). Se
    deduplica sin distinguir mayúsculas, conservando el orden y la primera grafía.

    Devuelve None —no lista vacía— cuando no hay dato: son cosas distintas y el
    prompt las trata distinto ("no sabemos" vs "no vende nada").
    """
    if not isinstance(value, list):
        return None
    vistos = set()
    limpio: List[str] = []
    for item in value:
        texto = str(item).strip()
        if not texto:
            continue
        clave = texto.lower()
        if clave in vistos:
            continue
        vistos.add(clave)
        limpio.append(texto)
    return limpio or None


def _row_to_oferta_dict(p: Program) -> Dict[str, Any]:
    """Mapea una fila Program (slim) al shape de oferta demo que consume
    `recommendation_service.filter_catalog`.

    None-safety: cost/duration/budget_tier pueden ser NULL ("a confirmar") —
    se propagan como None honestos; el recomendador los maneja (hint
    'unknown' + render 'a confirmar' en el prompt).
    """
    tags = p.tags if isinstance(p.tags, list) else []
    extras = " · ".join(x for x in (p.area, p.subject) if x)
    # R3-01 · si la fila es institución-como-programa, el nombre visible se
    # compone con subject/tipo para que la IA recomiende una oferta de
    # formación y no una universidad pelada.
    display = display_name_for_program(
        p.name, p.institution, p.subject, p.area, p.type
    )
    short_desc = f"{display} · {p.institution}, {p.country}"
    if extras:
        short_desc = f"{short_desc} · {extras}"

    return {
        # `id` es lo que filter_catalog usa como program_id recomendable —
        # el UUID de Program, consistente con el `id` que /v1/ofertas expone.
        "id": str(p.id),
        "program_id": p.program_id,
        "slug": p.slug,
        "name": display,
        "shortDescription": short_desc,
        "category": _TYPE_TO_CATEGORY.get(p.type, "carrera_completa"),
        # A8 · el NIVEL crudo, además de la categoría. `category` colapsa
        # pregrado, maestría, MBA y doctorado en "carrera_completa", así que no
        # sirve para saber si un programa le queda grande a la persona. El
        # filtro de nivel (academic_level.py) necesita el tipo sin colapsar.
        "programType": p.type,
        # S5-25 · el tipo que ve el estudiante, decidido con las tres señales de
        # la fila (ver `tipo_de_programa.py`). Viaja al prompt y a la tarjeta.
        "tipo": tipo_de_ficha(p.type, p.raw, p.subject, p.country),
        "ranking": p.ranking if isinstance(p.ranking, dict) else None,
        "tags": tags,
        "countries": [p.country],
        "cities": [p.city] if p.city else [],
        "duration": {
            "min": p.duration_months,
            "max": p.duration_months,
            "type": "meses",
        },
        "cost": {
            "min": p.cost_total,
            "max": p.cost_total,
            "currency": p.currency or "USD",
        },
        "budgetTier": _BUDGET_TIER_DB_TO_OFERTA.get(p.budget_tier) if p.budget_tier else None,
        "eligibility": {
            "languageRequirement": _language_level(p.language_requirement),
        },
        # F-003 · solo el flag curado (columna). El derivado del JSON
        # `scholarships` (ofertas.py::_has_latam_scholarship) NO aplica aquí
        # porque ese JSON es pesado y no se carga en el query slim.
        # P1-19 · TRI-ESTADO. Antes era `bool(...)`, que colapsaba NULL a False:
        # el catálogo real trae este campo sin curar en las 2.511 filas, así que
        # afirmábamos "no tiene beca" para el 100% del catálogo cuando la verdad
        # es "no lo sabemos". True/False = decisión curada · None = sin curar.
        "scholarshipsForLatam": p.scholarships_for_latam,
        # P2-5 · None cuando no está curado (77% del catálogo). Nunca [].
        # A8 · None = sin priorizar. El scoring lo ignora en ese caso, para no
        # convertir "nadie la ha priorizado" en "va de última".
        "priority": p.priority,
        "programsOffered": _normalize_programs_offered(
            (p.raw or {}).get("programs_offered") if isinstance(p.raw, dict) else None
        ),
        "active": True,
    }


def get_catalog_for_recommender(
    db: DBSession,
    use_cache: bool = True,
) -> List[Dict[str, Any]]:
    """Catálogo real (programs activos) en shape de oferta demo.

    Devuelve [] si la tabla está vacía (dev sin seed) — el caller decide el
    fallback (recommendation_service cae al catálogo demo con warning).
    """
    now = time.time()
    if (
        use_cache
        and _cache["data"] is not None
        and (now - _cache["ts"]) < _CACHE_TTL_SECONDS
    ):
        return _cache["data"]

    rows = (
        db.query(Program)
        .options(load_only(*_SLIM_COLUMNS))
        .filter(Program.active.is_(True))
        .all()
    )
    data = [_row_to_oferta_dict(p) for p in rows]

    if use_cache and data:
        _cache["ts"] = now
        _cache["data"] = data

    return data
