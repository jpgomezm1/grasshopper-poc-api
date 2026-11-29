"""Comprar un plan · la oferta, el cobro y la activación (pantalla de pago, 2026-11-29).

Pedido de JP: "hacer de una vez el screen de pago, todavía con una pasarela
simulada ya que todavía no la hemos escogido". Decisiones suyas:

1. **El pago simulado activa el plan de una vez**, en producción y para
   cualquiera (riesgo asumido). Por eso cada pago queda `simulado` y la pantalla
   dice "Pago de prueba: no se cobra nada".
2. **Precios de ejemplo** en `app/data/precios_planes.py`, marcados provisionales.
3. **Se compran Pago y VIP**, con lo que incluye cada uno sacado de la matriz real
   de permisos (`permisos_service.incluye`).

## Comprar lo que ya tiene · renovación

- Su colegio (licencia) ya le da el plan → no se compra: no tiene sentido
  cobrarle a la familia lo que paga el colegio.
- Tiene un plan MEJOR vigente (VIP y quiere Pago) → no se compra.
- Tiene el MISMO plan vigente con vencimiento → se puede **renovar** solo en los
  últimos `VENTANA_RENOVACION_DIAS`, y el plan nuevo arranca cuando vence el
  actual (no se pisan: pagar antes no le quita días). Fuera de la ventana se
  le dice desde cuándo puede renovar; así nadie apila años sin querer.
- El mismo plan sin vencimiento → no se compra.
- De Pago a VIP → arranca hoy (sube de una vez; lo que le quedaba de Pago vuelve
  a regir si el VIP vence antes).

## La activación es la de siempre

Al aprobarse se agrega una fila a `user_plans`, como cuando activa la agencia
(`admin_planes.activar`), con `activado_por_id = None` (el sistema) y
`metodo = "pasarela simulada · <referencia>"`, y queda en la auditoría. El plan
vigente lo sigue decidiendo SOLO `plan_service.plan_vigente`.
"""
from __future__ import annotations

import logging
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, List, Optional

from app.core.hora_colombia import en_colombia
from app.data import permisos as matriz
from app.data import precios_planes
from app.services import permisos_service, plan_service
from app.services.pasarela import Pasarela, obtener_pasarela
from app.services.pasarela.base import (
    ESTADO_APROBADO,
    ESTADO_PENDIENTE,
    ESTADO_RECHAZADO,
    DatosCobro,
    DatosConfirmacion,
)

logger = logging.getLogger(__name__)

PLANES_COMPRABLES = ("pago", "vip")
METODOS = ("tarjeta", "pse", "nequi")
VENTANA_RENOVACION_DIAS = 60
# Tope de intentos por hora · un reintento tras un rechazo es normal; cientos no.
MAX_INTENTOS_POR_HORA = 20

# Lo que la persona lee cuando no puede comprar · por qué y qué hacer.
NO_LICENCIA = "Tu colegio ya te da acceso a este plan. No tienes que pagarlo."
NO_MEJOR = "Ya tienes el plan VIP, que incluye todo lo del plan Pago."
NO_SIN_VENCIMIENTO = "Ya tienes este plan activo y no vence."


class CompraNoPermitida(Exception):
    def __init__(self, mensaje: str, status: int = 409):
        super().__init__(mensaje)
        self.mensaje = mensaje
        self.status = status


@dataclass(frozen=True)
class Compra:
    plan: str
    permitida: bool
    motivo: Optional[str]
    desde: Optional[datetime]
    hasta: Optional[datetime]
    meses: int
    es_renovacion: bool = False


def meses_del_plan(user: Any) -> int:
    """Los mismos meses que usa la agencia al activar a mano (12, o 6 si es profesional)."""
    from app.api.v1.admin_planes import MESES_POR_DEFECTO, MESES_PROFESIONAL
    from app.data.onboarding_hechos import RUTA_PROFESIONAL

    return MESES_PROFESIONAL if permisos_service.tramo_de(user) == RUTA_PROFESIONAL else MESES_POR_DEFECTO


