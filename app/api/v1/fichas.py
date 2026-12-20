"""Escritura de fichas verificadas (`/v1/asesoria/fichas`) · 2026-12-19.

La usa el agente de investigación de la app de leads de Grasshopper: cuando una
asesora investiga una opción para un estudiante, lo que encuentra en las páginas
oficiales (requisitos, fechas, costos de referencia, visa) se guarda aquí para que
el MCP y la próxima investigación lo reusen. Ver `app/services/fichas.py`.

**Otro token, a propósito.** El MCP solo lee y vive en Vercel con su propio
`MCP_SERVICE_TOKEN`; si ese se filtra, quien lo tenga puede consultar el catálogo,
pero no cambiar lo que se le dice a una familia. Escribir pide `FICHAS_SERVICE_TOKEN`.
Sin la variable, 503: apagado por defecto. Quien escribe sí puede leer (ver
`asesoria._token_de_servicio`), para no repartir dos tokens a la misma app.

Una ficha se **reemplaza entera** en cada PUT: mezclar requisitos de dos fechas
daría una lista que nunca existió en ninguna página.
"""
from __future__ import annotations

import hmac
import logging
from datetime import datetime
from typing import List, Literal, Optional
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.orm import Session as DBSession

from app.config import get_settings
from app.core.rate_limiter import rate_limit
from app.db.database import get_db
from app.services import fichas as fx

logger = logging.getLogger(__name__)


def token_de_escritura(x_service_token: Optional[str] = Header(None)) -> None:
    esperado = get_settings().fichas_service_token
    if not esperado:
        raise HTTPException(status_code=503, detail="La escritura de fichas está apagada.")
    if not x_service_token or not hmac.compare_digest(x_service_token, esperado):
        raise HTTPException(status_code=401, detail="Token de servicio inválido.")


router = APIRouter(
    prefix="/asesoria/fichas",
    tags=["Asesoría (fichas)"],
    dependencies=[
        Depends(token_de_escritura),
        Depends(rate_limit("120/hour", scope="fichas-hora")),
    ],
)

_TEXTO = 2000
_CORTO = 400


class Fuente(BaseModel):
    titulo: str = Field(..., max_length=300)
    url: str = Field(..., max_length=1000)

    @field_validator("url")
    @classmethod
    def _http(cls, v: str) -> str:
        p = urlparse(v.strip())
        if p.scheme not in ("http", "https") or not p.netloc:
            raise ValueError("la fuente debe ser una URL http(s)")
        return v.strip()


class Requisito(BaseModel):
    tipo: Literal["admision", "tramite", "visa"] = "admision"
    nombre: str = Field(..., max_length=_CORTO)
    detalle: str = Field("", max_length=_TEXTO)
    obligatorio: bool = True
    #: Índice en `fuentes` · -1 = sin fuente propia (se lee contra las generales).
    fuente: int = -1


class Fecha(BaseModel):
    que: str = Field(..., max_length=_CORTO)
    cuando: str = Field(..., max_length=_CORTO)
    fuente: int = -1


class Costo(BaseModel):
    concepto: str = Field(..., max_length=_CORTO)
    #: Texto y no número: "CAD 52.000 por año", "desde EUR 6.500", "según intake".
    valor: str = Field(..., max_length=_CORTO)
    fuente: int = -1


class _Comun(BaseModel):
    advertencias: List[str] = Field(default_factory=list, max_length=40)
    fuentes: List[Fuente] = Field(..., min_length=1, max_length=60)
    verificado_en: Optional[datetime] = None
    vigencia_dias: Optional[int] = Field(None, ge=1, le=365)
    origen: Literal["agente", "asesora"] = "agente"
    verificado_por: Optional[str] = Field(None, max_length=120)

    @field_validator("advertencias")
    @classmethod
    def _cortas(cls, v: List[str]) -> List[str]:
        return [a.strip()[:_TEXTO] for a in v if a and a.strip()]


class FichaProgramaIn(_Comun):
    resumen: Optional[str] = Field(None, max_length=_TEXTO)
    idioma: Optional[str] = Field(None, max_length=_TEXTO)
    requisitos: List[Requisito] = Field(default_factory=list, max_length=80)
    fechas: List[Fecha] = Field(default_factory=list, max_length=40)
    costos: List[Costo] = Field(default_factory=list, max_length=40)


