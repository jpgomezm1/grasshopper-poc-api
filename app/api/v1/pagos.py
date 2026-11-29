"""Comprar un plan · la pantalla de pago (2026-11-29). La lógica está en `pagos_service`.

- `GET  /planes/oferta`             · qué puede comprar, a qué precio y qué incluye.
- `POST /me/pagos`                  · abre el cobro (queda `pendiente`).
- `POST /me/pagos/{id}/confirmar`   · lo cierra · solo con la pasarela simulada.
- `GET  /me/pagos`                  · sus pagos.
- `GET  /admin/pagos`               · para la agencia · lista los pagos (y los simulados).

## Por qué el backend nunca recibe el número de la tarjeta

El formulario simulado pide la tarjeta completa para parecerse al real, pero aquí
solo llega el método y, como mucho, los últimos 4 dígitos (`extra="forbid"`: un
campo de más, como `numero_tarjeta`, es un 422 y no se guarda nada). Cuando
llegue la pasarela real, la tarjeta la escribe la persona en el checkout del
proveedor y nunca pasa por nuestro servidor: así no quedamos bajo PCI DSS ni
tenemos un dato que, filtrado, le haría daño a una familia.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import List, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session as DBSession

from app.api.v1.auth import get_current_user
from app.db.database import get_db
from app.db.models import Pago, User, UserRole
from app.services import pagos_service
from app.services.pasarela.base import DatosConfirmacion

router = APIRouter(tags=["Pagos"])


def _solo_estudiante(user: User) -> None:
    # Los planes son del estudiante (`plan_service`): a quien no lo es no se le
    # vende nada, y no hay forma de comprarle un plan a otra cuenta.
    if user.role != UserRole.STUDENT:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Solo un estudiante compra su plan.")


def _error(e: pagos_service.CompraNoPermitida) -> HTTPException:
    return HTTPException(status_code=e.status, detail=e.mensaje)


# ---------------------------------------------------------------------------
# Oferta
# ---------------------------------------------------------------------------


class ItemOut(BaseModel):
    clave: str
    nombre: str
    solo_vip: bool
    pronto: bool


class PlanOfertaOut(BaseModel):
    plan: str
    nombre: str
    precio: int
    moneda: str
    meses: int
    incluye: List[ItemOut]
    comprable: bool
    motivo_no_comprable: Optional[str]
    es_renovacion: bool
    desde: Optional[datetime]
    hasta: Optional[datetime]
    # Subir de plan · lo que se descuenta por el plan menor ya pagado y lo que
    # queda por pagar (`pagos_service.credito_al_subir`).
    credito: int = 0
    a_pagar: int
    credito_plan: Optional[str] = None
    credito_nombre_plan: Optional[str] = None
    credito_hasta: Optional[datetime] = None


class OfertaOut(BaseModel):
    planes: List[PlanOfertaOut]
    # Precios de ejemplo (`precios_planes.PROVISIONAL`) · la pantalla pone el sello.
    precio_provisional: bool
    # Le rige un plan que activó la agencia a mano · la pantalla avisa antes de
    # pagar: si lo pagó por otro medio, que hable con su asesor (JP, 29-11).
    plan_activado_por_asesor: bool = False
    # False = la compra está apagada (`PASARELA_PROVEEDOR=ninguna`).
    pagos_activos: bool
    # True = pasarela simulada · la pantalla dice "Pago de prueba: no se cobra nada".
    simulado: bool
    plan_actual: str
    origen_plan_actual: str
    hasta_plan_actual: Optional[datetime]
    tramo: Optional[str]
    requiere_acudiente: bool
    metodos: List[str]


@router.get("/planes/oferta", response_model=OfertaOut)
def ver_oferta(db: DBSession = Depends(get_db), current_user: User = Depends(get_current_user)) -> OfertaOut:
    _solo_estudiante(current_user)
    return OfertaOut(**pagos_service.oferta(db, current_user))


# ---------------------------------------------------------------------------
# Pagos del estudiante
# ---------------------------------------------------------------------------


class CrearPagoRequest(BaseModel):
    # Ningún campo extra: un número de tarjeta mandado por error se rechaza (ver arriba).
    model_config = ConfigDict(extra="forbid")

    plan: str = Field(pattern=r"^(pago|vip)$")
    metodo: str = Field(pattern=r"^(tarjeta|pse|nequi)$")
    pagador_tipo: str = Field(pattern=r"^(estudiante|acudiente)$")
    pagador_nombre: Optional[str] = Field(default=None, max_length=200)
    pagador_correo: Optional[str] = Field(default=None, max_length=255, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class ConfirmarPagoRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Los últimos 4 de la tarjeta o del celular de Nequi · nunca el número completo.
    ultimos4: Optional[str] = Field(default=None, pattern=r"^\d{4}$")
    # PSE · el banco elegido (en la simulada, `banco_rechazo` prueba el rechazo).
    banco: Optional[str] = Field(default=None, max_length=40, pattern=r"^[a-z0-9_]+$")


class PagoOut(BaseModel):
    id: UUID
    plan: str
    monto: int
    precio_lista: Optional[int] = None
    credito: Optional[int] = None
    moneda: str
    estado: str
    motivo: Optional[str]
    proveedor: str
    referencia: str
    metodo: str
    ultimos4: Optional[str]
    pagador_tipo: str
    pagador_nombre: Optional[str]
    pagador_correo: Optional[str]
    simulado: bool
    precio_provisional: Optional[bool]
    creado_en: datetime
    aprobado_en: Optional[datetime]
    # Del plan que activó · None si no se aprobó.
    plan_desde: Optional[datetime] = None
    plan_hasta: Optional[datetime] = None
    # True = el plan arranca cuando vence el actual. Lo decide el backend: el
    # front no puede deducirlo comparando fechas, porque estas van en UTC sin
    # zona y el navegador las lee en hora local (en producción, una compra nueva
    # salía como "renovaste", 5 horas en el futuro).
    es_renovacion: bool = False


def _pago_out(db: DBSession, p: Pago) -> PagoOut:
    from app.db.models import UserPlan

    fila = db.query(UserPlan).filter(UserPlan.id == p.user_plan_id).first() if p.user_plan_id else None
    return PagoOut(
        id=p.id, plan=p.plan, monto=p.monto, precio_lista=p.precio_lista, credito=p.credito,
        moneda=p.moneda, estado=p.estado, motivo=p.motivo,
        proveedor=p.proveedor, referencia=p.referencia, metodo=p.metodo, ultimos4=p.ultimos4,
        pagador_tipo=p.pagador_tipo, pagador_nombre=p.pagador_nombre, pagador_correo=p.pagador_correo,
        simulado=bool(p.simulado), precio_provisional=p.precio_provisional, creado_en=p.creado_en,
        aprobado_en=p.aprobado_en,
        plan_desde=fila.desde if fila else None, plan_hasta=fila.hasta if fila else None,
        es_renovacion=bool(fila and p.aprobado_en and fila.desde > p.aprobado_en + timedelta(minutes=1)),
    )


@router.post("/me/pagos", response_model=PagoOut, status_code=status.HTTP_201_CREATED)
def crear_pago(
    request: CrearPagoRequest,
    db: DBSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> PagoOut:
    _solo_estudiante(current_user)
    try:
        pago = pagos_service.crear_pago(
            db, current_user,
            plan=request.plan, metodo=request.metodo, pagador_tipo=request.pagador_tipo,
            pagador_nombre=request.pagador_nombre, pagador_correo=request.pagador_correo,
        )
    except pagos_service.CompraNoPermitida as e:
        raise _error(e)
    return _pago_out(db, pago)


@router.post("/me/pagos/{pago_id}/confirmar", response_model=PagoOut)
def confirmar_pago(
    pago_id: UUID,
    request: ConfirmarPagoRequest,
    db: DBSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> PagoOut:
    _solo_estudiante(current_user)
    try:
        pago = pagos_service.confirmar_pago(
            db, current_user, pago_id, DatosConfirmacion(ultimos4=request.ultimos4, banco=request.banco),
        )
    except pagos_service.CompraNoPermitida as e:
        raise _error(e)
    return _pago_out(db, pago)


@router.get("/me/pagos", response_model=List[PagoOut])
def mis_pagos(db: DBSession = Depends(get_db), current_user: User = Depends(get_current_user)) -> List[PagoOut]:
    _solo_estudiante(current_user)
    return [_pago_out(db, p) for p in pagos_service.mis_pagos(db, current_user)]


# ---------------------------------------------------------------------------
# La agencia · ver los pagos (los simulados se revierten con scripts/pagos_simulados.py
# o activando el plan que corresponda desde /gh/planes)
# ---------------------------------------------------------------------------


class PagoAdminOut(PagoOut):
    user_id: UUID
    email: Optional[str]
    # "Subió a VIP pagando; tenía un plan Pago activado a mano (por …, …)" · solo
    # para la agencia (lleva el nombre de quien lo activó).
    plan_a_mano: Optional[str] = None


@router.get("/admin/pagos", response_model=List[PagoAdminOut])
def listar_pagos(
    simulado: Optional[bool] = Query(None),
    estado: Optional[str] = Query(None, pattern=r"^(pendiente|aprobado|rechazado|revertido)$"),
    limit: int = Query(100, ge=1, le=500),
    db: DBSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> List[PagoAdminOut]:
    from app.api.v1.admin_planes import _ver

    _ver(current_user)
    q = db.query(Pago, User.email).join(User, User.id == Pago.user_id)
    if simulado is not None:
        q = q.filter(Pago.simulado.is_(simulado))
    if estado:
        q = q.filter(Pago.estado == estado)
    return [
        PagoAdminOut(
            **_pago_out(db, p).model_dump(), user_id=p.user_id, email=email,
            plan_a_mano=(p.plan_a_mano or {}).get("texto") if isinstance(p.plan_a_mano, dict) else None,
        )
        for p, email in q.order_by(Pago.creado_en.desc()).limit(limit).all()
    ]