def _duracion(meses: int) -> timedelta:
    # Misma cuenta que `admin_planes.activar`.
    return timedelta(days=round(meses * 30.44))


def requiere_acudiente(user: Any) -> bool:
    """Si el estudiante es menor de edad, paga su acudiente.

    `is_minor` da menor cuando no sabe la fecha de nacimiento (por defecto, lo
    más protector). A un profesional sin fecha no se le pide acudiente: está
    trabajando, es adulto.
    """
    from app.data.onboarding_hechos import RUTA_PROFESIONAL
    from app.services.consent_service import is_minor

    if permisos_service.tramo_de(user) == RUTA_PROFESIONAL and user.birthdate is None:
        return False
    return is_minor(user)


def evaluar_compra(db: Any, user: Any, plan: str, ahora: Optional[datetime] = None) -> Compra:
    """¿Puede comprar `plan` hoy? Y si sí, desde y hasta cuándo le queda."""
    from sqlalchemy import func

    from app.db.models import UserPlan

    ahora = ahora or datetime.utcnow()
    meses = meses_del_plan(user)
    vigente = plan_service.plan_vigente(db, user, ahora)
    orden = matriz.ORDEN_PLAN

    def no(motivo: str) -> Compra:
        return Compra(plan, False, motivo, None, None, meses)

    if vigente.origen in ("licencia", "rol") and orden.get(vigente.plan, 0) >= orden[plan]:
        return no(NO_LICENCIA)
    if orden.get(vigente.plan, 0) > orden[plan]:
        return no(NO_MEJOR)

    desde = ahora
    es_renovacion = False
    if vigente.plan == plan and vigente.origen == "propio":
        if vigente.hasta is None:
            return no(NO_SIN_VENCIMIENTO)
        # Lo que ya tiene cubierto de este plan, contando renovaciones futuras.
        cubierto = (
            db.query(func.max(UserPlan.hasta))
            .filter(UserPlan.user_id == user.id, UserPlan.plan == plan, UserPlan.hasta > ahora)
            .scalar()
        ) or vigente.hasta
        if cubierto - ahora > timedelta(days=VENTANA_RENOVACION_DIAS):
            abre = cubierto - timedelta(days=VENTANA_RENOVACION_DIAS)
            return no(
                # En hora de Colombia: en UTC, cerca de la medianoche, la fecha
                # se corría un día (hallazgo de pagos del 29-11).
                f"Ya tienes este plan hasta el {en_colombia(cubierto):%d/%m/%Y}. "
                f"Puedes renovarlo desde el {en_colombia(abre):%d/%m/%Y}."
            )
        desde = cubierto
        es_renovacion = True
    return Compra(plan, True, None, desde, desde + _duracion(meses), meses, es_renovacion)


# ---------------------------------------------------------------------------
# La oferta · lo que lee la pantalla de pago
# ---------------------------------------------------------------------------


def oferta(db: Any, user: Any) -> dict:
    from app.services.pasarela import obtener_pasarela

    tramo = permisos_service.tramo_de(user)
    vigente = plan_service.plan_vigente(db, user)
    pasarela = obtener_pasarela()
    ahora = datetime.utcnow()
    planes = []
    for plan in PLANES_COMPRABLES:
        compra = evaluar_compra(db, user, plan, ahora)
        planes.append(
            {
                "plan": plan,
                "nombre": precios_planes.NOMBRE_PLAN[plan],
                "precio": precios_planes.PRECIOS_PLANES[plan],
                "moneda": precios_planes.MONEDA,
                "meses": compra.meses,
                "incluye": [
                    {"clave": i.clave, "nombre": i.nombre, "solo_vip": i.plan == "vip", "pronto": i.pronto}
                    for i in permisos_service.incluye(plan, tramo)
                ],
                "comprable": compra.permitida,
                "motivo_no_comprable": compra.motivo,
                "es_renovacion": compra.es_renovacion,
                "desde": compra.desde,
                "hasta": compra.hasta,
            }
        )
    return {
        "planes": planes,
        "precio_provisional": precios_planes.PROVISIONAL,
        "pagos_activos": pasarela is not None,
        "simulado": bool(pasarela and pasarela.simulada),
        "plan_actual": vigente.plan,
        "origen_plan_actual": vigente.origen,
        "hasta_plan_actual": vigente.hasta,
        "tramo": tramo,
        "requiere_acudiente": requiere_acudiente(user),
        "metodos": list(METODOS),
    }