class FichaVisaIn(_Comun):
    pais: str = Field(..., max_length=80)
    tipo: Optional[str] = Field(None, max_length=200)
    resumen: Optional[str] = Field(None, max_length=_TEXTO)
    tiempo_tramite: Optional[str] = Field(None, max_length=_TEXTO)
    puede_trabajar: Optional[str] = Field(None, max_length=_TEXTO)
    fondos: Optional[str] = Field(None, max_length=_TEXTO)
    requisitos: List[Requisito] = Field(default_factory=list, max_length=80)


class Foto(BaseModel):
    url: str = Field(..., max_length=1000)
    titulo: str = Field("", max_length=300)
    autor: str = Field(..., max_length=200)
    licencia: str = Field(..., max_length=120)
    #: La página de la foto en el banco (para el crédito y para verificar la licencia).
    pagina: str = Field(..., max_length=1000)

    @field_validator("url")
    @classmethod
    def _banco(cls, v: str) -> str:
        p = urlparse(v.strip())
        if p.scheme != "https" or p.netloc not in fx.DOMINIOS_FOTOS:
            raise ValueError(f"la foto debe venir de {', '.join(fx.DOMINIOS_FOTOS)}")
        return v.strip()


class Lugar(BaseModel):
    nombre: str = Field(..., max_length=_CORTO)
    detalle: str = Field("", max_length=_TEXTO)


class Plan(BaseModel):
    titulo: str = Field(..., max_length=_CORTO)
    detalle: str = Field("", max_length=_TEXTO)


class FichaCiudadIn(_Comun):
    ciudad: str = Field(..., max_length=120)
    pais: str = Field(..., max_length=80)
    lat: Optional[float] = Field(None, ge=-90, le=90)
    lon: Optional[float] = Field(None, ge=-180, le=180)
    resumen: Optional[str] = Field(None, max_length=_TEXTO)
    moneda: Optional[str] = Field(None, min_length=3, max_length=3)
    costo_vida: List[Costo] = Field(default_factory=list, max_length=30)
    costo_total: Optional[str] = Field(None, max_length=_CORTO)
    clima: Optional[str] = Field(None, max_length=_TEXTO)
    transporte: Optional[str] = Field(None, max_length=_TEXTO)
    comunidad: Optional[str] = Field(None, max_length=_TEXTO)
    seguridad: Optional[str] = Field(None, max_length=_TEXTO)
    barrios: List[Lugar] = Field(default_factory=list, max_length=12)
    planes: List[Plan] = Field(default_factory=list, max_length=12)
    fotos: List[Foto] = Field(default_factory=list, max_length=12)


class Guardada(BaseModel):
    id: str
    verificado_en: str
    vigente_hasta: str


def _dump(items) -> list:
    return [i.model_dump() for i in items]


def _comprobar_indices(ficha: _Comun, *listas) -> None:
    """Un índice de fuente fuera de rango se baja a -1 en vez de rechazar la ficha.

    El modelo a veces cuenta mal; perder toda la investigación por eso sería peor
    que perder el enlace de un dato, que igual queda cubierto por las fuentes generales.
    """
    n = len(ficha.fuentes)
    for lista in listas:
        for item in lista:
            if item.fuente >= n or item.fuente < -1:
                item.fuente = -1


@router.put("/programas/{programa_id}", response_model=Guardada)
def guardar_ficha_de_programa(programa_id: str, ficha: FichaProgramaIn, db: DBSession = Depends(get_db)):
    from app.api.v1.asesoria import _uuid
    from app.db.models import FichaPrograma, ProgramaInvestigado

    pid = _uuid(programa_id)
    programa = db.query(ProgramaInvestigado).filter(ProgramaInvestigado.id == pid).first()
    if programa is None:
        raise HTTPException(status_code=404, detail="Ese programa no existe en el catálogo.")
    _comprobar_indices(ficha, ficha.requisitos, ficha.fechas, ficha.costos)

    cuando = fx.sin_zona(ficha.verificado_en) if ficha.verificado_en else datetime.utcnow()
    fila = db.query(FichaPrograma).filter(FichaPrograma.programa_id == pid).first()
    if fila is None:
        fila = FichaPrograma(programa_id=pid)
        db.add(fila)
    fila.resumen = ficha.resumen
    fila.idioma = ficha.idioma
    fila.requisitos = _dump(ficha.requisitos)
    fila.fechas = _dump(ficha.fechas)
    fila.costos = _dump(ficha.costos)
    fila.advertencias = ficha.advertencias
    fila.fuentes = _dump(ficha.fuentes)
    fila.verificado_en = cuando
    fila.vigente_hasta = fx.vigencia(cuando, ficha.vigencia_dias, fx.DIAS_PROGRAMA)
    fila.origen = ficha.origen
    fila.verificado_por = ficha.verificado_por
    fila.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(fila)
    logger.info("ficha de programa guardada", extra={"programa_id": str(pid), "origen": ficha.origen})
    return Guardada(id=str(fila.id), verificado_en=fila.verificado_en.isoformat(),
                    vigente_hasta=fila.vigente_hasta.isoformat())


