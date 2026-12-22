"""Catálogo para las asesoras comerciales (`/v1/asesoria`) · lo consume el MCP.

Las asesoras de la agencia atienden familias desde Claude, con un conector
personalizado (el MCP `mentoring-mcp`, desplegado en Vercel). Ese MCP no toca la
base: le pregunta a esta API. Decidido el 2026-12-07.

## Por qué un router aparte y no reusar `/busqueda`

`/busqueda` arma todo desde el **estudiante autenticado** —su etapa de vida, sus
tests, lo que escribió—, y lo hace a propósito: un endpoint que aceptara el
perfil por parámetro permitiría pedir recomendaciones "como si fuera otra
persona" (ver el docstring de `busqueda.py`). Una asesora necesita justo lo
contrario: buscar *por* una familia que no tiene cuenta, diciendo ella la etapa,
el país y lo que la persona quiere.

Lo que **no** se duplica es el motor. Todo pasa por `busqueda_programas`: el
filtro duro en SQL (activo, enlace no caído, nivel viable para la etapa, lo que
la agencia puede vender), el intérprete de texto y el orden semántico. Si el
MCP reescribiera esas reglas en otro repo, en dos meses habría dos catálogos que
no coinciden — el error nº1 del `CLAUDE.md`.

## Lo que no expone, y es deliberado

- **Nada de estudiantes, leads ni Bitrix.** Fase 1 es sólo catálogo: no hay
  datos personales, y muchos de nuestros usuarios son menores.
- **Ni comisiones ni contactos de las instituciones.** `institutions_catalog`
  los tiene, pero lo que devuelve Claude termina copiado en un WhatsApp a una
  familia. Si la agencia los quiere en el conector, se decide aparte.
- **Ni precios, ni becas, ni visas.** No es que falten aquí: no existen en la
  base (50 de 2.508 fichas tienen costo; becas y visa, cero). Inventarlos o
  mostrarlos vacíos invitaría a estimarlos, y una familia decide miles de
  dólares sobre eso. Cada programa trae en cambio su fuente oficial y su
  `confianza`, para que la asesora confirme antes de prometer.

  **Actualizado 2026-12-19 (decisión de JP):** requisitos, fechas, visas y costos
  *de referencia* sí salen, pero solo de las fichas verificadas (`fichas.py`):
  cada dato con la URL oficial de donde salió, la fecha y si sigue vigente. Lo
  que nadie investigó sigue sin existir, que es lo que evita inventarlo.

## Autenticación

Un token de servicio compartido entre Heroku (`MCP_SERVICE_TOKEN`) y Vercel, en
el header `X-Service-Token`. No hay usuario de Mentoring detrás: quién es cada
asesora lo resuelve el login del MCP. Sin la variable, el router responde 503 —
apagado por defecto, que es lo seguro para algo que se abre a internet.
"""
from __future__ import annotations

import hmac
import logging
import uuid
from dataclasses import replace
from typing import Dict, List, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.orm import Session as DBSession

from app.api.v1.busqueda import (
    Facetas,
    FiltroSugerido,
    Interpretacion,
    ProgramaEncontrado,
    _correr,
    _lista,
)
from app.config import get_settings
from app.core.rate_limiter import rate_limit
from app.db.database import get_db
from app.services import busqueda_programas as bp
from app.services import fichas as fx
from app.services.texto_visible import duracion_visible

logger = logging.getLogger(__name__)


def _token_de_servicio(x_service_token: Optional[str] = Header(None)) -> None:
    ajustes = get_settings()
    esperado = ajustes.mcp_service_token
    if not esperado:
        raise HTTPException(status_code=503, detail="El catálogo para asesoras está apagado.")
    # Quien escribe fichas (la app de leads, `fichas.py`) también lee: necesita buscar
    # el programa antes de investigarlo, y repartirle dos tokens a la misma app solo
    # duplica lo que hay que rotar. Al revés no: el token del MCP no escribe.
    validos = [t for t in (esperado, ajustes.fichas_service_token) if t]
    # `compare_digest` y no `==`: la comparación normal corta en el primer byte
    # distinto, y el tiempo de respuesta delata cuánto del token se adivinó.
    if not x_service_token or not any(hmac.compare_digest(x_service_token, t) for t in validos):
        raise HTTPException(status_code=401, detail="Token de servicio inválido.")


