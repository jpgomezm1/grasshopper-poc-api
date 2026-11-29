"""Student-facing offers (`/v1/ofertas`) · GH-CATALOG-UNIFY 2026-05-05.

Hasta antes de este sprint, este router leía de `app.data.ofertas` (un módulo
con datos hardcoded del POC original). El catálogo real que el super_admin
gestiona está en la tabla `programs` (Program model · 50+ items con seed).
La inconsistencia hacía que el student viera un catálogo distinto del admin.

Este módulo ahora lee siempre de la tabla `programs` y mapea cada `Program`
al contrato `Oferta` que espera el frontend (src/lib/types/ofertas.ts).
El módulo `app.data.ofertas` queda como dead code · puede borrarse en sprint
de cleanup.
"""
from __future__ import annotations

import logging

from typing import Any, Optional, List
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session as DBSession, load_only

from app.api.v1.auth import get_current_user
from app.db.database import get_db
from app.db.models import Program, SavedOferta, User
from app.services import admission_fit_service, busqueda_programas
from app.services.catalog_service import display_name_for_program
from app.services import prioridad_comercial
from app.services.tipo_de_programa import etiqueta as etiqueta_tipo, tipo_de_ficha
from app.data import costos_referencia

logger = logging.getLogger(__name__)


def _pais_visible(pais: Optional[str]) -> str:
    """El nombre en español del país, o el texto tal cual si no se reconoce."""
    from app.services.lugares import pais_canonico

    canonico = pais_canonico(pais)
    if canonico:
        return canonico.nombre
    # "International"/"ASIA" no son países (ver `lugares.py`), pero tampoco
    # pueden llegar en inglés a la tarjeta · auditoría UI/UX 29-11.
    from app.services.texto_visible import pais_visible

    return pais_visible(pais)

from app.api.v1.llave_plan import requiere  # noqa: E402

# D-3 · Sprint 4 · la llave del plan, para TODO este router: programas y universidades son pago.
# Ver `app/api/v1/llave_plan.py` y la matriz en `app/data/permisos.py`.
router = APIRouter(prefix="/ofertas", tags=["Ofertas"], dependencies=[Depends(requiere("programas"))])


# ---------------------------------------------------------------------------
# Mapping helpers · Program → Oferta contract
# ---------------------------------------------------------------------------

# Program.type uses values from Excel import (pregrado · maestria · mba · etc.)
# Oferta.category uses the legacy POC enum the frontend already understands.
def orden_del_catalogo():
    """A8 · El orden en que el estudiante ve el catálogo.

    Verónica, 21-07: *"¿tengo cómo ponerle estrellas para que determine qué
    sale primero?"*. Primero lo que la agencia priorizó (10 → 1), con lo no
    priorizado en el medio (S5-28, ver `prioridad_comercial.py`), y después por
    nombre como siempre.

    Ojo con los NULL: **en Postgres, `ORDER BY x DESC` los pone PRIMERO** y
    SQLite (los tests) al revés. Por eso el NULL se convierte en número antes
    de ordenar, y hay un test que compila esto contra el dialecto de Postgres.

    Vive en una función y no inline para que el test pueda afirmar sobre EL
    MISMO objeto que usa el endpoint · misma regla que `nextStep.ts` en el
    front: una decisión, una función.
    """
    # S5-28 · `coalesce` en vez de `nullslast`: lo no priorizado cuenta como el
    # neutro (5), entre la prioridad 2 y la 3. Así la 3 ("casi no trabajo con
    # ellos") sale después del resto y no antes, como pasaba con NULLS LAST. Y
    # de paso se acaba el problema de dónde pone Postgres los NULL.
    return (
        func.coalesce(Program.priority, prioridad_comercial.NEUTRO).desc(),
        Program.name.asc(),
    )


