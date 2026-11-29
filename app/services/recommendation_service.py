"""Recommender filtrado por catálogo Mentoring · Sprint 6.

Pipeline:
    1. Toma ConsolidatedProfile del usuario (de consolidation_service)
    2. Filtra catálogo por presupuesto + país preferido (BE-05)
       · evita que IA tenga el catálogo entero como contexto
       · acota alucinación
    3. Renderiza prompt con catálogo filtrado + perfil
    4. Llama Claude Sonnet 4.5 (low temp)
    5. Valida output contra catálogo · descarta IDs inventados (BE-04)
    6. Persiste en consolidated_profiles.recommendations_data (cache · BE-06)

GH-S6-BE-04/05/06 · added 2026-04-30.
"""
from __future__ import annotations

import json
import logging
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session as DBSession

from app.config import get_settings
from app.core.ai_client import call_claude_with_meta, load_prompt
from app.data.ofertas import get_all_ofertas
from app.db.models import ConsolidatedProfileCache, Program, User
from app.services import areas as areas_mod
from app.services.catalog_service import get_catalog_for_recommender
from app.services import academic_level
from app.services import prioridad_comercial, rankings, tipo_de_programa
from app.services.revision_de_enlaces import CAIDAS_PARA_CERRADO
from app.schemas.consolidated_profile import (
    ConsolidatedProfile,
    RecommendedProgram,
)
from app.services.ai_usage_service import record_ai_usage
from app.services.consolidation_service import (
    ConsolidationFailure,
    _is_cache_valid,
    _latest_session_answers,
    gather_user_inputs,
    generate_or_get_profile,
    get_cached_profile,
    hash_inputs,
)

logger = logging.getLogger(__name__)
settings = get_settings()


PROMPT_VERSION = "recommend_v1"

# Hard cap of programs we send to the model · keeps prompt size sane.
CATALOG_CAP_FOR_PROMPT = 25


# ---------------------------------------------------------------------------
# Pre-IA filter (BE-05)
# ---------------------------------------------------------------------------


_BUDGET_TIER_ORDER = {"bajo": 0, "medio": 1, "alto": 2}


def _oferta_max_cost_usd(oferta: Dict[str, Any]) -> Optional[int]:
    """Best-effort numeric cost in USD (or None if not parseable)."""
    cost = oferta.get("cost") or {}
    if cost.get("currency") not in (None, "USD"):
        # Catalog mostly USD; if other currency, skip numeric comparison
        return None
    val = cost.get("max")
    if isinstance(val, (int, float)):
        return int(val)
    return None


def _budget_match_kind(
    oferta: Dict[str, Any],
    budget_band: Optional[str],
    budget_max_usd: Optional[int],
) -> str:
    """Return 'under' | 'match' | 'stretch' | 'unknown'.

    C1 · el catálogo real tiene cost_total/budget_tier NULL ("a confirmar")
    en muchos programas. Costo y tier desconocidos → 'unknown': la IA NO debe
    asumir que es barato NI caro, y el scoring le da un valor neutro (0.7,
    entre under y match).
    """
    cost = _oferta_max_cost_usd(oferta)

    if budget_max_usd is not None and cost is not None:
        if cost <= int(budget_max_usd * 0.7):
            return "under"
        if cost <= budget_max_usd:
            return "match"
        return "stretch"

    # Fallback to qualitative tier (sin techo numérico, o costo no parseable)
    program_tier_raw = oferta.get("budgetTier")
    if program_tier_raw is None and cost is None:
        # C1 · NULL = "a confirmar" → no asumir nada
        return "unknown"
    if not budget_band:
        return "match"
    user_tier = _BUDGET_TIER_ORDER.get(budget_band, 1)
    # budgetTier None (pero costo conocido) → tratar como "medio" para comparar
    program_tier = _BUDGET_TIER_ORDER.get(program_tier_raw or "medio", 1)
    delta = program_tier - user_tier
    if delta < 0:
        return "under"
    if delta == 0:
        return "match"
    return "stretch"


def etapa_de_vida(db: DBSession, user: User) -> Optional[str]:
    """A8 · Dónde está académicamente esta persona, mire donde mire.

    El dato vive en DOS sitios y ninguno lo tiene siempre:

      - `users.onboarding_answers["life_stage"]` · código (`high_school`)
      - `sessions.answers["lifeStage"]` · texto de opción del journey
        (`"Terminando el colegio"`)

    El onboarding siembra el journey (`seed_answers_from_onboarding`) pero **no
    al revés**, así que quien entró directo al journey no tiene nada en `User`.
    Se consultan los dos, onboarding primero por ser el más estructurado.
    `academic_level.normalizar_etapa` entiende ambos vocabularios.

    Devuelve None si ninguno de los dos lo tiene · sin etapa no se filtra nada.
    """
    del_onboarding = (user.onboarding_answers or {}).get("life_stage")
    if academic_level.normalizar_etapa(del_onboarding):
        return del_onboarding

    try:
        answers = _latest_session_answers(db, user.id)
    except Exception:  # pragma: no cover · una sesión ilegible no puede
        return None    # tumbar la recomendación entera
    return (answers or {}).get("lifeStage")


#: Cuántos programas concretos se citan por ficha en el prompt.
#
# Tres alcanza para que el modelo sepa QUÉ hay ahí sin inflar 25 fichas con
# listas largas. El objetivo no es listarle el catálogo: es que deje de creer
# que "Colorado State University · Todos los programas" es una caja negra.
PROGRAMAS_POR_FICHA = 3

#: Hasta cuántas áreas afines se consideran al buscar esos programas.
AREAS_AFINES_TOPE = 6


def areas_afines_del_perfil(profile: ConsolidatedProfile) -> List[str]:
    """Las áreas del vocabulario cerrado que le hablan a este perfil.

    Sale de los códigos RIASEC y no de `interests`, que es texto libre que el
    modelo escribe a su gusto ("Diseño UX", "Biología marina") y no cruza contra
    `programas_investigados.area`. Sin códigos devuelve `[]` y el enriquecimiento
    simplemente no ocurre.
    """
    codigos = [h.code for h in (profile.holland_codes or []) if getattr(h, "code", None)]
    if not codigos:
        return []
    puntuadas = [(areas_mod.afinidad(a, codigos), a) for a in areas_mod.AREAS]
    return [a for puntaje, a in sorted(puntuadas, key=lambda x: -x[0]) if puntaje > 0][
        :AREAS_AFINES_TOPE
    ]