# El límite cubre lo que cuesta de verdad: cada búsqueda con texto llama al
# intérprete y a los embeddings con la clave de OpenAI de PRODUCCIÓN, la misma
# del dictado y la búsqueda de los estudiantes. Una conversación larga de una
# asesora hace decenas de llamadas; 600 por hora es holgado para eso y
# imposible de alcanzar salvo que algo esté en bucle.
router = APIRouter(
    prefix="/asesoria",
    tags=["Asesoría (MCP)"],
    dependencies=[
        Depends(_token_de_servicio),
        Depends(rate_limit("60/minute", scope="asesoria-min")),
        Depends(rate_limit("600/hour", scope="asesoria-hora")),
    ],
)

#: Las etapas que entiende `academic_level` · la asesora la elige y de ahí sale
#: qué niveles se esconden (a alguien de 10° no se le ofrece una maestría).
ETAPAS = ("en_colegio", "terminando_colegio", "en_universidad", "egresado", "trabajando")


# ── Esquemas ────────────────────────────────────────────────────────────────


class Convenio(BaseModel):
    """Lo que la agencia tiene firmado con la institución · sin plata ni contactos."""

    institucion_id: str
    nombre: str
    categoria: Optional[str] = None
    pais: Optional[str] = None
    ciudad: Optional[str] = None
    #: El agregador por el que se tramita (Shorelight, Navitas…) · null = directo.
    grupo: Optional[str] = None
    #: `Al Día` · `Por Vencer` · `Vencido` · null cuando el Excel no lo dice.
    estado_convenio: Optional[str] = None
    convenio_desde: Optional[str] = None
    convenio_hasta: Optional[str] = None
    #: Lo que la agencia puede vender ahí (`pregrado`, `idiomas`, `todos`…).
    #: Vacío **no autoriza nada**: es un dato que falta, no un permiso.
    niveles_autorizados: List[str] = []
    #: Si se investigó y no hay nada colocable, el porqué.
    sin_oferta_vendible: Optional[str] = None
    programas_ofrecidos: List[str] = []
    territorios: Optional[str] = None
    sitio_web: Optional[str] = None
    prioridad: Optional[int] = None


class ProgramaParaAsesora(ProgramaEncontrado):
    #: Si la agencia puede vender ESTE programa: convenio activo con la
    #: institución y el nivel del programa dentro de lo autorizado. Es la misma
    #: regla de `Filtros.solo_vendible`, no una copia.
    vendible: bool = False
    estado_convenio: Optional[str] = None
    grupo: Optional[str] = None


class PaginaAsesora(BaseModel):
    programas: List[ProgramaParaAsesora]
    pagina: int
    por_pagina: int
    #: El total REAL del filtro duro · no cuántos se alcanzan a ordenar.
    total: int
    total_paginas: int
    ranking_hasta: Optional[int] = None
    orden_semantico: bool = False
    #: `False` = el sistema no está seguro de haber entendido · conviene
    #: preguntarle a la familia en vez de presentar la lista como respuesta.
    entendi_la_consulta: Optional[bool] = None
    mejor_similitud: Optional[float] = None
    facetas: Facetas = Facetas()
    interpretacion: Optional[Interpretacion] = None


class FichaDePrograma(BaseModel):
    """Lo verificado del programa (requisitos, fechas, costos) · ver `FichaPrograma`."""

    resumen: Optional[str] = None
    idioma: Optional[str] = None
    requisitos: List[dict] = []
    fechas: List[dict] = []
    #: Referencia pública de la web oficial, NO la tarifa de la agencia (que puede
    #: estar negociada). Quien la muestre debe decirlo así.
    costos: List[dict] = []
    advertencias: List[str] = []
    fuentes: List[dict] = []
    verificado_en: Optional[str] = None
    vigente_hasta: Optional[str] = None
    #: `False` = venció: sirve de pista, no para prometerle nada a una familia.
    vigente: bool = False
    origen: Optional[str] = None


class FichaDeVisa(BaseModel):
    pais: str
    nacionalidad: str
    tipo: Optional[str] = None
    resumen: Optional[str] = None
    tiempo_tramite: Optional[str] = None
    puede_trabajar: Optional[str] = None
    fondos: Optional[str] = None
    requisitos: List[dict] = []
    advertencias: List[str] = []
    fuentes: List[dict] = []
    verificado_en: Optional[str] = None
    vigente_hasta: Optional[str] = None
    vigente: bool = False
    origen: Optional[str] = None