@router.put("/visas", response_model=Guardada)
def guardar_ficha_de_visa(
    ficha: FichaVisaIn,
    nacionalidad: str = Query("CO", min_length=2, max_length=2),
    db: DBSession = Depends(get_db),
):
    from app.db.models import FichaVisa

    clave = fx.clave_pais(ficha.pais)
    if not clave:
        raise HTTPException(status_code=422, detail="Falta el país.")
    nac = nacionalidad.upper()
    _comprobar_indices(ficha, ficha.requisitos)

    cuando = fx.sin_zona(ficha.verificado_en) if ficha.verificado_en else datetime.utcnow()
    fila = (db.query(FichaVisa)
            .filter(FichaVisa.pais_clave == clave, FichaVisa.nacionalidad == nac).first())
    if fila is None:
        fila = FichaVisa(pais_clave=clave, nacionalidad=nac)
        db.add(fila)
    fila.pais = ficha.pais.strip()
    fila.tipo = ficha.tipo
    fila.resumen = ficha.resumen
    fila.tiempo_tramite = ficha.tiempo_tramite
    fila.puede_trabajar = ficha.puede_trabajar
    fila.fondos = ficha.fondos
    fila.requisitos = _dump(ficha.requisitos)
    fila.advertencias = ficha.advertencias
    fila.fuentes = _dump(ficha.fuentes)
    fila.verificado_en = cuando
    fila.vigente_hasta = fx.vigencia(cuando, ficha.vigencia_dias, fx.DIAS_VISA)
    fila.origen = ficha.origen
    fila.verificado_por = ficha.verificado_por
    fila.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(fila)
    logger.info("ficha de visa guardada", extra={"pais": clave, "nacionalidad": nac})
    return Guardada(id=str(fila.id), verificado_en=fila.verificado_en.isoformat(),
                    vigente_hasta=fila.vigente_hasta.isoformat())


@router.put("/ciudades", response_model=Guardada)
def guardar_ficha_de_ciudad(ficha: FichaCiudadIn, db: DBSession = Depends(get_db)):
    from app.db.models import FichaCiudad

    ciudad, pais = fx.clave_pais(ficha.ciudad), fx.clave_pais(ficha.pais)
    if not ciudad or not pais:
        raise HTTPException(status_code=422, detail="Faltan la ciudad o el país.")
    _comprobar_indices(ficha, ficha.costo_vida)

    cuando = fx.sin_zona(ficha.verificado_en) if ficha.verificado_en else datetime.utcnow()
    fila = (db.query(FichaCiudad)
            .filter(FichaCiudad.ciudad_clave == ciudad, FichaCiudad.pais_clave == pais).first())
    if fila is None:
        fila = FichaCiudad(ciudad_clave=ciudad, pais_clave=pais)
        db.add(fila)
    fila.ciudad = ficha.ciudad.strip()
    fila.pais = ficha.pais.strip()
    for campo in ("lat", "lon", "resumen", "costo_total", "clima", "transporte", "comunidad", "seguridad"):
        setattr(fila, campo, getattr(ficha, campo))
    fila.moneda = ficha.moneda.upper() if ficha.moneda else None
    fila.costo_vida = _dump(ficha.costo_vida)
    fila.barrios = _dump(ficha.barrios)
    fila.planes = _dump(ficha.planes)
    fila.fotos = _dump(ficha.fotos)
    fila.advertencias = ficha.advertencias
    fila.fuentes = _dump(ficha.fuentes)
    fila.verificado_en = cuando
    fila.vigente_hasta = fx.vigencia(cuando, ficha.vigencia_dias, fx.DIAS_CIUDAD)
    fila.origen = ficha.origen
    fila.verificado_por = ficha.verificado_por
    fila.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(fila)
    logger.info("ficha de ciudad guardada", extra={"ciudad": ciudad, "pais": pais})
    return Guardada(id=str(fila.id), verificado_en=fila.verificado_en.isoformat(),
                    vigente_hasta=fila.vigente_hasta.isoformat())