def programas_concretos_por_ficha(
    db: DBSession,
    ids_fichas: List[str],
    areas_afines: List[str],
    tope: int = PROGRAMAS_POR_FICHA,
) -> Dict[str, List[Dict[str, str]]]:
    """Qué programas REALES tiene cada ficha, dentro de lo que le interesa.

    ## Por qué existe esta función

    El catálogo del recomendador (`programs`) son fichas a nivel institución:
    "Idiomas · ILAC", "Colorado State University · Todos los programas". No hay
    una sola fila que diga "Doctor of Veterinary Medicine". Por eso a una
    estudiante que quiere ser veterinaria se le recomendaban cinco academias de
    inglés — medido el 2026-09-19, las 25 fichas que llegaron al prompt eran 10
    de idiomas, 6 de colegio y ninguna vocacional.

    Pero el dato SÍ existe: `programas_investigados.program_id` enlaza 27.514
    programas con 449 de las 583 fichas activas, y entre ellos está el "Doctor of
    Veterinary Medicine" de Colorado State — cuya ficha, además, dice "Todos los
    programas". O sea que la agencia sí puede colocar ahí a alguien; lo único que
    faltaba era que el recomendador pudiera verlo.

    **Esto no inventa autorizaciones.** Sólo muestra, de las instituciones que la
    agencia ya representa, qué se estudia realmente en ellas.

    Devuelve `{}` ante cualquier fallo: el recomendador funcionaba sin esto y
    tiene que seguir funcionando sin esto.
    """
    if not ids_fichas or not areas_afines:
        return {}
    try:
        filas = db.execute(
            text(
                "SELECT program_id::text AS ficha, nombre, area, nivel FROM ("
                "  SELECT pi.program_id, pi.nombre, pi.area, pi.nivel,"
                "         row_number() OVER ("
                "           PARTITION BY pi.program_id"
                "           ORDER BY array_position(CAST(:areas AS text[]), pi.area),"
                "                    pi.nombre"
                "         ) AS rn"
                "    FROM programas_investigados pi"
                "   WHERE pi.activo"
                # S5-31 · lo posiblemente cerrado no se le propone al modelo.
                f"     AND COALESCE(pi.enlace_caidas_seguidas, 0) < {CAIDAS_PARA_CERRADO}"
                "     AND pi.program_id = ANY(CAST(:ids AS uuid[]))"
                "     AND pi.area = ANY(CAST(:areas AS text[]))"
                ") t WHERE rn <= :tope"
            ),
            {"ids": ids_fichas, "areas": areas_afines, "tope": tope},
        ).mappings().all()
    except Exception:
        # SQLite en los tests no tiene `array_position` ni `uuid[]`, y una
        # consulta caída no puede tumbar una recomendación. El enriquecimiento
        # es un extra, no un requisito.
        logger.debug("no se pudieron leer los programas concretos", exc_info=True)
        return {}

    fuera: Dict[str, List[Dict[str, str]]] = {}
    for f in filas:
        fuera.setdefault(f["ficha"], []).append(
            {"nombre": f["nombre"], "area": f["area"], "nivel": f["nivel"]}
        )
    return fuera