class FichaDeCiudad(BaseModel):
    ciudad: str
    pais: str
    lat: Optional[float] = None
    lon: Optional[float] = None
    resumen: Optional[str] = None
    moneda: Optional[str] = None
    #: Referencia con fuente (no es una promesa de la agencia).
    costo_vida: List[dict] = []
    costo_total: Optional[str] = None
    clima: Optional[str] = None
    transporte: Optional[str] = None
    comunidad: Optional[str] = None
    seguridad: Optional[str] = None
    barrios: List[dict] = []
    planes: List[dict] = []
    #: [{url, titulo, autor, licencia, pagina}] · siempre con crédito al mostrarlas.
    fotos: List[dict] = []
    advertencias: List[str] = []
    fuentes: List[dict] = []
    verificado_en: Optional[str] = None
    vigente_hasta: Optional[str] = None
    vigente: bool = False
    origen: Optional[str] = None


class DetalleParaAsesora(BaseModel):
    id: str
    nombre: str
    institucion: str
    pais: Optional[str] = None
    ciudad: Optional[str] = None
    nivel: str
    area: Optional[str] = None
    duracion: Optional[str] = None
    codigo_oficial: Optional[str] = None
    url_fuente: Optional[str] = None
    confianza: Optional[str] = None
    glosa: Optional[str] = None
    enlace_revisado_en: Optional[str] = None
    enlace_estado: Optional[str] = None
    vendible: bool = False
    convenio: Optional[Convenio] = None
    otros_de_la_institucion: List[ProgramaParaAsesora] = []
    donde_mas: List[ProgramaParaAsesora] = []
    #: null = nadie lo ha investigado todavía · no hay requisitos verificados.
    ficha: Optional[FichaDePrograma] = None
    #: La visa de estudiante del país del programa para colombianos, si existe.
    visa: Optional[FichaDeVisa] = None
    #: Cómo se vive en la ciudad del programa (costo de vida, clima, fotos), si existe.
    ciudad_ficha: Optional[FichaDeCiudad] = None


class InstitucionResumen(Convenio):
    #: Cuántos programas activos tiene en el catálogo investigado.
    programas_en_catalogo: int = 0


class InstitucionDetalle(InstitucionResumen):
    #: `{nivel: cuántos}` · para ver de un vistazo qué ofrece.
    programas_por_nivel: Dict[str, int] = {}
    programas_por_area: Dict[str, int] = {}
    programas: List[ProgramaParaAsesora] = []


class Resumen(BaseModel):
    programas_activos: int
    instituciones: int
    instituciones_con_convenio_al_dia: int
    por_confianza: Dict[str, int]
    facetas: Facetas
    etapas: List[str]
    nota: str


# ── Utilidades ──────────────────────────────────────────────────────────────


def _como_lista(v) -> List[str]:
    if isinstance(v, list):
        return [str(x) for x in v if x is not None and str(x).strip()]
    if isinstance(v, str) and v.strip():
        return [v.strip()]
    return []


def _uuid(v: str) -> uuid.UUID:
    """El id de la URL como UUID · uno mal formado es un 404, no un 500."""
    try:
        return uuid.UUID(str(v))
    except (ValueError, TypeError):
        raise HTTPException(status_code=404, detail="No existe.")


def _fecha(v) -> Optional[str]:
    return v.isoformat() if v is not None and hasattr(v, "isoformat") else None


def _convenio(ic) -> Convenio:
    return Convenio(
        institucion_id=str(ic.id), nombre=ic.name, categoria=ic.category,
        pais=ic.country, ciudad=ic.city, grupo=ic.partner_group,
        estado_convenio=ic.agreement_status,
        convenio_desde=_fecha(ic.starting_date), convenio_hasta=_fecha(ic.end_date),
        niveles_autorizados=_como_lista(ic.niveles_autorizados),
        sin_oferta_vendible=ic.sin_oferta_vendible,
        programas_ofrecidos=_como_lista(ic.programs_offered),
        territorios=ic.territories, sitio_web=ic.website, prioridad=ic.prioridad,
    )


def _convenios_por_nombre(db: DBSession, nombres) -> Dict[str, object]:
    """`{nombre en minúsculas: InstitutionCatalog}` · el cruce es por nombre.

    Por nombre y no por id por la misma razón que en `Filtros.solo_vendible`:
    `programas_investigados` no cuelga de `institutions_catalog`, y es el nombre
    lo que usan los scripts del catálogo para unirlos.
    """
    from sqlalchemy import func

    from app.db.models import InstitutionCatalog

    claves = sorted({(n or "").lower() for n in nombres if n})
    if not claves:
        return {}
    filas = (
        db.query(InstitutionCatalog)
        .filter(InstitutionCatalog.active.is_(True), func.lower(InstitutionCatalog.name).in_(claves))
        .all()
    )
    return {f.name.lower(): f for f in filas}