# ---------------------------------------------------------------------------
# El cobro
# ---------------------------------------------------------------------------


def _referencia(simulado: bool) -> str:
    # Legible para quien atiende ("SIM-…" se ve que es de prueba) y sin adivinar.
    prefijo = "SIM" if simulado else "MEN"
    return f"{prefijo}-{datetime.utcnow():%Y%m%d}-{secrets.token_hex(4).upper()}"


def _pasarela_o_error() -> Pasarela:
    pasarela = obtener_pasarela()
    if pasarela is None:
        raise CompraNoPermitida(
            "La compra en línea está apagada por ahora. Pide que te contacte un asesor.", status=503,
        )
    return pasarela


def crear_pago(
    db: Any,
    user: Any,
    *,
    plan: str,
    metodo: str,
    pagador_tipo: str,
    pagador_nombre: Optional[str],
    pagador_correo: Optional[str],
) -> Any:
    from app.db.models import Pago

    pasarela = _pasarela_o_error()
    if plan not in PLANES_COMPRABLES:
        raise CompraNoPermitida("Ese plan no se puede comprar.", status=422)
    if metodo not in METODOS:
        raise CompraNoPermitida("Ese método de pago no existe.", status=422)

    compra = evaluar_compra(db, user, plan)
    if not compra.permitida:
        raise CompraNoPermitida(compra.motivo or "No puedes comprar este plan.")

    nombre = (pagador_nombre or "").strip() or None
    correo = (pagador_correo or "").strip().lower() or None
    if requiere_acudiente(user):
        # Habeas Data y sentido común: un menor no paga solo; quien paga es su
        # acudiente, y queda registrado quién fue.
        if pagador_tipo != "acudiente":
            raise CompraNoPermitida("Como eres menor de edad, el pago lo hace tu acudiente.", status=422)
        if not nombre or not correo:
            raise CompraNoPermitida("Escribe el nombre y el correo de tu acudiente.", status=422)
        if correo == (user.email or "").lower():
            raise CompraNoPermitida("El correo del acudiente tiene que ser distinto al tuyo.", status=422)
    elif pagador_tipo == "estudiante":
        nombre = nombre or user.name
        correo = correo or user.email
    elif not nombre or not correo:
        raise CompraNoPermitida("Escribe el nombre y el correo de quien paga.", status=422)

    hace_una_hora = datetime.utcnow() - timedelta(hours=1)
    intentos = db.query(Pago).filter(Pago.user_id == user.id, Pago.creado_en >= hace_una_hora).count()
    if intentos >= MAX_INTENTOS_POR_HORA:
        raise CompraNoPermitida("Hiciste muchos intentos seguidos. Espera un rato y vuelve a intentarlo.", status=429)

    precio = precios_planes.PRECIOS_PLANES[plan]
    referencia = _referencia(pasarela.simulada)
    cobro = pasarela.crear_cobro(
        DatosCobro(
            referencia=referencia,
            monto=precio,
            moneda=precios_planes.MONEDA,
            descripcion=f"Plan {precios_planes.NOMBRE_PLAN[plan]} de Mentoring · {compra.meses} meses",
            correo_pagador=correo or "",
            metodo=metodo,
        )
    )
    pago = Pago(
        user_id=user.id,
        plan=plan,
        monto=precio,
        moneda=precios_planes.MONEDA,
        precio_provisional=precios_planes.PROVISIONAL,
        estado=ESTADO_PENDIENTE,
        proveedor=pasarela.proveedor,
        referencia=referencia,
        referencia_proveedor=cobro.referencia_proveedor,
        metodo=metodo,
        pagador_tipo=pagador_tipo,
        pagador_nombre=nombre,
        pagador_correo=correo,
        simulado=pasarela.simulada,
        creado_en=datetime.utcnow(),
    )
    db.add(pago)
    db.commit()
    db.refresh(pago)
    return pago