_TYPE_TO_CATEGORY = {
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

_CATEGORY_TO_TYPES = {
    "carrera_completa": [
        "pregrado",
        "maestria",
        "mba",
        "posgrado",
        "doctorado",
        "especializacion",
    ],
    "certificacion_corta": ["diplomado", "curso_corto", "bootcamp"],
    "curso_idiomas": ["vacacional"],
    "semestre_academico": ["intercambio", "secundaria"],
    "work_travel": [],  # No hay equivalente en programs
    "practicas": [],
    "voluntariado": [],
}

_BUDGET_TIER_DB_TO_OFERTA = {
    "low": "bajo",
    "medium": "medio",
    "high": "alto",
    "premium": "alto",
}

_BUDGET_TIER_OFERTA_TO_DB = {
    "bajo": ["low"],
    "medio": ["medium"],
    "alto": ["high", "premium"],
}


def _language_level(req: Optional[str]) -> str:
    """Heurística para mapear language_requirement (texto libre) a nivel."""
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


_DEFAULT_FEATURED_IMAGE = (
    "https://images.unsplash.com/photo-1523050854058-8df90110c9f1?w=1200&h=600&fit=crop"
)


def _coerce_bool(v: Any) -> bool:
    """Normaliza a booleano real un valor que viene de JSON externo (curación/import).

    El JSON `scholarships` lo puebla un proceso externo, así que un campo puede
    llegar como `True`, `"true"`, `1`, pero también como `"false"`/`"no"`/`0`
    (todos strings/números). Sin esta normalización, el string `"false"` sería
    *truthy* y encendería la beca por error.
    """
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v == 1
    if isinstance(v, str):
        return v.strip().lower() in {"true", "1", "yes", "sí", "si", "y"}
    return False


def _has_latam_scholarship(p: Program) -> bool:
    """F-003 · ¿la oferta tiene beca curada para LatAm?

    Fuente primaria: el flag booleano `scholarships_for_latam` (curado por el
    admin en el catálogo). Como respaldo, se deriva del JSON `scholarships` si
    alguna entrada está marcada elegible para LatAm — así el flag se enciende
    solo cuando llegue ese dato (vía import/curación), sin tocar nada más.
    """
    if p.scholarships_for_latam is True:
        return True
    sch = p.scholarships if isinstance(p.scholarships, list) else []
    for s in sch:
        if isinstance(s, dict) and (
            _coerce_bool(s.get("latam_eligible")) or _coerce_bool(s.get("for_latam"))
        ):
            return True
    return False


def _program_to_oferta(p: Program) -> dict:
    """Map a Program row to the Oferta schema (frontend contract)."""
    images = p.images if isinstance(p.images, list) else []
    image_urls = [img.get("url") for img in images if isinstance(img, dict) and img.get("url")]
    featured_image = image_urls[0] if image_urls else _DEFAULT_FEATURED_IMAGE

    # R3-01 · nombre visible: si la fila es institución-como-programa
    # (catálogo real a nivel institución), componer con subject/tipo para que
    # la card lea como oferta de formación y no como universidad pelada.
    # Auditoría UI/UX 29-11 · el nombre y la descripción del catálogo llegan con
    # la marca vieja ("catálogo oficial de Grasshopper"), "advisor" y el país y
    # el tipo en inglés. Se limpian aquí, al presentar (ver `texto_visible.py`).
    from app.services.texto_visible import descripcion_de_programa, nombre_de_programa

    display = nombre_de_programa(display_name_for_program(
        p.name, p.institution, p.subject, p.area, p.type
    ))
    descripcion = descripcion_de_programa(p.description_long)

    short_desc = ""
    if descripcion:
        short_desc = (
            descripcion[:197] + "..."
            if len(descripcion) > 200
            else descripcion
        )
    else:
        short_desc = f"{display} · {p.institution}, {_pais_visible(p.country)}"

    deadlines: list = []
    if isinstance(p.admission_dates, list):
        for d in p.admission_dates:
            if isinstance(d, dict) and d.get("date"):
                deadlines.append(
                    {
                        "name": d.get("name") or "Convocatoria",
                        "date": d.get("date"),
                        "type": d.get("type") or "application",
                    }
                )

    _tipo = tipo_de_ficha(p.type, p.raw, p.subject, p.country)

    return {
        "id": str(p.id),
        "slug": p.slug,
        "name": display,
        "shortDescription": short_desc,
        "fullDescription": descripcion
        or f"{display}, ofrecido por {p.institution} en {_pais_visible(p.country)}.",
        "highlights": p.highlights if isinstance(p.highlights, list) else [],
        "category": _TYPE_TO_CATEGORY.get(p.type, "carrera_completa"),
        # S5-25 · `category` es el balde viejo del POC (manda todo `vacacional` a
        # "Cursos de idiomas", incluidos los campamentos). La etiqueta que ve el
        # estudiante sale de `tipoLabel`; ver `tipo_de_programa.py`.
        "tipo": _tipo,
        "tipoLabel": etiqueta_tipo(_tipo),
        "tags": p.tags if isinstance(p.tags, list) else [],
        "provider": {
            "id": p.program_id,
            "name": p.institution,
            "logo": p.institution_logo_url or "",
            "verified": True,
        },
        # Auditoría 2026-11-02 (E11-10): el catálogo trae el país como se extrajo
        # ("Spain", "USA") y las tarjetas lo mostraban en inglés; el filtro del
        # front, en cambio, ofrece nombres en español y nunca encontraba nada.
        # El nombre canónico (`lugares`) arregla las dos cosas.
        "countries": [_pais_visible(p.country)],
        "cities": [p.city] if p.city else [],
        # cost/duration/budgetTier pueden ser NULL ("a confirmar") cuando la
        # oferta viene del catálogo real sin datos financieros (GH-CATALOG-REAL).
        "duration": {
            "min": p.duration_months,
            "max": p.duration_months,
            "type": "meses",
        },
        "cost": {
            "min": p.cost_total,
            "max": p.cost_total,
            "currency": p.currency,
            "includes": [],
            "excludes": [],
            # SB-05 · Sebastián: "una familia colombiana piensa en pesos". El
            # equivalente es aproximado (tasa de referencia del mes, ver
            # `costos_referencia`) y el front lo dice. NULL sin precio.
            "cop": costos_referencia.precio_en_cop(p.cost_total, p.cost_total, p.currency),
        },
        # SB-05 · matrícula + vida + visa del país, estimado. NULL si el país
        # no está en la tabla de referencia: sin fuente no se da total. Sin
        # matrícula trae vida y visa, con `total` en NULL.
        "costoEstimado": costos_referencia.costo_estimado(
            pais=p.country,
            matricula=p.cost_total,
            moneda=p.currency,
            duracion_meses=p.duration_months,
            # getattr: varios tests arman la fila con un SimpleNamespace que no
            # trae las columnas nuevas; en una fila de verdad siempre existe.
            vida_ciudad_usd_anual=getattr(p, "living_cost_city_usd_year", None),
        ),
        "budgetTier": _BUDGET_TIER_DB_TO_OFERTA.get(p.budget_tier) if p.budget_tier else None,
        "eligibility": {
            "requiredDocuments": [],
            "languageRequirement": _language_level(p.language_requirement),
            "languageTests": [p.language_requirement_detail]
            if p.language_requirement_detail
            else [],
        },
        "startDates": [],
        "deadlines": deadlines,
        "featuredImage": featured_image,
        "media": [{"type": "image", "url": u} for u in image_urls],
        "featured": False,
        "active": p.active,
        # D-002 · clasificación Reach/Match/Safety (None si el programa no tiene
        # variables de admisión curadas). Sin métricas del estudiante hoy →
        # se basa en la selectividad del programa (acceptance_rate).
        "admissionFit": admission_fit_service.classify(p),
        # F-003 · beca curada para LatAm (flag o derivado del JSON scholarships)
        "scholarshipsForLatam": _has_latam_scholarship(p),
    }


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.get("")
def list_ofertas(
    category: Optional[str] = None,
    countries: Optional[str] = None,
    budgetTier: Optional[str] = None,
    durationType: Optional[str] = None,
    minDuration: Optional[int] = None,
    maxDuration: Optional[int] = None,
    languageRequirement: Optional[str] = None,
    searchQuery: Optional[str] = None,
    scholarshipsForLatam: Optional[bool] = None,
    # El lugar viene como la clave que produce `services/lugares.clave_lugar()`
    # (`gb:london`). Se filtra por clave y no por `city`/`country` sueltos
    # porque es lo único que cruza los dos idiomas del catálogo: pedir
    # `city=London` dejaría fuera las fichas que dicen `Londres`.
    lugar: Optional[str] = None,
    # B-051 · la lista completa (2.511 programas) pesaba varios MB por
    # fullDescription/media, que la UI de lista nunca muestra (las cards usan
    # shortDescription + portadas temáticas; el detalle hace su propio fetch
    # por slug). slim=true los omite; limit corta la cola (p.ej. el detalle
    # solo necesita un puñado de "relacionadas" de su categoría).
    slim: bool = False,
    limit: Optional[int] = None,
    # El orden personal se puede apagar · el panel de la agencia necesita ver el
    # catálogo tal como lo ordenó la clienta, no como se lo ordenamos a un alumno.
    personalizar: bool = True,
    current_user: User = Depends(get_current_user),
    db: DBSession = Depends(get_db),
):
    q = db.query(Program).filter(Program.active == True)  # noqa: E712

    if slim:
        # B-051 · no traer de la BD las columnas JSON pesadas que el mapper
        # nunca lee (raw = la fila entera del Excel, syllabus, testimonials,
        # ...). Cualquier columna nueva que _program_to_oferta o
        # admission_fit_service.classify empiecen a leer debe agregarse acá.
        #
        # 2026-08-10 · faltaban `subject` y `area`, y el aviso de arriba explica
        # exactamente por qué dolía: el mapper SÍ las lee, así que SQLAlchemy las
        # pedía **una por una** — dos consultas extra por fila, 2.508 filas, unos
        # 169 ms cada una. Medido: el catálogo tardaba **7 minutos** en vez de
        # 2 segundos, sin un solo error en consola. La lista se quedaba cargando
        # y el estudiante nunca veía nada.
        #
        # Hay un test que compara esta lista contra lo que el mapper lee de
        # verdad, para que la próxima columna no se olvide otra vez.
        q = q.options(load_only(
            Program.id, Program.program_id, Program.name, Program.slug,
            Program.country, Program.city, Program.institution,
            Program.institution_logo_url, Program.type,
            Program.duration_months, Program.cost_total, Program.currency,
            Program.budget_tier, Program.language_requirement,
            Program.language_requirement_detail, Program.active,
            Program.description_long, Program.images, Program.highlights,
            Program.admission_dates, Program.scholarships, Program.tags,
            Program.scholarships_for_latam, Program.acceptance_rate,
            Program.avg_admitted_gpa, Program.avg_admitted_gpa_scale,
            Program.min_sat, Program.avg_sat,
            Program.min_english_level,
            Program.subject, Program.area,
            # SB-05 · el costo de vida de la ciudad, si la agencia lo cargó,
            # le gana a la cifra del país en `costoEstimado`.
            Program.living_cost_city_usd_year,
            # S5-25 · `raw.category` (la clase de institución) decide si la
            # ficha es un campamento o una academia de idiomas.
            Program.raw,
        ))

    if category:
        types = _CATEGORY_TO_TYPES.get(category)
        if types:
            q = q.filter(Program.type.in_(types))
        else:
            # categoría sin equivalente en programs (work_travel, etc.) → vacío
            return []

    if countries:
        country_list = [c.strip() for c in countries.split(",") if c.strip()]
        if country_list:
            q = q.filter(Program.country.in_(country_list))

    if budgetTier:
        db_tiers = _BUDGET_TIER_OFERTA_TO_DB.get(budgetTier)
        if db_tiers:
            q = q.filter(Program.budget_tier.in_(db_tiers))

    # Duration filters · Program.duration_months es la unidad canónica
    if minDuration is not None:
        # Si el cliente pide minDuration en semanas, convertimos aproximado
        if durationType == "semanas":
            q = q.filter(Program.duration_months >= max(1, minDuration // 4))
        elif durationType == "semestres":
            q = q.filter(Program.duration_months >= minDuration * 6)
        else:
            q = q.filter(Program.duration_months >= minDuration)

    if maxDuration is not None:
        if durationType == "semanas":
            q = q.filter(Program.duration_months <= max(1, maxDuration // 4))
        elif durationType == "semestres":
            q = q.filter(Program.duration_months <= maxDuration * 6)
        else:
            q = q.filter(Program.duration_months <= maxDuration)

    if searchQuery:
        like = f"%{searchQuery}%"
        q = q.filter(
            or_(
                Program.name.ilike(like),
                Program.institution.ilike(like),
                Program.country.ilike(like),
                Program.city.ilike(like),
                Program.subject.ilike(like),
                Program.area.ilike(like),
            )
        )

    programs = q.order_by(*orden_del_catalogo()).all()

    # Filtro por lugar · va aquí, sobre las filas ya cargadas, y no como un
    # WHERE: la clave se calcula en Python a partir de `city` + `country`
    # (`services/lugares.py`), así que no hay columna contra la que comparar.
    # Con 2.508 filas el coste es despreciable frente a mantener la clave
    # duplicada en la base y tener que rehacerla cada vez que cambie la tabla
    # de equivalencias.
    if lugar:
        from app.services.lugares import clave_lugar

        buscada = lugar.strip().lower()
        programs = [
            p for p in programs if clave_lugar(p.city, p.country) == buscada
        ]

    # El catálogo se reordena por afinidad con el perfil del estudiante · lo que
    # ve primero es lo que más se parece a lo que ha ido contando en la app.
    #
    # Va ANTES de mapear y de `limit`, no después: `limit` corta la cola, así que
    # ordenar después dejaría fuera justo lo más pertinente.
    #
    # Las fichas sin vector quedan **al final**, conservando entre ellas el orden
    # original (prioridad comercial y luego nombre). Hoy no hay ninguna —las
    # 2.511 activas están embebidas—, pero una ficha nueva cargada por la agencia
    # aparece sin vector hasta que se corra el script, y es preferible que caiga
    # al final a que se cuele arriba con un puntaje inventado.
    #
    # Sin perfil (recién registrado, o el proveedor caído) no se reordena nada y
    # el catálogo conserva el orden que pidió la clienta.
    if personalizar:
        try:
            perfil = busqueda_programas.perfil_del_usuario(db, current_user)
            vector = busqueda_programas.vector_del_perfil_sync(db, perfil, current_user)
            puntajes = busqueda_programas.orden_personal_del_catalogo(db, vector)
            if puntajes:
                orden_base = {p.id: i for i, p in enumerate(programs)}
                programs.sort(
                    key=lambda p: (
                        -puntajes.get(str(p.id), float("-inf")),
                        orden_base[p.id],
                    )
                )
        except Exception:
            # Que el orden personal falle no puede dejar al estudiante sin
            # catálogo · se sigue con el de siempre.
            logger.warning("catálogo sin orden personal", exc_info=True)

    ofertas = [_program_to_oferta(p) for p in programs]

    # languageRequirement filter post-mapping (porque la columna es texto libre)
    if languageRequirement:
        ofertas = [
            o
            for o in ofertas
            if o["eligibility"]["languageRequirement"] == languageRequirement
        ]

    # F-003 · filtro de becas LatAm post-mapping (el flag se deriva, no es columna pura)
    if scholarshipsForLatam is not None:
        ofertas = [o for o in ofertas if o["scholarshipsForLatam"] == scholarshipsForLatam]

    # B-051 · limit DESPUÉS de todos los filtros (pre-filtro devolvería menos
    # resultados de los pedidos).
    if limit is not None and limit > 0:
        ofertas = ofertas[:limit]

    if slim:
        for o in ofertas:
            o["fullDescription"] = ""
            o["media"] = []

    return ofertas


@router.get("/featured")
def list_featured(
    current_user: User = Depends(get_current_user),
    db: DBSession = Depends(get_db),
):
    """Top 6 programs activos · ordenados por institution + name (placeholder
    hasta que existe campo `featured` en Program)."""
    programs = (
        db.query(Program)
        .filter(Program.active == True)  # noqa: E712
        .order_by(Program.institution.asc(), Program.name.asc())
        .limit(6)
        .all()
    )
    return [_program_to_oferta(p) for p in programs]


# --- Saved Ofertas ---


class SaveOfertaRequest(BaseModel):
    oferta_id: str


def _programa_por_id_o_slug(db: DBSession, ident: str) -> Optional[Program]:
    """El catálogo identifica una oferta por su UUID (`oferta.id`), pero hay
    enlaces y filas viejas con el slug · se aceptan los dos."""
    try:
        return db.query(Program).filter(Program.id == UUID(ident)).first()
    except ValueError:
        return db.query(Program).filter(Program.slug == ident).first()


def _guardada(s: SavedOferta, oferta: Optional[dict] = None, con_oferta: bool = False) -> dict:
    fila = {
        "id": str(s.id),
        "ofertaId": s.oferta_id,
        "savedAt": s.created_at.isoformat(),
        "status": s.status,
    }
    if con_oferta:
        fila["oferta"] = oferta
    return fila


@router.get("/saved")
def list_saved_ofertas(
    current_user: User = Depends(get_current_user),
    db: DBSession = Depends(get_db),
):
    saved = (
        db.query(SavedOferta)
        .filter(SavedOferta.user_id == current_user.id)
        .order_by(SavedOferta.created_at.desc())
        .all()
    )

    # Auditoría UI/UX 29-11 (ofertas O-3) · la vista "Guardados" necesita la
    # oferta entera, no sólo el id: sin esto el front tendría que descargar el
    # catálogo completo (2.508 filas) para pintar tres tarjetas. Se resuelven
    # todas en DOS consultas (UUIDs y slugs), no una por fila.
    uuids: List[UUID] = []
    slugs: List[str] = []
    for s in saved:
        try:
            uuids.append(UUID(s.oferta_id))
        except ValueError:
            slugs.append(s.oferta_id)
    por_ident: dict = {}
    if uuids:
        for p in db.query(Program).filter(Program.id.in_(uuids)).all():
            por_ident[str(p.id)] = p
    if slugs:
        for p in db.query(Program).filter(Program.slug.in_(slugs)).all():
            por_ident[p.slug] = p

    salida = []
    for s in saved:
        p = por_ident.get(s.oferta_id)
        # `oferta: null` = el programa salió del catálogo después de guardarlo.
        # La fila se devuelve igual: borrarla en silencio sería justo lo que la
        # auditoría criticó ("yo lo guardé y ya no está"). El front lo dice y
        # ofrece quitarla.
        oferta = _program_to_oferta(p) if p is not None and p.active else None
        salida.append(_guardada(s, oferta, con_oferta=True))
    return salida


@router.post("/saved")
def save_oferta(
    body: SaveOfertaRequest,
    current_user: User = Depends(get_current_user),
    db: DBSession = Depends(get_db),
):
    # Antes se guardaba cualquier texto que llegara: un id que no es de ningún
    # programa quedaba como un favorito fantasma que ninguna vista puede pintar
    # (y que cuenta en el avance del colegio, `school_panel_service`).
    ident = (body.oferta_id or "").strip()
    p = _programa_por_id_o_slug(db, ident) if ident else None
    if p is None or not p.active:
        raise HTTPException(status_code=404, detail="Ese programa ya no está en el catálogo.")
    # Se guarda siempre el UUID, que es lo que el front usa como `oferta.id`:
    # guardar por slug y desguardar por id dejaría la fila viva.
    canonico = str(p.id)

    existing = (
        db.query(SavedOferta)
        .filter(
            SavedOferta.user_id == current_user.id,
            SavedOferta.oferta_id.in_({canonico, ident, p.slug}),
        )
        .first()
    )
    if existing:
        return _guardada(existing)

    saved = SavedOferta(user_id=current_user.id, oferta_id=canonico)
    db.add(saved)
    try:
        db.commit()
    except IntegrityError:
        # Doble toque en el corazón: dos POST casi simultáneos. El segundo choca
        # con `uq_user_oferta`; el resultado que quería el estudiante ya existe.
        db.rollback()
        existing = (
            db.query(SavedOferta)
            .filter(SavedOferta.user_id == current_user.id, SavedOferta.oferta_id == canonico)
            .first()
        )
        if existing:
            return _guardada(existing)
        raise
    db.refresh(saved)
    return _guardada(saved)


@router.delete("/saved/{oferta_id}")
def unsave_oferta(
    oferta_id: str,
    current_user: User = Depends(get_current_user),
    db: DBSession = Depends(get_db),
):
    # Se borra por el id que llegue Y por su equivalente (UUID ↔ slug): una
    # fila vieja guardada por slug no puede quedar viva cuando el front, que
    # sólo conoce el UUID, la quita.
    idents = {oferta_id}
    p = _programa_por_id_o_slug(db, oferta_id)
    if p is not None:
        idents.update({str(p.id), p.slug})
    filas = (
        db.query(SavedOferta)
        .filter(
            SavedOferta.user_id == current_user.id,
            SavedOferta.oferta_id.in_(idents),
        )
        .all()
    )
    for fila in filas:
        db.delete(fila)
    if filas:
        db.commit()
    return {"ok": True}


# --- Detail · slug-based ---


@router.get("/{slug}")
def get_oferta(
    slug: str,
    current_user: User = Depends(get_current_user),
    db: DBSession = Depends(get_db),
):
    p = db.query(Program).filter(Program.slug == slug).first()
    if not p:
        return None
    return _program_to_oferta(p)


# --- Compare · accepts UUIDs (Program.id) or slugs ---


@router.get("/compare/{ids}")
def compare_ofertas(
    ids: str,
    current_user: User = Depends(get_current_user),
    db: DBSession = Depends(get_db),
):
    id_list = [x.strip() for x in ids.split(",") if x.strip()]
    if not id_list:
        return []

    # Soporta UUIDs y slugs en el mismo path
    uuid_ids: List[UUID] = []
    slug_ids: List[str] = []
    for raw in id_list:
        try:
            uuid_ids.append(UUID(raw))
        except ValueError:
            slug_ids.append(raw)

    q = db.query(Program)
    conds = []
    if uuid_ids:
        conds.append(Program.id.in_(uuid_ids))
    if slug_ids:
        conds.append(Program.slug.in_(slug_ids))
    if not conds:
        return []
    q = q.filter(or_(*conds))
    return [_program_to_oferta(p) for p in q.all()]
