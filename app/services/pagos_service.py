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
- De Pago a VIP → arranca hoy con su duración completa. Desde el 29-11 (hallazgo
  #1 de pagos) se le descuenta lo NO usado del plan Pago que pagó, prorrateado
  por días (`precios_planes.CREDITO_AL_SUBIR`, regla definitiva desde el 29-11),
  y ese Pago queda cerrado con una fila nueva: ya se le devolvió en
  el descuento, así que no vuelve a regir si el VIP vence antes. Ver
  `credito_al_subir`.

## La activación es la de siempre

Al aprobarse se agrega una fila a `user_plans`, como cuando activa la agencia
(`admin_planes.activar`), con `activado_por_id = None` (el sistema) y
`metodo = "pasarela simulada · <referencia>"`, y queda en la auditoría. El plan
vigente lo sigue decidiendo SOLO `plan_service.plan_vigente`.
"""
from __future__ import annotations

import logging
import math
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
    precio: int = 0
    # Lo que se descuenta por el plan menor ya pagado · 0 si no aplica.
    credito: int = 0
    credito_detalle: tuple = ()
    # Lo que se cobra: precio - crédito, nunca negativo.
    a_pagar: int = 0


@dataclass(frozen=True)
class Credito:
    monto: int
    # Una entrada por plan pagado que se descuenta (dict serializable a JSON).
    detalle: tuple
    # Hasta cuándo tenía el plan que se descuenta (el último vencimiento).
    hasta: Optional[datetime]
    plan: Optional[str]


SIN_CREDITO = Credito(0, (), None, None)


def _dias(delta: timedelta) -> float:
    return delta.total_seconds() / 86400


def credito_al_subir(db: Any, user: Any, plan: str, ahora: Optional[datetime] = None) -> Credito:
    """Lo NO usado de los planes menores que pagó, para descontarlo al subir.

    Regla definitiva (`precios_planes.CREDITO_AL_SUBIR = "prorrateo_por_dias"`,
    JP 29-11):

        crédito = precio pagado × días que le quedan / días totales del plan

    redondeado a pesos. El día empezado cuenta como NO usado (a favor de la
    familia): quien pagó hace un minuto recupera todo. Una renovación que
    todavía no arranca cuenta completa.

    Solo cuentan los pagos aprobados por la pasarela (un plan de colegio o uno
    activado a mano por la agencia no tiene precio pagado que prorratear) y
    solo una vez: un pago que ya se descontó en otra compra no se vuelve a
    descontar.
    """
    from app.db.models import Pago, UserPlan

    if precios_planes.CREDITO_AL_SUBIR != "prorrateo_por_dias":
        return SIN_CREDITO
    ahora = ahora or datetime.utcnow()
    orden = matriz.ORDEN_PLAN
    menores = [p for p in PLANES_COMPRABLES if orden.get(p, 0) < orden.get(plan, 0)]
    if not menores:
        return SIN_CREDITO

    aprobados = db.query(Pago).filter(Pago.user_id == user.id, Pago.estado == "aprobado").all()
    ya_descontados = {
        d.get("referencia") for p in aprobados for d in (p.credito_detalle or []) if isinstance(d, dict)
    }
    filas = []
    for p in aprobados:
        if p.plan not in menores or p.user_plan_id is None or p.referencia in ya_descontados:
            continue
        fila = db.query(UserPlan).filter(UserPlan.id == p.user_plan_id).first()
        if fila is None or fila.hasta is None or fila.hasta <= ahora:
            continue
        filas.append((p, fila))

    detalle = []
    usadas = []
    total = 0
    for p, fila in sorted(filas, key=lambda x: x[1].desde):
        dias_totales = max(1, round(_dias(fila.hasta - fila.desde)))
        dias_restantes = min(dias_totales, math.ceil(_dias(fila.hasta - max(fila.desde, ahora))))
        monto = round(p.monto * dias_restantes / dias_totales)
        if monto <= 0:
            continue
        total += monto
        usadas.append(fila)
        detalle.append(
            {
                "referencia": p.referencia,
                "plan": p.plan,
                "user_plan_id": str(fila.id),
                "pagado": p.monto,
                "dias_totales": dias_totales,
                "dias_restantes": dias_restantes,
                "credito": monto,
                "desde": fila.desde.isoformat(),
                "hasta": fila.hasta.isoformat(),
            }
        )
    if not detalle:
        return SIN_CREDITO
    # Nunca más que el precio del plan nuevo: el total a pagar no es negativo.
    total = min(total, precios_planes.PRECIOS_PLANES[plan])
    return Credito(total, tuple(detalle), max(f.hasta for f in usadas), detalle[0]["plan"])


def plan_a_mano_vigente(db: Any, user: Any, ahora: Optional[datetime] = None) -> Optional[Any]:
    """La fila del plan Pago/VIP que rige hoy, si la activó la agencia a mano.

    La agencia activa desde `/gh/planes` (`admin_planes.activar`) y deja su id en
    `activado_por_id`; la pasarela y los cierres automáticos lo dejan en NULL.
    Un plan de colegio no es una fila, así que no cuenta.
    """
    fila = plan_service.plan_propio_vigente(db, user.id, ahora)
    if fila is None or fila.activado_por_id is None or fila.plan not in PLANES_COMPRABLES:
        return None
    return fila


def marca_plan_a_mano(db: Any, fila: Any, plan_comprado: str) -> dict:
    """Lo que la agencia lee en el pago: compró pagando teniendo un plan a mano.

    Decisión de JP (29-11): el cierre se mantiene (el VIP incluye el Pago), pero
    si ese plan a mano lo pagó por transferencia u otro medio, la agencia tiene
    que enterarse para decidir si le devuelve algo. Queda en el pago y en la
    auditoría, con quién lo activó y cuándo.
    """
    from app.db.models import User

    quien = db.get(User, fila.activado_por_id) if fila.activado_por_id else None
    por = (quien.name or quien.email) if quien is not None else "la agencia"
    cuando = en_colombia(fila.creado_en or fila.desde)
    nombre_tenia = precios_planes.NOMBRE_PLAN.get(fila.plan, fila.plan)
    nombre_compro = precios_planes.NOMBRE_PLAN.get(plan_comprado, plan_comprado)
    if matriz.ORDEN_PLAN.get(plan_comprado, 0) > matriz.ORDEN_PLAN.get(fila.plan, 0):
        accion = f"Subió a {nombre_compro} pagando"
    else:
        accion = f"Pagó el plan {nombre_compro}"
    return {
        "texto": f"{accion}; tenía un plan {nombre_tenia} activado a mano (por {por}, {cuando:%d/%m/%Y}).",
        "user_plan_id": str(fila.id),
        "plan": fila.plan,
        "activado_por_id": str(fila.activado_por_id) if fila.activado_por_id else None,
        "activado_por": por,
        "activado_en": (fila.creado_en or fila.desde).isoformat(),
        "metodo": fila.metodo,
        "hasta": fila.hasta.isoformat() if fila.hasta else None,
    }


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

    precio = precios_planes.PRECIOS_PLANES[plan]

    def no(motivo: str) -> Compra:
        return Compra(plan, False, motivo, None, None, meses, precio=precio, a_pagar=precio)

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
    credito = credito_al_subir(db, user, plan, ahora)
    return Compra(
        plan, True, None, desde, desde + _duracion(meses), meses, es_renovacion,
        precio=precio, credito=credito.monto, credito_detalle=credito.detalle,
        a_pagar=max(0, precio - credito.monto),
    )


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
        # De qué plan sale el crédito y hasta cuándo lo tenía · para el texto
        # "Ya tienes el plan Pago hasta el … · mejóralo".
        cred = credito_al_subir(db, user, plan, ahora) if compra.credito else SIN_CREDITO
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
                "credito": compra.credito,
                "a_pagar": compra.a_pagar,
                "credito_plan": cred.plan,
                "credito_nombre_plan": precios_planes.NOMBRE_PLAN.get(cred.plan) if cred.plan else None,
                "credito_hasta": cred.hasta,
            }
        )
    return {
        "planes": planes,
        "precio_provisional": precios_planes.PROVISIONAL,
        # Un plan que activó la agencia a mano no genera crédito (no hay precio
        # pagado que prorratear): si lo pagó por fuera, comprar aquí sería pagar
        # dos veces. La pantalla avisa antes de pagar (decisión de JP, 29-11).
        "plan_activado_por_asesor": plan_a_mano_vigente(db, user, ahora) is not None,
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
    # Con la pasarela simulada no se cobra nada y se activa con un clic (JP,
    # 2026-12-16): no hay quien pague. Con una real, la regla vuelve sola.
    if requiere_acudiente(user) and not pasarela.simulada:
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

    precio = compra.precio
    # Se cobra lo que queda después del crédito por el plan menor ya pagado.
    a_pagar = compra.a_pagar
    referencia = _referencia(pasarela.simulada)
    cobro = pasarela.crear_cobro(
        DatosCobro(
            referencia=referencia,
            monto=a_pagar,
            moneda=precios_planes.MONEDA,
            descripcion=f"Plan {precios_planes.NOMBRE_PLAN[plan]} de Mentoring · {compra.meses} meses",
            correo_pagador=correo or "",
            metodo=metodo,
        )
    )
    pago = Pago(
        user_id=user.id,
        plan=plan,
        monto=a_pagar,
        precio_lista=precio,
        credito=compra.credito or None,
        credito_detalle=list(compra.credito_detalle) or None,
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
            # Antes de agregar la fila nueva: ¿lo que regía lo activó la agencia a mano?
            a_mano = plan_a_mano_vigente(db, user, ahora)
            if a_mano is not None:
                pago.plan_a_mano = marca_plan_a_mano(db, a_mano, pago.plan)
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
            _cerrar_planes_descontados(db, user, pago, fila, ahora)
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
                    "precio_lista": pago.precio_lista,
                    "credito": pago.credito,
                    "desde": compra.desde.isoformat() if compra.desde else None,
                    "hasta": compra.hasta.isoformat() if compra.hasta else None,
                    "renovacion": compra.es_renovacion,
                    "pagador_tipo": pago.pagador_tipo,
                    "plan_a_mano": pago.plan_a_mano,
                },
                commit=False,
            )
    elif resultado.estado == ESTADO_RECHAZADO:
        pago.estado = ESTADO_RECHAZADO
        pago.motivo = resultado.motivo
    db.commit()
    db.refresh(pago)
    return pago


def _cerrar_planes_descontados(db: Any, user: Any, pago: Any, nuevo: Any, ahora: datetime) -> None:
    """El plan que se descontó queda cerrado · con filas nuevas, nunca editando.

    `user_plans` no se edita (ver el modelo): para que el Pago descontado no
    vuelva a regir si el VIP vence antes, se agrega una fila `gratis` sin
    vencimiento justo antes del VIP. El plan vigente es la fila vigente con el
    `desde` más reciente: mientras dura el VIP manda el VIP; cuando vence, manda
    el cierre (gratis) y no el Pago ya devuelto.

    Una renovación de Pago que todavía no arrancaba (`desde` futuro) le ganaría
    al VIP cuando llegue su fecha. Para esa se agrega, en su `desde`, otro
    cierre y la continuación del VIP hasta su mismo vencimiento.
    """
    from app.db.models import UserPlan

    detalle = [d for d in (pago.credito_detalle or []) if isinstance(d, dict)]
    if not pago.credito or not detalle:
        return
    nombre = precios_planes.NOMBRE_PLAN.get(detalle[0].get("plan"), "anterior")
    metodo = f"cierre del plan {nombre} al subir · {pago.referencia}"[:120]
    notas = f"Se descontaron ${pago.credito:,} de lo no usado del plan {nombre}.".replace(",", ".")
    un_us = timedelta(microseconds=1)

    def cierre(desde: datetime) -> None:
        db.add(UserPlan(
            user_id=user.id, plan=plan_service.PLAN_GRATIS, desde=desde, hasta=None,
            activado_por_id=None, metodo=metodo, notas=notas, creado_en=ahora,
        ))

    cierre(nuevo.desde - un_us)
    futuros = sorted({datetime.fromisoformat(d["desde"]) for d in detalle if d.get("desde")})
    for desde in futuros:
        if desde <= nuevo.desde:
            continue
        cierre(desde + un_us)
        if nuevo.hasta is None or nuevo.hasta > desde + 2 * un_us:
            db.add(UserPlan(
                user_id=user.id, plan=nuevo.plan, desde=desde + 2 * un_us, hasta=nuevo.hasta,
                activado_por_id=None, metodo=nuevo.metodo,
                notas="Continuación del plan comprado (aquí arrancaba una renovación ya descontada).",
                creado_en=ahora,
            ))


def _atender_solicitud(user: Any) -> None:
    """Si había pedido "Quiero activar el plan" desde el muro, ya quedó atendido."""
    from app.api.v1.admin_planes import PREFIJO_SOLICITUD

    if user.gh_contact_status == "pending" and (user.gh_contact_message or "").startswith(PREFIJO_SOLICITUD):
        user.gh_contact_status = "converted"


def mis_pagos(db: Any, user: Any) -> List[Any]:
    from app.db.models import Pago

    return db.query(Pago).filter(Pago.user_id == user.id).order_by(Pago.creado_en.desc()).limit(50).all()