def _vendibles(db: DBSession, ids: List[str]) -> set:
    """Cuáles de estos programas puede vender la agencia.

    Se pregunta con el MISMO `WHERE` de `solo_vendible`, restringido a estos
    ids: así la regla vive en un solo sitio y el indicador de cada fila no
    puede discrepar del filtro.
    """
    if not ids:
        return set()
    try:
        where, params = bp._where(bp.Filtros(solo_vendible=True))
        filas = db.execute(
            text(f"SELECT CAST(pi.id AS text) AS id FROM programas_investigados pi "
                 f"WHERE {where} AND CAST(pi.id AS text) = ANY(:ids_asesoria)"),
            {**params, "ids_asesoria": list(ids)},
        ).all()
        return {r[0] for r in filas}
    except Exception:
        # Sin Postgres (los tests en SQLite no tienen `?|` de jsonb) se sigue
        # sin el indicador: mejor "no sé si se puede vender" que un 500.
        logger.warning("no se pudo calcular qué es vendible", exc_info=True)
        db.rollback()
        return set()


def _enriquecer(db: DBSession, resultados) -> List[ProgramaParaAsesora]:
    resultados = list(resultados)
    vendibles = _vendibles(db, [str(r.id) for r in resultados])
    convenios = _convenios_por_nombre(db, [r.institucion for r in resultados])
    salida = []
    for r in resultados:
        ic = convenios.get((r.institucion or "").lower())
        salida.append(ProgramaParaAsesora(
            **vars(r),
            vendible=str(r.id) in vendibles,
            estado_convenio=getattr(ic, "agreement_status", None),
            grupo=getattr(ic, "partner_group", None),
        ))
    return salida


def _ficha_de(db: DBSession, programa_id) -> Optional[FichaDePrograma]:
    from app.db.models import FichaPrograma

    try:
        f = db.query(FichaPrograma).filter(FichaPrograma.programa_id == programa_id).first()
    except Exception:
        # Sin la migración 092 todavía (un release a medias) el detalle sigue saliendo.
        logger.warning("no se pudo leer la ficha del programa", exc_info=True)
        db.rollback()
        return None
    if f is None:
        return None
    return FichaDePrograma(
        resumen=f.resumen, idioma=f.idioma, requisitos=f.requisitos or [], fechas=f.fechas or [],
        costos=f.costos or [], advertencias=f.advertencias or [], fuentes=f.fuentes or [],
        verificado_en=_fecha(f.verificado_en), vigente_hasta=_fecha(f.vigente_hasta),
        vigente=fx.vigente(f.vigente_hasta), origen=f.origen,
    )


def _visa_de(db: DBSession, pais: Optional[str], nacionalidad: str = "CO") -> Optional[FichaDeVisa]:
    from app.db.models import FichaVisa

    clave = fx.clave_pais(pais)
    if not clave:
        return None
    try:
        v = (db.query(FichaVisa)
             .filter(FichaVisa.pais_clave == clave, FichaVisa.nacionalidad == nacionalidad.upper())
             .first())
    except Exception:
        logger.warning("no se pudo leer la ficha de visa", exc_info=True)
        db.rollback()
        return None
    if v is None:
        return None
    return FichaDeVisa(
        pais=v.pais, nacionalidad=v.nacionalidad, tipo=v.tipo, resumen=v.resumen,
        tiempo_tramite=v.tiempo_tramite, puede_trabajar=v.puede_trabajar, fondos=v.fondos,
        requisitos=v.requisitos or [], advertencias=v.advertencias or [], fuentes=v.fuentes or [],
        verificado_en=_fecha(v.verificado_en), vigente_hasta=_fecha(v.vigente_hasta),
        vigente=fx.vigente(v.vigente_hasta), origen=v.origen,
    )


def _ciudad_de(db: DBSession, ciudad: Optional[str], pais: Optional[str]) -> Optional[FichaDeCiudad]:
    from app.db.models import FichaCiudad

    c, p = fx.clave_pais(ciudad), fx.clave_pais(pais)
    if not c or not p:
        return None
    try:
        f = (db.query(FichaCiudad)
             .filter(FichaCiudad.ciudad_clave == c, FichaCiudad.pais_clave == p).first())
    except Exception:
        logger.warning("no se pudo leer la ficha de ciudad", exc_info=True)
        db.rollback()
        return None
    if f is None:
        return None
    return FichaDeCiudad(
        ciudad=f.ciudad, pais=f.pais, lat=f.lat, lon=f.lon, resumen=f.resumen, moneda=f.moneda,
        costo_vida=f.costo_vida or [], costo_total=f.costo_total, clima=f.clima,
        transporte=f.transporte, comunidad=f.comunidad, seguridad=f.seguridad,
        barrios=f.barrios or [], planes=f.planes or [], fotos=f.fotos or [],
        advertencias=f.advertencias or [], fuentes=f.fuentes or [],
        verificado_en=_fecha(f.verificado_en), vigente_hasta=_fecha(f.vigente_hasta),
        vigente=fx.vigente(f.vigente_hasta), origen=f.origen,
    )