def confirmar_pago(db: Any, user: Any, pago_id: Any, datos: DatosConfirmacion) -> Any:
    """Cierra el cobro · idempotente: confirmar dos veces no crea dos planes."""
    from app.db.models import Pago, UserPlan
    from app.services.audit_service import log_action

    pasarela = _pasarela_o_error()
    # FOR UPDATE: dos confirmaciones a la vez (doble clic, dos pestañas) se
    # ponen en fila y la segunda ya ve el pago aprobado. SQLite lo ignora.
    pago = (
        db.query(Pago).filter(Pago.id == pago_id, Pago.user_id == user.id).with_for_update().first()
    )
    if pago is None:
        raise CompraNoPermitida("No encontramos ese pago.", status=404)
    if pago.estado != ESTADO_PENDIENTE:
        # Aprobado, rechazado o revertido: ya está cerrado. Un reintento tras un
        # rechazo es un pago NUEVO (otra referencia), para que cada intento quede.
        db.rollback()
        return pago
    if not pasarela.confirma_el_cliente or pago.proveedor != pasarela.proveedor:
        # Con una pasarela real la confirmación llega del proveedor (webhook),
        # nunca del navegador: si no, cualquiera se "aprobaría" su pago.
        raise CompraNoPermitida("Este pago se confirma con la pasarela, no desde aquí.", status=409)

    ahora = datetime.utcnow()
    pago.ultimos4 = datos.ultimos4
    pago.actualizado_en = ahora
    resultado = pasarela.confirmar(pago.referencia_proveedor or pago.referencia, datos)

    if resultado.estado == ESTADO_APROBADO:
        # Se vuelve a evaluar: entre crear y confirmar pudo haber comprado en otra
        # pestaña o activarlo la agencia. Si ya no aplica, no se cobra.
        compra = evaluar_compra(db, user, pago.plan, ahora)
        if not compra.permitida:
            pago.estado = ESTADO_RECHAZADO
            pago.motivo = compra.motivo
        else:
            etiqueta = "pasarela simulada" if pago.simulado else f"pasarela {pago.proveedor}"
            fila = UserPlan(
                user_id=user.id,
                plan=pago.plan,
                desde=compra.desde,
                hasta=compra.hasta,
                activado_por_id=None,
                metodo=f"{etiqueta} · {pago.referencia}",
                notas="Pago de prueba: no se cobró nada." if pago.simulado else None,
                creado_en=ahora,
            )
            db.add(fila)
            db.flush()
            pago.estado = ESTADO_APROBADO
            pago.user_plan_id = fila.id
            pago.aprobado_en = ahora
            _atender_solicitud(user)
            log_action(
                db,
                user=user,
                action="plan.pagado",
                resource_type="user",
                resource_id=str(user.id),
                payload={
                    "plan": pago.plan,
                    "referencia": pago.referencia,
                    "proveedor": pago.proveedor,
                    "simulado": pago.simulado,
                    "monto": pago.monto,
                    "desde": compra.desde.isoformat() if compra.desde else None,
                    "hasta": compra.hasta.isoformat() if compra.hasta else None,
                    "renovacion": compra.es_renovacion,
                    "pagador_tipo": pago.pagador_tipo,
                },
                commit=False,
            )
    elif resultado.estado == ESTADO_RECHAZADO:
        pago.estado = ESTADO_RECHAZADO
        pago.motivo = resultado.motivo
    db.commit()
    db.refresh(pago)
    return pago


def _atender_solicitud(user: Any) -> None:
    """Si había pedido "Quiero activar el plan" desde el muro, ya quedó atendido."""
    from app.api.v1.admin_planes import PREFIJO_SOLICITUD

    if user.gh_contact_status == "pending" and (user.gh_contact_message or "").startswith(PREFIJO_SOLICITUD):
        user.gh_contact_status = "converted"


def mis_pagos(db: Any, user: Any) -> List[Any]:
    from app.db.models import Pago

    return db.query(Pago).filter(Pago.user_id == user.id).order_by(Pago.creado_en.desc()).limit(50).all()