def filter_catalog(
    user: User,
    profile: ConsolidatedProfile,
    catalog: Optional[List[Dict[str, Any]]] = None,
    cap: int = CATALOG_CAP_FOR_PROMPT,
    life_stage: Optional[str] = None,
    programas_por_ficha: Optional[Dict[str, List[Dict[str, str]]]] = None,
    tramo: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Filter the catalog before passing to AI.

    C1 · el catálogo entra por parámetro (tabla Program real vía
    catalog_service, o demo como fallback). Si es None, usa el demo
    estático — back-compat para callers viejos.

    Filters applied:
      - Budget: includes 'under' + 'match'; allows 'stretch' only if
        score by interest match is high (we keep them but tag them).
      - Preferred countries: prefers (not exclude) those countries.
      - Drops programs that clearly fail language requirement vs CEFR.
      - A8 · Nivel académico: descarta lo IMPOSIBLE para la etapa de la
        persona (una maestría sin pregrado terminado) y pondera lo que sí le
        corresponde. `life_stage` viaja por parámetro y no se saca de `user`
        aquí porque puede venir del onboarding o de la última sesión del
        journey, y resolver eso exige DB — que este filtro no tiene.

    Output is sorted by a heuristic relevance score so that if we cap
    the list, we keep the most likely matches.
    """
    all_ofertas = catalog if catalog is not None else get_all_ofertas()

    budget_band = user.budget_band
    budget_max_usd = user.budget_max_usd
    preferred_countries = set(user.preferred_countries or [])
    cefr = (user.english_cefr_level or "").upper().strip()

    interests_lower = {i.lower() for i in (profile.interests or [])}
    paths_lower = {p.lower() for p in (profile.suggested_career_paths or [])}
    riasec_codes = {h.code for h in (profile.holland_codes or [])}

    # Heuristic CEFR ordering (rough)
    cefr_rank = {"A1": 1, "A2": 2, "B1": 3, "B2": 4, "C1": 5, "C2": 6}
    user_lang_rank = cefr_rank.get(cefr, 0)

    lang_req_to_min_rank = {
        "ninguno": 0,
        "basico": 2,
        "intermedio": 3,
        "avanzado": 5,
    }

    filtered: List[Tuple[float, Dict[str, Any], str]] = []

    # A8 · Nivel académico vs etapa de vida · se resuelve ANTES del bucle y
    # sobre esta lista trabaja todo lo demás, **incluido el fallback de más
    # abajo**. Ese fallback ("si no quedó nada, devuelve el catálogo") existe
    # para relajar presupuesto e idioma, y estaba deshaciendo este descarte: a
    # un estudiante de 11° cuyo filtro quedara vacío le volvían a entrar las
    # maestrías. Un nivel imposible no es una preferencia que se pueda relajar.
    #
    # Sólo cae sobre lo que exige un título que la persona todavía no puede
    # tener (ver academic_level.py: el `type` está adivinado, así que filtrar
    # por gusto escondería oferta real).
    viables = [
        o for o in all_ofertas
        if academic_level.evaluar(o.get("programType"), life_stage)
        != academic_level.IMPOSIBLE
        # S5-26 · a 12° no se le recomiendan campamentos. Va aquí, con el nivel,
        # para que el fallback de abajo tampoco los vuelva a meter.
        and not tipo_de_programa.no_es_para_su_grado(o.get("tipo"), tramo)
    ]
    if life_stage and len(viables) < len(all_ofertas):
        logger.info(
            "A8 · nivel académico descartó %d de %d opciones",
            len(all_ofertas) - len(viables), len(all_ofertas),
            extra={"life_stage": life_stage},
        )

    for o in viables:
        nivel = academic_level.evaluar(o.get("programType"), life_stage)

        # Language hard-filter (only if user has a CEFR level on file)
        if user_lang_rank > 0:
            req = (
                (o.get("eligibility") or {}).get("languageRequirement", "ninguno")
            )
            min_rank = lang_req_to_min_rank.get(req, 0)
            if user_lang_rank < min_rank:
                continue

        # Budget
        kind = _budget_match_kind(o, budget_band, budget_max_usd)
        if kind == "stretch":
            # keep but downweight; keep only if there's strong interest match
            pass

        # Heuristic score
        score = 0.0
        if kind == "under":
            score += 0.5
        elif kind == "match":
            score += 1.0
        elif kind == "unknown":
            # C1 · costo "a confirmar" → neutro (entre under y match):
            # no premiar como match ni castigar como stretch.
            score += 0.7
        elif kind == "stretch":
            score += 0.1

        # Country preference
        countries = set(o.get("countries") or [])
        if preferred_countries and (preferred_countries & countries):
            score += 1.0

        # Tag/interest match (rough)
        tags = set(t.lower() for t in (o.get("tags") or []))
        name_lower = (o.get("name") or "").lower()
        short_lower = (o.get("shortDescription") or "").lower()
        category = (o.get("category") or "").lower()

        for token in interests_lower | paths_lower:
            if not token:
                continue
            small = token.split()[0]  # crude · match first word
            if small in name_lower or small in short_lower or small in tags or small in category:
                score += 0.4

        # Loose RIASEC mapping (crude) · C1: corregido contra las categorías
        # REALES del catálogo (semestre_academico, carrera_completa,
        # curso_idiomas, work_travel, practicas, voluntariado,
        # certificacion_corta). El mapeo anterior comparaba contra categorías
        # inexistentes (academic, study_abroad, internships, volunteer,
        # language) → scoring por intereses muerto para I/S/A y a medias
        # para R/E.
        if "I" in riasec_codes and category in {"carrera_completa", "semestre_academico"}:
            score += 0.2
        if "R" in riasec_codes and category in {"work_travel", "practicas"}:
            score += 0.2
        if "S" in riasec_codes and category in {"voluntariado", "curso_idiomas"}:
            score += 0.2
        if "A" in riasec_codes and category in {"curso_idiomas", "semestre_academico"}:
            score += 0.1
        if "E" in riasec_codes and category in {"practicas", "certificacion_corta", "work_travel"}:
            score += 0.2
        if "C" in riasec_codes and category in {"certificacion_corta", "carrera_completa"}:
            score += 0.2

        # Lo que esa institución ENSEÑA de verdad, dentro de lo que le interesa
        # a esta persona.
        #
        # Es el arreglo del sesgo medido el 2026-09-19: a una estudiante que
        # quiere ser veterinaria le llegaban 25 fichas de las que 10 eran
        # academias de inglés y ninguna vocacional, porque una ficha sólo dice
        # "Idiomas" o "Todos los programas" y el resto del puntaje lo decidían
        # el país preferido y la prioridad comercial.
        #
        # Los pesos bajan rápido a propósito: **tener algo relevante es el
        # salto; tener mucho es un matiz**. 0.6 por el primero lo pone por
        # delante de una escuela de idiomas que sólo puntúa por país (1.0) y
        # presupuesto desconocido (0.7); el techo de ~1.05 lo deja por debajo de
        # la suma de un país preferido más un nivel que le corresponde, para que
        # no atropelle a los otros criterios.
        concretos = (programas_por_ficha or {}).get(str(o.get("id") or ""), [])
        for peso, _ in zip((0.6, 0.3, 0.15), concretos):
            score += peso

        # F-003 · becas para LatAm · pondera (no solo filtra). Pesa más cuando
        # el presupuesto aprieta (band 'bajo' o programa 'stretch'), donde una
        # beca puede ser decisiva para que el programa sea alcanzable.
        if o.get("scholarshipsForLatam") or o.get("scholarships_for_latam"):
            score += 0.6 if (kind == "stretch" or budget_band == "bajo") else 0.3

        # A8 · el nivel que SÍ le corresponde a la etapa pesa, pero no manda:
        # 0.8 lo pone por delante de un país preferido (1.0) sólo cuando además
        # hay algo más a favor. Lo demás queda neutro, ni premiado ni castigado.
        if nivel == academic_level.PREFERIDO:
            score += 0.8

        # A8 · prioridad comercial de la institución (1-10, la pone el equipo
        # de la agencia desde el panel). Ver `Program.priority`: sin dato es
        # None y no suma nada — no es lo mismo "no priorizada" que "prioridad
        # baja". El techo de 0.9 la deja por debajo de un match de nivel: la
        # prioridad desempata, no decide por encima del encaje con la persona.
        # S5-28 · ahora con resta: la prioridad 3 ("casi no trabajo con
        # ellos", Verónica) tiene que quedar debajo de lo no priorizado.
        score += prioridad_comercial.ajuste_de_puntaje(o.get("priority"))

        filtered.append((score, o, kind))

    # Drop budget=stretch with very low score · keep prompt focused
    filtered = [(s, o, k) for (s, o, k) in filtered if not (k == "stretch" and s < 0.6)]

    # If after filtering we have nothing, fall back to top-by-budget tier
    if not filtered:
        # A8 · `viables`, no `all_ofertas`: relajar presupuesto e idioma sí,
        # el nivel académico no.
        for o in viables[:cap]:
            kind = _budget_match_kind(o, budget_band, budget_max_usd)
            filtered.append((0.5, o, kind))

    # Sort desc by heuristic score, then cap
    filtered.sort(key=lambda triple: triple[0], reverse=True)
    capped = _recortar_con_cupos(filtered, cap)

    # Inject the budget_fit hint so prompt can keep it
    out = []
    for _, o, kind in capped:
        slim = {
            "program_id": o["id"],
            "program_slug": o.get("slug"),
            "program_name": o["name"],
            "category": o.get("category"),
            # A8 · el nivel sin colapsar · `category` no distingue un pregrado
            # de un doctorado y el modelo necesita esa diferencia para no
            # proponerle a alguien algo que le queda grande.
            "program_type": o.get("programType"),
            "tipo": o.get("tipo"),
            "ranking": o.get("ranking"),
            "countries": o.get("countries", []),
            "duration": o.get("duration"),
            "budget_tier": o.get("budgetTier"),
            "cost": o.get("cost"),
            "tags": o.get("tags", []),
            "language_requirement": (o.get("eligibility") or {}).get(
                "languageRequirement"
            ),
            "short_description": o.get("shortDescription"),
            # P1-19 · Se preserva el tri-estado (True / False / None = sin curar).
            # El `bool(...)` anterior era el segundo punto donde NULL se volvía
            # False antes de llegar al prompt.
            "scholarships_for_latam": (
                o.get("scholarshipsForLatam")
                if o.get("scholarshipsForLatam") is not None
                else o.get("scholarships_for_latam")
            ),
            # P2-5 · Lo que la agencia está autorizada a vender de esa institución.
            "programs_offered": o.get("programsOffered"),
            # Lo que esa institución enseña de verdad · de `programas_investigados`.
            "programas_concretos": (programas_por_ficha or {}).get(
                str(o.get("id") or ""), []
            ),
            "_budget_fit_hint": kind,
        }
        out.append(slim)
    return out


# S5-27 · cupos reservados en la lista que ve la IA. Sin esto, la mezcla no
# tendría de dónde sacar una universidad de ranking alto ni un campamento: el
# puntaje heurístico premia país, presupuesto y prioridad, y en un catálogo con
# 14 universidades top 100 de 2.508 fichas casi nunca entraban en las 25.
CUPO_RANKING_ALTO = 6
CUPO_EXPERIENCIAS = 4


def _recortar_con_cupos(
    filtrados: List[Tuple[float, Dict[str, Any], str]], cap: int
) -> List[Tuple[float, Dict[str, Any], str]]:
    """Los `cap` mejores, pero con sitio asegurado para lo que pide la mezcla.

    Los reservados son los MEJOR puntuados de su grupo, no cualquiera: una
    universidad top 100 que no tiene nada que ver con el estudiante no entra
    por ser top 100 si hay otra del mismo grupo que sí encaja.
    """
    def es_alto(o):
        return rankings.nivel(o.get("ranking")) in NIVELES_RANKING_ALTO

    def es_experiencia(o):
        return o.get("tipo") in tipo_de_programa.NO_SON_ESTUDIOS

    reservados = (
        [t for t in filtrados if es_alto(t[1])][:CUPO_RANKING_ALTO]
        + [t for t in filtrados if es_experiencia(t[1])][:CUPO_EXPERIENCIAS]
    )
    ids = {id(t) for t in reservados}
    resto = [t for t in filtrados if id(t) not in ids]
    elegidos = reservados + resto[: max(0, cap - len(reservados))]
    elegidos.sort(key=lambda t: t[0], reverse=True)
    return elegidos[:cap]


def _get_catalog_source(db: DBSession) -> List[Dict[str, Any]]:
    """C1 · catálogo real (tabla programs) con fallback al demo estático.

    Si la tabla está vacía (entorno dev sin seed), cae al catálogo demo de
    `app/data/ofertas.py` con warning — el recomendador nunca se queda sin
    catálogo por un entorno a medio armar.
    """
    catalog = get_catalog_for_recommender(db)
    if catalog:
        return catalog
    logger.warning(
        "Catálogo real vacío (tabla programs sin seed) · "
        "fallback al catálogo demo estático app/data/ofertas.py"
    )
    return get_all_ofertas()


def _cached_recs_match_catalog(
    db: DBSession, recs: List[RecommendedProgram]
) -> bool:
    """¿Las recomendaciones cacheadas siguen apuntando al catálogo vigente?

    El cache vive en consolidated_profiles y solo se invalida cuando cambian
    los INPUTS del estudiante — un cambio de catálogo no lo toca. Tras cargar
    el catálogo real (C1), los usuarios con recomendaciones generadas sobre el
    demo las seguían viendo hasta force_refresh. Si alguna referencia no
    resuelve a un programa activo del catálogo actual, el cache es stale.
    """
    ids = [r.program_id for r in recs]

    uuids = []
    for pid in ids:
        try:
            uuids.append(UUID(str(pid)))
        except (TypeError, ValueError):
            uuids.append(None)  # id demo (slug) · no es UUID de Program

    has_real_catalog = (
        db.query(Program.id).filter(Program.active.is_(True)).first() is not None
    )

    if has_real_catalog:
        if any(u is None for u in uuids):
            return False
        found = {
            row[0]
            for row in db.query(Program.id)
            .filter(Program.id.in_(uuids), Program.active.is_(True))
            .all()
        }
        return all(u in found for u in uuids)

    # Modo demo (tabla programs vacía) · validar contra el catálogo estático
    demo_ids = {o["id"] for o in get_all_ofertas()}
    return all(pid in demo_ids for pid in ids)


# ---------------------------------------------------------------------------
# Prompt rendering
# ---------------------------------------------------------------------------


def _format_families_block(profile: ConsolidatedProfile) -> str:
    """Las familias profesionales aconsejadas · lo que el estudiante YA leyó.

    `career_families` (migración del prompt a `consolidate_v2`, 2026-09-08) es la
    consejería que pidió la clienta: por qué cada familia le calza, cómo se ve
    por dentro y qué oficios viven ahí. Se genera, se le muestra a la persona en
    `TuLecturaCard` y en el PDF… y **no llegaba a este prompt**, que era el que
    decidía qué programas se le recomiendan. El recomendador sólo veía
    `suggested_career_paths`: los nombres de las familias, sin su porqué.

    Dos cosas se ganan al conectarlo:

    1. **Los oficios concretos.** "Salud y cuidado animal" no se parece a ningún
       programa del catálogo; "Veterinaria" y "Zootecnia" sí. Es la misma razón
       por la que `busqueda_programas._rutas_del_perfil` los usa para el vector.
    2. **Coherencia con lo que la persona ya leyó.** El `why_match` de cada
       recomendación puede retomar el porqué que ella vio en su perfil, en vez
       de inventar uno paralelo que suene a otra lectura de la misma persona.

    Se omiten `what_its_like` y `watch_out`: están escritos para que los lea el
    estudiante, no aportan al calce con un programa, y este prompt ya carga 25
    fichas de catálogo.

    Devuelve "" en perfiles anteriores al cambio, que no traen familias.
    """
    familias = profile.career_families or []
    if not familias:
        return ""
    lineas = []
    for f in familias:
        cabeza = f"  · {f.name} (calce {f.fit_level})"
        if f.careers:
            cabeza += f" · oficios: {', '.join(f.careers)}"
        lineas.append(cabeza)
        if f.why_it_fits:
            lineas.append(f"      por qué le calza: {f.why_it_fits}")
    return "- Familias profesionales que ya le aconsejamos:\n" + "\n".join(lineas)


def _format_profile_block(profile: ConsolidatedProfile) -> str:
    holland = ", ".join(
        f"{h.code} ({h.label}) {h.score}" for h in (profile.holland_codes or [])
    ) or "—"
    dims = "; ".join(
        f"{d.name}: {d.level}" for d in (profile.personality_dimensions or [])
    ) or "—"
    bloque = (
        f"- Resumen: {profile.summary_narrative}\n"
        f"- Fortalezas: {', '.join(profile.strengths)}\n"
        f"- Intereses: {', '.join(profile.interests)}\n"
        f"- Valores: {', '.join(profile.values) or '—'}\n"
        f"- Estilo de aprendizaje: {profile.learning_style or '—'}\n"
        f"- Estilo de trabajo: {profile.work_style or '—'}\n"
        f"- Holland top: {holland}\n"
        f"- Personalidad: {dims}\n"
        f"- Caminos sugeridos: {', '.join(profile.suggested_career_paths) or '—'}\n"
        f"- Constraints: {', '.join(profile.constraints) or '—'}"
    )
    familias = _format_families_block(profile)
    return f"{bloque}\n{familias}" if familias else bloque


def _format_constraints_block(user: User, life_stage: Optional[str] = None) -> str:
    rows = []
    # A8 · la etapa va PRIMERO porque condiciona todo lo demás: de nada sirve
    # que el presupuesto alcance para una maestría si la persona está en 11°.
    etapa = academic_level.etapa_legible(life_stage)
    if etapa:
        rows.append(f"- Etapa académica: {etapa}")
        fuera = academic_level.niveles_fuera_de_alcance(life_stage)
        if fuera:
            rows.append(
                "- Niveles que TODAVÍA no puede cursar (no los recomiendes ni "
                f"los sugieras como paso inmediato): {', '.join(sorted(fuera))}"
            )
    if user.budget_band:
        rows.append(f"- Presupuesto cualitativo: {user.budget_band}")
    if user.budget_max_usd:
        rows.append(f"- Presupuesto techo: USD {user.budget_max_usd}")
    if user.preferred_countries:
        rows.append(
            f"- Países preferidos: {', '.join(user.preferred_countries)}"
        )
    if user.english_cefr_level:
        rows.append(f"- Inglés CEFR: {user.english_cefr_level}")
    return "\n".join(rows) if rows else "(sin constraints adicionales)"


def _beca_label(value: Optional[bool]) -> str:
    """P1-19 · Tri-estado de beca para el bloque que ve el modelo.

    Mismo patrón que ya usaba correctamente `hop_chat_service`: None NO es "no".
    Decirle al modelo "no" cuando el dato está sin curar lo habilita a escribir
    "este programa no cuenta con beca" como si fuera un hecho verificado.
    """
    if value is True:
        return "sí"
    if value is False:
        return "no"
    return "sin_curar"


def _format_catalog_block(catalog: List[Dict[str, Any]]) -> str:
    parts = []
    for c in catalog:
        # C1 · cost/duration con min/max NULL = "a confirmar" (catálogo real
        # sin datos financieros). JAMÁS renderizar "None-None USD".
        cost = c.get("cost") or {}
        cmin, cmax = cost.get("min"), cost.get("max")
        if cmin is None and cmax is None:
            cost_str = "a confirmar"
        else:
            lo = cmin if cmin is not None else cmax
            hi = cmax if cmax is not None else cmin
            cost_str = f"{lo}-{hi} {cost.get('currency') or 'USD'}"

        dur = c.get("duration") or {}
        dmin, dmax = dur.get("min"), dur.get("max")
        if dmin is None and dmax is None:
            dur_str = "a confirmar"
        else:
            lo = dmin if dmin is not None else dmax
            hi = dmax if dmax is not None else dmin
            dur_str = f"{lo}-{hi} {dur.get('type') or ''}".strip()

        campos = [
            f"id={c['program_id']}",
            c["program_name"],
            f"categoría={c.get('category') or '-'}",
            # A8 · el nivel crudo. Se omite la clave cuando no hay dato en vez
            # de escribir "-": el catálogo demo no trae tipo y decirle "nivel=-"
            # al modelo lo invita a razonar sobre un guion.
            *([f"nivel={c['program_type']}"] if c.get("program_type") else []),
            # S5-25 · el tipo en palabras, que es lo que verá el estudiante en la
            # tarjeta. Sin esto el modelo escribía sobre Summer Discovery como si
            # fuera una carrera, porque su `nivel` dice sólo "vacacional".
            *(
                [f"tipo={tipo_de_programa.etiqueta(c['tipo'])}"]
                if c.get("tipo") in tipo_de_programa.ETIQUETAS
                else []
            ),
            # S5-27 · el ranking como DATO. Sin ranking se dice, en vez de
            # omitirlo: si no, el modelo rellena con lo que cree saber.
            f"ranking={rankings.resumen(c.get('ranking')) or 'sin ranking'}",
            f"países={', '.join(c.get('countries') or [])}",
            f"duración={dur_str}",
            f"costo={cost_str}",
            f"budget_tier={c.get('budget_tier') or 'a confirmar'}",
            f"idioma_req={c.get('language_requirement') or '-'}",
            f"budget_fit_hint={c.get('_budget_fit_hint') or '-'}",
            # P1-19 · "sin_curar" es lo que corresponde cuando el dato es NULL.
            # Antes decía "no" para el 100% del catálogo y el modelo lo tomaba
            # como un hecho: podía escribir "no cuenta con beca" en el why_match.
            f"beca_latam={_beca_label(c.get('scholarships_for_latam'))}",
        ]
        # P2-5 · La clave se OMITE cuando no está curada (77% del catálogo), en vez
        # de escribir "ninguno": el modelo no puede distinguir "no vendemos nada
        # ahí" de "no lo tenemos cargado" si le mandamos lo mismo en ambos casos.
        if c.get("programs_offered"):
            campos.append(f"podemos_ofrecer={', '.join(c['programs_offered'])}")
        # Los programas reales de esa institución, con su nivel. Sin esto el
        # modelo escribe "te prepara para carreras de veterinaria" sobre una
        # academia de inglés, porque es lo único que puede decir con una ficha
        # que sólo trae una etiqueta. Con esto puede nombrar el programa.
        concretos = c.get("programas_concretos") or []
        if concretos:
            citados = "; ".join(
                f"{p['nombre']}" + (f" ({p['nivel']})" if p.get("nivel") else "")
                for p in concretos
            )
            campos.append(f"programas_reales={citados}")
        campos.append(f"tags={','.join(c.get('tags') or [])}")
        parts.append("- " + " · ".join(campos))
    return "\n".join(parts)


def render_recommend_prompt(
    profile: ConsolidatedProfile,
    user: User,
    catalog: List[Dict[str, Any]],
    limit: int,
    life_stage: Optional[str] = None,
) -> str:
    template = load_prompt("recommend_programs")
    return template.format(
        limit=limit,
        profile_block=_format_profile_block(profile),
        constraints_block=_format_constraints_block(user, life_stage),
        catalog_block=_format_catalog_block(catalog),
    )


# ---------------------------------------------------------------------------
# AI call
# ---------------------------------------------------------------------------


def _call_claude_for_recommendations(
    prompt: str,
    user_id: str,
    max_tokens: int = 2000,
    temperature: float = 0.2,
) -> Tuple[Optional[str], Dict[str, Any]]:
    # Fase C2: delega en el helper robusto central (timeout explícito,
    # reintentos del SDK, stop_reason=max_tokens como fallo, primer bloque
    # con .text). Antes este cliente privado llamaba al SDK pelado: sin
    # timeout (10 min default) y leyendo content[0].
    return call_claude_with_meta(
        prompt,
        session_id=user_id,
        feature="recommend_programs",
        max_tokens=max_tokens,
        temperature=temperature,
        prompt_version=PROMPT_VERSION,
    )


# ---------------------------------------------------------------------------
# Output validation against catalog (BE-04)
# ---------------------------------------------------------------------------


# Fase C/A · helper centralizado en app/core/ai_json (re-export con el
# mismo nombre privado para no romper call-sites ni tests existentes).
from app.core.ai_json import strip_code_fences as _strip_code_fences  # noqa: E402


def tramo_del_estudiante(user: User) -> Optional[str]:
    """La ruta de la malla (grado_9…12, profesional), o None si no se sabe.

    Nunca lanza: el grado afina la recomendación, no es requisito para darla.
    """
    try:
        from app.services.permisos_service import tramo_de
        return tramo_de(user)
    except Exception:
        logger.debug("no se pudo resolver el tramo del estudiante", exc_info=True)
        return None


# --- S5-27 · la mezcla que propuso Verónica (26-11 [01:06:33, 01:07:23]) -----
# Las cuentas viven aquí, en código, y no en el prompt: JP y Agustín pidieron que
# el ranking no quede a criterio de la IA [01:02:41]. La IA califica el encaje de
# cada opción; la mezcla la arma `armar_mezcla`.
#
#   - hasta 8 opciones de estudio, de las que 1-2 son de ranking alto si hay
#     alguna que encaje (aunque su afinidad sea un poco menor: es lo que pidió,
#     *"una top ranking… y dos más fácil"*), y el resto "normales";
#   - más hasta 3 experiencias (campamentos, idiomas, vacaciones), después.
#
# Son la propuesta de Verónica en la reunión, no sus criterios finales (§9 del
# TODO): cuando los mande, se ajustan aquí.
ESTUDIOS_MAX = 8
RANKING_ALTO_MAX = 2
EXPERIENCIAS_MAX = 3
# "Ranking alto" = top 200 en THE o en ARWU. Más abajo ya no es lo que una
# familia reconoce como "top ranking".
NIVELES_RANKING_ALTO = {rankings.TOP_100, rankings.TOP_200}
# Lo que se le pide a la IA: un poco más que lo que se muestra, para que la
# mezcla tenga de dónde elegir (con 11 justos, cualquier hueco la deja corta).
CANDIDATOS_IA = 13
TOTAL_RECOMENDACIONES = ESTUDIOS_MAX + EXPERIENCIAS_MAX
# Medido en producción (30 días, 20 llamadas): 5 opciones ≈ 1.026 tokens de
# salida, unos 205 por opción. 13 opciones con el `why_match` más corto que
# pide el prompt caben en ~2.600; 4.000 deja margen sin pagar de más (solo se
# cobra lo que se escribe).
MAX_TOKENS_RECOMENDACION = 4000


def _clave(r: RecommendedProgram) -> tuple:
    """S5-28 · dentro de cada grupo, primero la prioridad de la agencia y después
    la afinidad. Es lo que pidió Verónica (*"sácame los que más necesito
    promover"*): la prioridad ordena entre opciones que ya encajan, porque a la
    lista solo llega lo que la IA calificó para esta persona."""
    return (prioridad_comercial.orden(r.prioridad), -r.match_score)


def armar_mezcla(recs: List[RecommendedProgram]) -> List[RecommendedProgram]:
    """Estudios (con 1-2 de ranking alto) primero, experiencias después · S5-27.

    Pura y determinista: misma entrada, misma salida. Cada grupo va por
    prioridad de la agencia y luego por afinidad (S5-28).
    """
    por_afinidad = sorted(recs, key=_clave)
    estudios = [r for r in por_afinidad if r.tipo not in tipo_de_programa.NO_SON_ESTUDIOS]
    experiencias = [r for r in por_afinidad if r.tipo in tipo_de_programa.NO_SON_ESTUDIOS]

    altos = [r for r in estudios if r.ranking_nivel in NIVELES_RANKING_ALTO][:RANKING_ALTO_MAX]
    resto = [r for r in estudios if r not in altos]
    elegidos = altos + resto[: max(0, ESTUDIOS_MAX - len(altos))]
    # Se vuelven a ordenar: el de ranking alto entra a la lista, pero no salta
    # al primer puesto si no es el que más encaja (ni el más prioritario).
    elegidos.sort(key=_clave)
    return elegidos + experiencias[:EXPERIENCIAS_MAX]


def completar_y_ordenar_por_tipo(
    db: DBSession,
    recs: List[RecommendedProgram],
    tramo: Optional[str] = None,
) -> List[RecommendedProgram]:
    """Completa tipo y ranking de cada recomendación y arma la mezcla.

    - **Tipo (S5-25):** las recomendaciones guardadas antes no lo traen; se lee
      de `programs` sin regenerar (regenerar es volver a llamar al modelo, unos
      US$0,11 por estudiante, solo para poner una etiqueta).
    - **Ranking (S5-27):** se lee siempre de `programs`, así una recomendación
      guardada muestra el ranking vigente y no el del día en que se generó.
    - **Grado (S5-26):** a 12° no le llegan campamentos, ni de las guardadas.
    - **Mezcla (S5-27):** `armar_mezcla`.
    """
    uuids = []
    for r in recs:
        try:
            uuids.append(UUID(str(r.program_id)))
        except (TypeError, ValueError):
            pass  # id del catálogo demo · no tiene fila en `programs`
    filas = []
    if uuids:
        try:
            filas = (
                db.query(
                    Program.id, Program.type, Program.raw, Program.subject,
                    Program.country, Program.ranking, Program.priority,
                )
                .filter(Program.id.in_(uuids))
                .all()
            )
        except Exception:
            # Una etiqueta que falta no puede tumbar la lectura completa.
            logger.debug("no se pudo completar tipo y ranking", exc_info=True)
    por_id = {str(f.id): f for f in filas}
    for r in recs:
        f = por_id.get(str(r.program_id))
        if f is None:
            continue
        if not r.tipo:
            codigo = tipo_de_programa.tipo_de_ficha(f.type, f.raw, f.subject, f.country)
            if codigo:
                r.tipo = codigo
                r.tipo_label = tipo_de_programa.etiqueta(codigo)
        r.ranking_nivel = rankings.nivel(f.ranking)
        r.ranking_label = rankings.resumen(f.ranking)
        r.prioridad = prioridad_comercial.nivel(f.priority)

    # S5-26 · una recomendación guardada cuando el estudiante estaba en 11° no
    # le puede seguir mostrando campamentos ahora que está en 12°.
    recs = [r for r in recs if not tipo_de_programa.no_es_para_su_grado(r.tipo, tramo)]
    return armar_mezcla(recs)


def validate_against_catalog(
    raw_recs: List[Dict[str, Any]],
    catalog: List[Dict[str, Any]],
) -> Tuple[List[RecommendedProgram], List[str]]:
    """Drop any recommendation whose program_id is not in the filtered catalog.

    Returns (valid_list, dropped_ids).
    """
    by_id = {c["program_id"]: c for c in catalog}
    valid: List[RecommendedProgram] = []
    dropped: List[str] = []

    for r in raw_recs:
        pid = r.get("program_id")
        if pid not in by_id:
            dropped.append(str(pid))
            continue
        cat = by_id[pid]
        # Hydrate fields the model may have missed
        merged = {
            **r,
            "program_id": pid,
            "program_slug": r.get("program_slug") or cat.get("program_slug"),
            "program_name": r.get("program_name") or cat["program_name"],
            "countries": r.get("countries") or cat.get("countries", []),
            "budget_tier": r.get("budget_tier") or cat.get("budget_tier"),
            # S5-25 · del catálogo, nunca de lo que diga el modelo.
            "tipo": cat.get("tipo"),
            "tipo_label": tipo_de_programa.etiqueta(cat.get("tipo")),
            "ranking_nivel": rankings.nivel(cat.get("ranking")),
            "ranking_label": rankings.resumen(cat.get("ranking")),
        }
        # C1 · el hint puede ser "unknown" (costo a confirmar) pero el schema
        # P1-19 · Antes esto normalizaba a "match" cualquier valor no reconocido,
        # incluido "unknown". Es decir: cuando NO sabíamos el costo del programa
        # —el caso normal, porque el catálogo real trae cost_total en NULL— le
        # afirmábamos al estudiante "Dentro del presupuesto". Y lo hacía en Python,
        # así que arreglar solo el prompt no habría bastado.
        # Ahora "unknown" es un valor legítimo del schema y se preserva.
        if merged.get("budget_fit") not in ("under", "match", "stretch", "unknown"):
            hint = cat.get("_budget_fit_hint")
            merged["budget_fit"] = (
                hint if hint in ("under", "match", "stretch") else "unknown"
            )
        try:
            valid.append(RecommendedProgram(**merged))
        except Exception as e:
            logger.warning(
                "Recommendation discarded · failed schema validation",
                extra={"program_id": pid, "error": str(e)},
            )
            dropped.append(str(pid))

    return valid, dropped


def parse_recommendations(raw: str) -> List[Dict[str, Any]]:
    cleaned = _strip_code_fences(raw)
    data = json.loads(cleaned)
    recs = data.get("recommendations") or []
    if not isinstance(recs, list):
        raise ValueError("recommendations is not a list")
    return recs


# ---------------------------------------------------------------------------
# Public entrypoint
# ---------------------------------------------------------------------------


class RecommendationFailure(RuntimeError):
    """Raised when the recommender pipeline cannot produce valid output."""


def peek_recommendations_bundle(
    db: DBSession,
    user: User,
    limit: int = 5,
) -> Optional[Tuple[ConsolidatedProfile, List[RecommendedProgram], ConsolidatedProfileCache]]:
    """Probe de SOLO-LECTURA del bundle cacheado vigente (fix 503 H12).

    Devuelve (profile, recs, cache_row) únicamente si TODO está en cache y
    vigente (hash del perfil + recomendaciones que referencian el catálogo
    actual). Si haría falta generar (= llamada IA de ~45s), devuelve None y
    NUNCA llama a la IA — el endpoint decide encolar la generación en
    background en vez de estallar contra el timeout de 30s del router.
    """
    inputs = gather_user_inputs(db, user)
    expected_hash = hash_inputs(inputs)
    cache_row = get_cached_profile(db, user.id)
    if cache_row is None or not _is_cache_valid(cache_row, expected_hash):
        return None
    try:
        profile = ConsolidatedProfile(**cache_row.profile_data)
    except Exception:
        return None
    recs_data = cache_row.recommendations_data
    if not isinstance(recs_data, list) or not recs_data:
        return None
    try:
        recs = [RecommendedProgram(**r) for r in recs_data]
    except Exception:
        return None
    if not _cached_recs_match_catalog(db, recs):
        return None
    # La mezcla se arma sobre la lista completa y DESPUÉS se corta: quien pide 3
    # (la tarjeta de inicio) ve las 3 primeras de la mezcla, no una mezcla de 3.
    return profile, completar_y_ordenar_por_tipo(
        db, recs, tramo_del_estudiante(user)
    )[:limit], cache_row


def leer_lectura_guardada(
    db: DBSession,
    user: User,
    limit: int = 5,
) -> Optional[Tuple[ConsolidatedProfile, List[RecommendedProgram], ConsolidatedProfileCache, bool]]:
    """Lo que el estudiante ya tiene guardado, sin generar nada · 2026-11-29.

    Abrir una pantalla nunca genera IA (auditoría UI/UX del 29-11): el GET lee
    esto y nada más. Devuelve `(profile, recs, cache_row, desactualizada)` o None
    si no hay una lectura que mostrar.

    `desactualizada` es True solo cuando **cambiaron los insumos**: llegó un test
    nuevo (hash distinto o `invalidated_at`), o las recomendaciones apuntan a
    programas que ya no están en el catálogo. Ahí se le muestra lo guardado con
    un aviso y un botón para actualizarla.

    Lo que vence por **tiempo** (TTL de 24 h) o por **versión del prompt** NO la
    vuelve desactualizada: con los mismos insumos la lectura sigue diciendo lo
    mismo. Antes eso bastaba para regenerar al abrir: cada estudiante que volvía
    al día siguiente gastaba dos llamadas (~US$0,11) por una lectura idéntica.
    """
    cache_row = get_cached_profile(db, user.id)
    if cache_row is None or not cache_row.profile_data:
        return None
    try:
        profile = ConsolidatedProfile(**cache_row.profile_data)
    except Exception:
        return None
    recs_data = cache_row.recommendations_data
    if not isinstance(recs_data, list) or not recs_data:
        return None
    try:
        recs = [RecommendedProgram(**r) for r in recs_data]
    except Exception:
        return None

    expected_hash = hash_inputs(gather_user_inputs(db, user))
    desactualizada = (
        cache_row.invalidated_at is not None
        or cache_row.profile_hash != expected_hash
    )
    if not _cached_recs_match_catalog(db, recs):
        # Programas que ya no existen: no se muestran (llevarían a una ficha
        # vacía). El perfil sí, porque es de la persona y sigue siendo suyo.
        desactualizada = True
        recs = []
    ordenadas = completar_y_ordenar_por_tipo(db, recs, tramo_del_estudiante(user))[:limit] if recs else []
    return profile, ordenadas, cache_row, desactualizada


def user_has_tests(db: DBSession, user: User) -> bool:
    """Chequeo barato (solo DB) de si el estudiante ya tiene tests — para que
    los endpoints devuelvan `empty` sin encolar una generación que fallaría
    con NoTestsAvailable en background."""
    return bool(gather_user_inputs(db, user)["tests"])


def generate_recommendations(
    db: DBSession,
    user: User,
    limit: int = 5,
    force_refresh: bool = False,
) -> Tuple[ConsolidatedProfile, List[RecommendedProgram], ConsolidatedProfileCache, bool]:
    """End-to-end · returns (profile, recommendations, cache_row, cached_flag).

    cached_flag is True when both profile AND recommendations came from cache.
    """
    # 1) Profile (own cache)
    try:
        profile, cache_row, profile_cached = generate_or_get_profile(
            db, user, force_refresh=force_refresh
        )
    except ConsolidationFailure:
        raise

    # 2) If profile was cached AND we already have recommendations stored,
    #    AND not forcing refresh, reuse them.
    if (
        profile_cached
        and not force_refresh
        and cache_row.recommendations_data
        and isinstance(cache_row.recommendations_data, list)
        and len(cache_row.recommendations_data) > 0
    ):
        try:
            recs = [RecommendedProgram(**r) for r in cache_row.recommendations_data]
        except Exception as e:
            logger.warning(
                "Cached recommendations corrupted · regenerating",
                extra={"user_id": str(user.id), "error": str(e)},
            )
        else:
            if _cached_recs_match_catalog(db, recs):
                logger.info(
                    "Recommendation cache HIT",
                    extra={"user_id": str(user.id), "count": len(recs)},
                )
                return profile, completar_y_ordenar_por_tipo(
                    db, recs, tramo_del_estudiante(user)
                )[:limit], cache_row, True
            logger.info(
                "Recommendation cache STALE · referencias fuera del catálogo "
                "vigente · regenerando",
                extra={"user_id": str(user.id)},
            )

    # 3) Filter catalog · C1: fuente real (tabla programs · 2.511) con
    #    fallback al demo estático si la tabla está vacía (dev sin seed).
    catalog_source = _get_catalog_source(db)
    life_stage = etapa_de_vida(db, user)

    # Qué enseña de verdad cada institución, dentro de lo que le interesa a esta
    # persona. Una sola consulta para todo el catálogo · ver
    # `programas_concretos_por_ficha` para por qué esto existe.
    areas_afines = areas_afines_del_perfil(profile)
    por_ficha = programas_concretos_por_ficha(
        db,
        [str(o["id"]) for o in catalog_source if o.get("id")],
        areas_afines,
    )
    if por_ficha:
        logger.info(
            "Puente de catálogos · %d fichas con programas concretos en %s",
            len(por_ficha), ", ".join(areas_afines[:3]),
            extra={"user_id": str(user.id)},
        )

    tramo = tramo_del_estudiante(user)
    catalog = filter_catalog(
        user, profile, catalog=catalog_source, life_stage=life_stage,
        programas_por_ficha=por_ficha, tramo=tramo,
    )
    if not catalog:
        raise RecommendationFailure(
            "No hay programas en el catálogo que cumplan tus filtros básicos."
        )

    # 4) Render + call
    # S5-27 · a la IA se le piden siempre CANDIDATOS_IA, sin importar cuántas
    # pidió la pantalla: lo que se genera se guarda y lo leen todas (la tarjeta
    # de inicio pide 3, el perfil pide la mezcla entera). Generar con el
    # `limit` de quien llegó primero dejaba la lectura completa con 3 opciones.
    prompt = render_recommend_prompt(
        profile, user, catalog, limit=CANDIDATOS_IA, life_stage=life_stage
    )
    raw, metadata = _call_claude_for_recommendations(
        prompt, str(user.id), max_tokens=MAX_TOKENS_RECOMENDACION
    )

    # Tracking M-001 · best-effort (record_ai_usage nunca lanza). Se registra
    # también el intento fallido (tokens None) para que el panel vea errores.
    record_ai_usage(
        db,
        provider="anthropic",
        model=metadata.get("model") or settings.ai_model,
        feature="recommend_programs",
        tokens_input=metadata.get("tokens_input"),
        tokens_output=metadata.get("tokens_output"),
        latency_ms=metadata.get("latency_ms"),
        user_id=user.id,
    )

    if raw is None:
        raise RecommendationFailure(
            "El motor de recomendación no respondió · reintenta en breve."
        )

    # 5) Parse + validate
    try:
        raw_recs = parse_recommendations(raw)
    except Exception as e:
        logger.error(
            "Failed to parse recommendations JSON",
            extra={"user_id": str(user.id), "error": str(e), "raw_preview": (raw or "")[:300]},
        )
        raise RecommendationFailure(
            "Recomendaciones no disponibles · reintenta en breve."
        ) from e

    valid_recs, dropped_ids = validate_against_catalog(raw_recs, catalog)
    if dropped_ids:
        logger.warning(
            "Discarded hallucinated program_ids",
            extra={"user_id": str(user.id), "dropped": dropped_ids[:10], "count": len(dropped_ids)},
        )

    valid_recs = completar_y_ordenar_por_tipo(db, valid_recs, tramo)

    if not valid_recs:
        raise RecommendationFailure(
            "El recomendador devolvió 0 programas válidos · reintenta en breve."
        )

    # 6) Persist
    cache_row.recommendations_data = [r.model_dump(mode="json") for r in valid_recs]
    cache_row.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(cache_row)

    return profile, valid_recs[:limit], cache_row, False