def _filtros(pais, area, nivel, ciudad, institucion, etapa, solo_vendible, confianza) -> bp.Filtros:
    if etapa and etapa not in ETAPAS:
        raise HTTPException(status_code=422, detail=f"etapa debe ser una de: {', '.join(ETAPAS)}")
    return bp.Filtros(
        paises=_lista(pais), areas=_lista(area), niveles=_lista(nivel),
        ciudades=_lista(ciudad), instituciones=_lista(institucion),
        etapa_de_vida=etapa or None,
        solo_vendible=solo_vendible,
        confianzas=_lista(confianza),
    )


# ── Endpoints ───────────────────────────────────────────────────────────────


@router.get("/resumen", response_model=Resumen)
def resumen(db: DBSession = Depends(get_db)):
    """Qué hay en el catálogo · para que el MCP sepa qué valores existen."""
    from sqlalchemy import func

    from app.db.models import InstitutionCatalog

    f = bp.Filtros()
    where, params = bp._where(f)
    por_confianza = {
        (r[0] or "sin dato"): int(r[1])
        for r in db.execute(text(
            f"SELECT pi.confianza, count(*) FROM programas_investigados pi "
            f"WHERE {where} GROUP BY pi.confianza"), params).all()
    }
    activas = db.query(InstitutionCatalog).filter(InstitutionCatalog.active.is_(True))
    return Resumen(
        programas_activos=bp.contar(db, f),
        instituciones=activas.count(),
        instituciones_con_convenio_al_dia=activas.filter(
            func.lower(InstitutionCatalog.agreement_status) == "al día").count(),
        por_confianza=por_confianza,
        facetas=Facetas(**bp.facetas(db, f)),
        etapas=list(ETAPAS),
        nota=("Cada programa trae su fuente oficial y su confianza (verificable > publicado > "
              "indicativo). Requisitos, fechas, costos de referencia y visas existen SOLO para "
              "los programas y países que ya se investigaron (`ficha` y `visa` en el detalle, "
              "con fecha y fuentes); los costos son de la web oficial, no la tarifa de la "
              "agencia. Becas: no hay."),
    )


@router.get("/programas", response_model=PaginaAsesora)
def buscar_programas(
    q: Optional[str] = Query(None, max_length=300,
                             description="Lo que busca la familia, con sus palabras"),
    pais: Optional[str] = None,
    area: Optional[str] = None,
    nivel: Optional[str] = None,
    ciudad: Optional[str] = None,
    institucion: Optional[str] = None,
    etapa: Optional[str] = Query(None, description="en_colegio · terminando_colegio · en_universidad · egresado · trabajando"),
    solo_vendible: bool = False,
    confianza: Optional[str] = None,
    pagina: int = Query(1, ge=1, le=50),
    por_pagina: int = Query(15, ge=1, le=50),
    db: DBSession = Depends(get_db),
):
    """Búsqueda en lenguaje natural sobre los 33.000 programas.

    Con `q` pasa por el intérprete (negaciones, varios intereses, "maestría en
    Londres") y ordena por parecido. Sin `q`, lista alfabética bajo los filtros.
    Lo que el intérprete deduce viaja en `interpretacion.filtros_sugeridos` para
    que Claude se lo diga a la asesora en vez de esconderlo.
    """
    f = _filtros(pais, area, nivel, ciudad, institucion, etapa, solo_vendible, confianza)
    if (q or "").strip():
        datos = _correr(bp.buscar_con_texto(db, q, filtros=f, pagina=pagina, por_pagina=por_pagina))
    else:
        datos = bp.buscar_pagina(db, filtros=f, pagina=pagina, por_pagina=por_pagina, orden="nombre")

    # Las facetas cuentan con los filtros que de verdad se aplicaron, incluidos
    # los que dedujo el intérprete · si no, no corresponderían con la lista.
    interp = datos.get("interpretacion")
    f_facetas = f
    if interp:
        sugeridos = [x for x in (interp.get("filtros_sugeridos") or []) if isinstance(x, dict)]
        def _de(tipo, actual):
            return tuple(actual) or tuple(x["valor"] for x in sugeridos if x.get("tipo") == tipo)
        f_facetas = replace(f, paises=_de("pais", f.paises), areas=_de("area", f.areas),
                            niveles=_de("nivel", f.niveles), ciudades=_de("ciudad", f.ciudades))

    return PaginaAsesora(
        programas=_enriquecer(db, datos["programas"]),
        pagina=datos["pagina"], por_pagina=datos["por_pagina"],
        total=datos["total"], total_paginas=datos["total_paginas"],
        ranking_hasta=datos.get("ranking_hasta"),
        orden_semantico=datos.get("orden_semantico", False),
        entendi_la_consulta=datos.get("entendi_la_consulta"),
        mejor_similitud=datos.get("mejor_similitud"),
        facetas=Facetas(**bp.facetas(db, f_facetas, tope_por_faceta=15)),
        interpretacion=Interpretacion(
            entendi=interp.get("entendi") or "",
            conceptos=[str(c) for c in (interp.get("conceptos") or [])],
            filtros_sugeridos=[
                FiltroSugerido(**x) for x in (interp.get("filtros_sugeridos") or [])
                if isinstance(x, dict) and x.get("tipo") and x.get("valor")
            ],
            fuera_de_alcance=[str(x) for x in (interp.get("fuera_de_alcance") or [])],
            interpretada=bool(interp.get("interpretada")),
        ) if interp else None,
    )


