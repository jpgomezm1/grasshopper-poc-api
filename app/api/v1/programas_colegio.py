"""Programas para el personal del colegio (`/v1/school/programas`) · solo consulta.

## Por qué existe aparte de `/programs` y de `/busqueda`

Auditoría UI/UX 29-11 (colegio #5): la psicóloga entraba al panel interno del
catálogo de la agencia (`/admin/catalog`, router `/programs`) y veía alianzas,
prioridad comercial, tier, la revisión de enlaces y el botón de exportar. Ese
router se cerró al colegio (commit 778a235) y la psicóloga se quedó sin dónde
consultar programas para orientar. Decisión de JP del 29-11: una vista propia,
de solo lectura, con **solo campos públicos**.

No se reusa `/busqueda` (la del estudiante) por tres razones, cada una de las
cuales sola bastaría:

1. **Su orden sale del perfil del usuario autenticado** (tests, journey,
   bitácora) y del vector de embeddings de ese perfil. La psicóloga no tiene
   perfil vocacional: ese orden no significa nada para ella y cada consulta
   le pediría un vector al proveedor de embeddings.
2. `/busqueda/explorar` interpreta el texto libre con IA. Aquí el texto se
   busca con un `LIKE` en SQL: cero llamadas a modelos, cero costo.
3. Ese router lleva la llave del plan (`requiere("programas")`), que es del
   estudiante. Esta vista no consume nada del plan de nadie.

## Lo que NO se devuelve, y es deliberado

Ni `alliance_type`, ni `priority`/prioridad, ni `budget_tier`, ni el estado de
la revisión de enlaces, ni el slug de la ficha (lleva a `/ofertas/:slug`, que es
del estudiante). Los esquemas de respuesta son listas cerradas de campos: un
campo comercial nuevo en `Program` no se cuela aquí por accidente, y
`tests/test_programas_colegio.py` lo comprueba sobre la respuesta real.

## Quién entra

Psicóloga y admin del colegio (y super_admin, para soporte). El estudiante tiene
su propia vista de programas; el acudiente no orienta, así que tampoco entra.
"""
from __future__ import annotations

import math
from typing import Any, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy import func, or_
from sqlalchemy.orm import Session as DBSession

from app.api.v1.auth import get_current_user
from app.db.database import get_db
from app.db.models import Program, ProgramaInvestigado, User, UserRole
from app.services.texto_visible import duracion_visible

_ROLES_CON_ACCESO = frozenset({UserRole.PSYCHOLOGIST, UserRole.SCHOOL_ADMIN, UserRole.SUPER_ADMIN})


def _solo_personal_del_colegio(current_user: User = Depends(get_current_user)) -> User:
    if current_user.role not in _ROLES_CON_ACCESO:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Esta consulta de programas es para el equipo del colegio.",
        )
    return current_user


router = APIRouter(
    prefix="/school/programas",
    tags=["Programas · colegio"],
    dependencies=[Depends(_solo_personal_del_colegio)],
)


# ---------------------------------------------------------------------------
# Esquemas · listas cerradas de campos públicos
# ---------------------------------------------------------------------------


class ProgramaColegio(BaseModel):
    id: str
    nombre: str
    institucion: str
    pais: Optional[str] = None
    ciudad: Optional[str] = None
    # El tipo de programa: el vocabulario cerrado del catálogo (`pregrado`,
    # `maestria`, `curso_corto`…). El front lo traduce con `nivelLegible`, el
    # mismo diccionario que usa la vista del estudiante.
    nivel: str
    area: Optional[str] = None
    duracion: Optional[str] = None
    url_fuente: Optional[str] = None
    confianza: Optional[str] = None


class OpcionDeFiltro(BaseModel):
    valor: str
    programas: int


class FiltrosDisponibles(BaseModel):
    pais: List[OpcionDeFiltro]
    nivel: List[OpcionDeFiltro]
    area: List[OpcionDeFiltro]


class PaginaColegio(BaseModel):
    programas: List[ProgramaColegio]
    total: int
    pagina: int
    por_pagina: int
    total_paginas: int
    filtros: FiltrosDisponibles