@router.get("/programas/{programa_id}", response_model=DetalleParaAsesora)
def detalle_de_programa(programa_id: str, db: DBSession = Depends(get_db)):
    """Un programa de cerca · con el convenio y qué más hay, aquí y en otras partes."""
    from app.db.models import ProgramaInvestigado

    pid = _uuid(programa_id)
    try:
        fila = db.query(ProgramaInvestigado).filter(ProgramaInvestigado.id == pid).first()
    except Exception:
        db.rollback()
        fila = None
    if fila is None or not fila.activo:
        raise HTTPException(status_code=404, detail="Ese programa no está disponible.")

    ic = _convenios_por_nombre(db, [fila.institucion]).get((fila.institucion or "").lower())

    # Cada bloque cae solo si falla: un detalle sin vecinos sigue siendo útil.
    try:
        otros = bp.otros_de_la_institucion(db, str(fila.id), fila.institucion)
    except Exception:
        logger.warning("no se pudo listar el resto de la institución", exc_info=True)
        db.rollback()
        otros = []
    try:
        donde_mas = bp.donde_mas_esta(db, str(fila.id), fila.institucion)
    except Exception:
        logger.warning("no se pudo buscar dónde más está este programa", exc_info=True)
        db.rollback()
        donde_mas = []

    return DetalleParaAsesora(
        id=str(fila.id), nombre=fila.nombre, institucion=fila.institucion,
        pais=fila.pais, ciudad=fila.ciudad, nivel=fila.nivel, area=fila.area,
        duracion=duracion_visible(fila.duracion), codigo_oficial=fila.codigo_oficial,
        url_fuente=fila.url_fuente, confianza=fila.confianza,
        glosa=(fila.glosa if (fila.glosa or "") != "(sin glosa)" else None),
        enlace_revisado_en=_fecha(fila.enlace_revisado_en),
        enlace_estado=fila.enlace_estado,
        vendible=str(fila.id) in _vendibles(db, [str(fila.id)]),
        convenio=_convenio(ic) if ic is not None else None,
        otros_de_la_institucion=_enriquecer(db, otros),
        donde_mas=_enriquecer(db, donde_mas),
        ficha=_ficha_de(db, fila.id),
        visa=_visa_de(db, fila.pais),
        ciudad_ficha=_ciudad_de(db, fila.ciudad, fila.pais),
    )


@router.get("/ciudades", response_model=List[FichaDeCiudad])
def ciudades(
    ciudad: Optional[str] = Query(None, max_length=120),
    pais: Optional[str] = Query(None, max_length=80),
    db: DBSession = Depends(get_db),
):
    """Cómo se vive en una ciudad como estudiante · las que ya se investigaron.

    Con ciudad y país, esa sola; con solo país, las de ese país; sin nada, todas.
    """
    from app.db.models import FichaCiudad

    if ciudad and pais:
        f = _ciudad_de(db, ciudad, pais)
        return [f] if f else []
    q = db.query(FichaCiudad)
    if pais:
        q = q.filter(FichaCiudad.pais_clave == fx.clave_pais(pais))
    return [_ciudad_de(db, f.ciudad, f.pais) for f in q.order_by(FichaCiudad.pais, FichaCiudad.ciudad).all()]


@router.get("/visas", response_model=List[FichaDeVisa])
def visas(
    pais: Optional[str] = Query(None, max_length=80, description="Vacío = todas las que hay"),
    nacionalidad: str = Query("CO", min_length=2, max_length=2),
    db: DBSession = Depends(get_db),
):
    """La visa de estudiante por país · lo que el agente verificó en la web oficial."""
    from app.db.models import FichaVisa

    if pais:
        v = _visa_de(db, pais, nacionalidad)
        return [v] if v else []
    filas = (db.query(FichaVisa).filter(FichaVisa.nacionalidad == nacionalidad.upper())
             .order_by(FichaVisa.pais).all())
    return [_visa_de(db, f.pais, nacionalidad) for f in filas]


def _conteo_programas(db: DBSession, nombres: List[str]) -> Dict[str, int]:
    claves = sorted({(n or "").lower() for n in nombres if n})
    if not claves:
        return {}
    from sqlalchemy import bindparam

    where, params = bp._where(bp.Filtros())
    consulta = text(
        f"SELECT lower(pi.institucion) AS k, count(*) AS n FROM programas_investigados pi "
        f"WHERE {where} AND lower(pi.institucion) IN :nombres_asesoria GROUP BY lower(pi.institucion)"
    ).bindparams(bindparam("nombres_asesoria", expanding=True))
    return {r[0]: int(r[1]) for r in db.execute(consulta, {**params, "nombres_asesoria": claves}).all()}


@router.get("/instituciones", response_model=List[InstitucionResumen])
def buscar_instituciones(
    q: Optional[str] = Query(None, max_length=120, description="Parte del nombre"),
    pais: Optional[str] = None,
    categoria: Optional[str] = None,
    grupo: Optional[str] = None,
    estado_convenio: Optional[str] = Query(None, description="al día · por vencer · vencido"),
    solo_con_oferta_vendible: bool = False,
    limite: int = Query(25, ge=1, le=100),
    db: DBSession = Depends(get_db),
):
    """Las instituciones con las que trabaja la agencia, con su convenio."""
    from sqlalchemy import String, cast, func

    from app.db.models import InstitutionCatalog

    consulta = db.query(InstitutionCatalog).filter(InstitutionCatalog.active.is_(True))
    if q:
        consulta = consulta.filter(InstitutionCatalog.name.ilike(f"%{q.strip()}%"))
    if pais:
        consulta = consulta.filter(func.lower(InstitutionCatalog.country).in_([p.lower() for p in _lista(pais)]))
    if categoria:
        consulta = consulta.filter(InstitutionCatalog.category.ilike(f"%{categoria.strip()}%"))
    if grupo:
        consulta = consulta.filter(InstitutionCatalog.partner_group.ilike(f"%{grupo.strip()}%"))
    if estado_convenio:
        # El Excel trae "Al Día" y "Al día": se compara sin mayúsculas.
        consulta = consulta.filter(func.lower(InstitutionCatalog.agreement_status) == estado_convenio.strip().lower())
    if solo_con_oferta_vendible:
        # Ni el NULL de SQL, ni el `null` de JSON (así guarda SQLAlchemy un None
        # en una columna JSON), ni la lista vacía autorizan nada.
        como_texto = cast(InstitutionCatalog.niveles_autorizados, String)
        consulta = consulta.filter(InstitutionCatalog.niveles_autorizados.isnot(None),
                                   como_texto.notin_(["null", "[]"]),
                                   InstitutionCatalog.sin_oferta_vendible.is_(None))
    # Prioridad primero (la agencia la usa para decir qué empujar), luego nombre.
    filas = consulta.order_by(InstitutionCatalog.prioridad.is_(None), InstitutionCatalog.prioridad,
                              InstitutionCatalog.name).limit(limite).all()
    try:
        conteos = _conteo_programas(db, [f.name for f in filas])
    except Exception:
        logger.warning("no se pudo contar los programas por institución", exc_info=True)
        db.rollback()
        conteos = {}
    return [InstitucionResumen(**_convenio(f).model_dump(),
                               programas_en_catalogo=conteos.get(f.name.lower(), 0)) for f in filas]