class DatosDeLaInstitucion(BaseModel):
    """Lo público de la ficha de la institución a la que cuelga el programa.

    Viene de la ficha y no del programa: el catálogo investigado no tiene idioma,
    requisitos ni precio. El front lo dice así, para que nadie lea la matrícula
    de la ficha como el precio exacto de esta carrera.
    """

    idioma: Optional[str] = None
    requisitos: List[str] = []
    # Mismo contrato que `costoEstimado` de `/ofertas` (lo pinta el mismo
    # componente). Solo existe si la ficha tiene matrícula.
    costo_estimado: Optional[dict] = None


class ProgramaColegioDetalle(ProgramaColegio):
    codigo_oficial: Optional[str] = None
    glosa: Optional[str] = None
    institucion_datos: Optional[DatosDeLaInstitucion] = None
    otros_de_la_institucion: List[ProgramaColegio] = []


# ---------------------------------------------------------------------------
# Consulta · ORM puro, sin SQL de Postgres, sin vectores
# ---------------------------------------------------------------------------


def _base(db: DBSession):
    """Lo visible: activo y no "posiblemente cerrado".

    La misma regla que el estudiante (`busqueda_programas._where`): dos caídas
    seguidas del enlace oficial esconden el programa mientras la agencia decide.
    Al colegio no se le dice POR QUÉ no está — la revisión de enlaces es interna.
    """
    from app.services.revision_de_enlaces import CAIDAS_PARA_CERRADO

    return db.query(ProgramaInvestigado).filter(
        ProgramaInvestigado.activo.is_(True),
        func.coalesce(ProgramaInvestigado.enlace_caidas_seguidas, 0) < CAIDAS_PARA_CERRADO,
    )


def _aplicar(q, *, texto=None, pais=None, nivel=None, area=None):
    PI = ProgramaInvestigado
    if pais:
        # `Varios destinos` son redes que operan en muchos países sin decir en
        # cuál: entran en cualquier país, igual que en la vista del estudiante.
        q = q.filter(or_(PI.pais == pais, PI.pais == "Varios destinos"))
    if nivel:
        q = q.filter(PI.nivel == nivel)
    if area:
        q = q.filter(PI.area == area)
    if texto and texto.strip():
        termino = f"%{texto.strip().lower()}%"
        q = q.filter(or_(
            func.lower(PI.nombre).like(termino),
            func.lower(PI.institucion).like(termino),
        ))
    return q


def _conteos(q, columna, tope: int = 60) -> List[OpcionDeFiltro]:
    filas = (
        q.with_entities(columna, func.count())
        .filter(columna.isnot(None))
        .group_by(columna)
        .order_by(func.count().desc(), columna)
        .limit(tope)
        .all()
    )
    return [OpcionDeFiltro(valor=v, programas=n) for v, n in filas]


def _item(p: ProgramaInvestigado) -> ProgramaColegio:
    return ProgramaColegio(
        id=str(p.id), nombre=p.nombre, institucion=p.institucion, pais=p.pais,
        ciudad=p.ciudad, nivel=p.nivel, area=p.area, duracion=duracion_visible(p.duracion),
        url_fuente=p.url_fuente, confianza=p.confianza,
    )


# Las claves que escribe el panel del catálogo (`gpa`, `exam`…), como se leen.
_NOMBRE_DEL_REQUISITO = {
    "gpa": "Promedio",
    "exam": "Examen",
    "interview": "Entrevista",
    "courses": "Materias previas",
    "language": "Idioma",
    "english": "Inglés",
    "documents": "Documentos",
    "notes": "Notas",
}


def _nombre_del_requisito(clave: Any) -> str:
    texto = str(clave).strip()
    nombre = _NOMBRE_DEL_REQUISITO.get(texto.lower()) or texto.replace("_", " ")
    return nombre[:1].upper() + nombre[1:]


def _requisitos_legibles(valor: Any) -> List[str]:
    """`academic_requirements` es JSON libre del importador · a frases sueltas.

    Llega como lista de textos, lista de objetos o un objeto; el front no tiene
    por qué adivinar la forma. Lo que no se pueda leer como texto se descarta en
    vez de pintarse crudo.
    """
    def _texto(x: Any) -> Optional[str]:
        if isinstance(x, str):
            return x.strip() or None
        if isinstance(x, bool):
            return "sí" if x else "no"
        if isinstance(x, (int, float)):
            return f"{x:g}".replace(".", ",")
        if isinstance(x, list):
            return ", ".join(t for t in map(_texto, x) if t) or None
        if isinstance(x, dict):
            partes = [f"{_nombre_del_requisito(k)}: {t}" for k, v in x.items() if (t := _texto(v))]
            return "; ".join(partes) or None
        return None

    if valor is None:
        return []
    if isinstance(valor, list):
        return [t for t in (_texto(x) for x in valor) if t][:12]
    if isinstance(valor, dict):
        return [f"{_nombre_del_requisito(k)}: {t}" for k, v in valor.items() if (t := _texto(v))][:12]
    t = _texto(valor)
    return [t] if t else []