@router.get("/instituciones/{institucion_id}", response_model=InstitucionDetalle)
def detalle_de_institucion(
    institucion_id: str,
    limite_programas: int = Query(40, ge=0, le=200),
    db: DBSession = Depends(get_db),
):
    """Una institución: el convenio, qué ofrece por nivel y área, y sus programas."""
    from app.db.models import InstitutionCatalog

    iid = _uuid(institucion_id)
    try:
        ic = db.query(InstitutionCatalog).filter(InstitutionCatalog.id == iid).first()
    except Exception:
        db.rollback()
        ic = None
    if ic is None or not ic.active:
        raise HTTPException(status_code=404, detail="Esa institución no está en el catálogo.")

    where, params = bp._where(bp.Filtros())
    params = {**params, "inst_asesoria": ic.name.lower()}
    base = f"FROM programas_investigados pi WHERE {where} AND lower(pi.institucion) = :inst_asesoria"
    por_nivel, por_area, programas = {}, {}, []
    try:
        por_nivel = {r[0]: int(r[1]) for r in db.execute(
            text(f"SELECT pi.nivel, count(*) {base} GROUP BY pi.nivel ORDER BY 2 DESC"), params).all()}
        por_area = {(r[0] or "sin área"): int(r[1]) for r in db.execute(
            text(f"SELECT pi.area, count(*) {base} GROUP BY pi.area ORDER BY 2 DESC"), params).all()}
        if limite_programas:
            filas = db.execute(text(
                f"SELECT {bp._COLUMNAS}, 0.0 AS sim FROM {bp._DESDE} "
                f"WHERE {where} AND lower(pi.institucion) = :inst_asesoria "
                f"ORDER BY pi.nivel, pi.nombre LIMIT :n_asesoria"),
                {**params, "n_asesoria": limite_programas}).mappings().all()
            programas = _enriquecer(db, [bp._a_resultado(r, (), peso_afinidad=0.0) for r in filas])
    except Exception:
        logger.warning("no se pudo leer la oferta de la institución", exc_info=True)
        db.rollback()

    return InstitucionDetalle(
        **_convenio(ic).model_dump(),
        programas_en_catalogo=sum(por_nivel.values()),
        programas_por_nivel=por_nivel, programas_por_area=por_area, programas=programas,
    )


# ---------------------------------------------------------------------------
# Código de intereses → áreas del catálogo
# ---------------------------------------------------------------------------
# Lo pidió la app de leads para su "Diagnóstico de futuro" (2026-12-22): hace un test
# corto de intereses y necesita saber qué áreas del catálogo buscar. La relación vive
# aquí (`areas.RIASEC_AREAS`) y no se duplica allá: si mañana se ajusta qué área va con
# qué letra, el diagnóstico la sigue sin tocar nada.
#
# Sin IA ni embeddings: es una tabla y una cuenta, no gasta tokens ni la clave de
# OpenAI de producción.

class LetraRiasec(BaseModel):
    letra: str
    nombre: str
    verbo: str
    descripcion: str
    carreras: List[str]


class AreaAfin(BaseModel):
    area: str
    afinidad: float


class AreasDeRiasec(BaseModel):
    codigo: str
    letras: List[LetraRiasec]
    areas: List[AreaAfin]
    version: str


_VERSION_RIASEC_AREAS = "riasec-areas-v1"


@router.get("/riasec/areas", response_model=AreasDeRiasec)
def areas_de_riasec(
    codigo: str = Query(..., min_length=1, max_length=3,
                        description="1 a 3 letras de R, I, A, S, E, C, de la más fuerte a la menos"),
):
    """Qué áreas del catálogo le calzan a un código de intereses, la más afín primero.

    `areas` trae los nombres exactos que acepta el filtro `area` de `/asesoria/programas`.
    La afinidad va de 0 a 1 respecto del área más afín (la primera siempre es 1.0): sirve
    para ordenar y para cortar, no para mostrarle un puntaje a nadie.

    Las letras pesan igual, sin importar el orden: un código de dos letras significa que
    interesa el cruce (ver `areas.afinidad`). El orden se respeta en `letras`, que es lo
    que se le cuenta a la persona.
    """
    from app.data.riasec_letras import RIASEC_LETRAS
    from app.services.areas import afinidad, areas_para_riasec

    letras = (codigo or "").strip().upper()
    if not letras or any(l not in RIASEC_LETRAS for l in letras) or len(set(letras)) != len(letras):
        raise HTTPException(
            status_code=422,
            detail="El código lleva de 1 a 3 letras distintas entre R, I, A, S, E y C.",
        )

    codigos = list(letras)
    areas = areas_para_riasec(codigos)
    tope = afinidad(areas[0], codigos) if areas else 1.0
    return AreasDeRiasec(
        codigo=letras,
        letras=[LetraRiasec(letra=l, **RIASEC_LETRAS[l]) for l in codigos],
        areas=[AreaAfin(area=a, afinidad=round(afinidad(a, codigos) / tope, 2)) for a in areas],
        version=_VERSION_RIASEC_AREAS,
    )