def _datos_de_la_institucion(ficha: Program) -> DatosDeLaInstitucion:
    from app.data import costos_referencia

    idioma = " · ".join(
        s.strip() for s in (ficha.language_requirement, ficha.language_requirement_detail)
        if s and s.strip()
    ) or None
    costo = None
    if ficha.cost_total is not None:
        costo = costos_referencia.costo_estimado(
            pais=ficha.country,
            matricula=ficha.cost_total,
            moneda=ficha.currency,
            duracion_meses=ficha.duration_months,
            vida_ciudad_usd_anual=getattr(ficha, "living_cost_city_usd_year", None),
        )
    return DatosDeLaInstitucion(
        idioma=idioma,
        requisitos=_requisitos_legibles(ficha.academic_requirements),
        costo_estimado=costo,
    )


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.get("", response_model=PaginaColegio)
def listar(
    q: Optional[str] = Query(None, max_length=120, description="Texto en el nombre o la institución."),
    pais: Optional[str] = Query(None, max_length=80),
    nivel: Optional[str] = Query(None, max_length=40, description="Tipo de programa."),
    area: Optional[str] = Query(None, max_length=80, description="Área o carrera."),
    pagina: int = Query(1, ge=1),
    por_pagina: int = Query(20, ge=1, le=50),
    db: DBSession = Depends(get_db),
):
    PI = ProgramaInvestigado
    filtrada = _aplicar(_base(db), texto=q, pais=pais, nivel=nivel, area=area)
    total = filtrada.count()
    filas = (
        filtrada.order_by(PI.institucion.asc(), PI.nombre.asc())
        .offset((pagina - 1) * por_pagina)
        .limit(por_pagina)
        .all()
    )

    # Cada lista de opciones cuenta con los demás filtros puestos pero no con
    # el suyo: si ya eligió Canadá y los países se contaran con Canadá puesto,
    # los demás saldrían en cero y no podría cambiar de país.
    filtros = FiltrosDisponibles(
        pais=_conteos(_aplicar(_base(db), texto=q, nivel=nivel, area=area), PI.pais),
        nivel=_conteos(_aplicar(_base(db), texto=q, pais=pais, area=area), PI.nivel),
        area=_conteos(_aplicar(_base(db), texto=q, pais=pais, nivel=nivel), PI.area),
    )
    return PaginaColegio(
        programas=[_item(p) for p in filas],
        total=total,
        pagina=pagina,
        por_pagina=por_pagina,
        total_paginas=max(1, math.ceil(total / por_pagina)) if total else 0,
        filtros=filtros,
    )


@router.get("/{programa_id}", response_model=ProgramaColegioDetalle)
def detalle(programa_id: str, db: DBSession = Depends(get_db)):
    from uuid import UUID

    try:
        uid = UUID(programa_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="Ese programa no está disponible.")
    p = _base(db).filter(ProgramaInvestigado.id == uid).first()
    if p is None:
        raise HTTPException(status_code=404, detail="Ese programa no está disponible.")

    datos = None
    if p.program_id:
        ficha = db.query(Program).filter(Program.id == p.program_id, Program.active.is_(True)).first()
        if ficha is not None:
            datos = _datos_de_la_institucion(ficha)

    otros = (
        _base(db)
        .filter(ProgramaInvestigado.institucion == p.institucion, ProgramaInvestigado.id != p.id)
        .order_by(ProgramaInvestigado.nombre.asc())
        .limit(8)
        .all()
    )
    base = _item(p).model_dump()
    return ProgramaColegioDetalle(
        **base,
        codigo_oficial=p.codigo_oficial,
        glosa=p.glosa if (p.glosa or "") != "(sin glosa)" else None,
        institucion_datos=datos,
        otros_de_la_institucion=[_item(o) for o in otros],
    )
