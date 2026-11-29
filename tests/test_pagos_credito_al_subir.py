"""Subir de Pago a VIP descuenta lo no usado del Pago · auditoría de pagos 29-11 (#1).

Quien pagaba Pago ($490.000) y al minuto subía a VIP pagaba el VIP entero
($1.290.000). Regla definitiva desde el 29-11 (`precios_planes.CREDITO_AL_SUBIR`):
crédito = precio pagado × días restantes / días totales, redondeado a pesos; el
VIP arranca hoy completo y el Pago queda cerrado con una fila nueva.

Lo que protegen:
 1. Crédito con todos los días, la mitad y ninguno; nunca negativo.
 2. Lo cobrado (pasarela y `Pago.monto`) es precio − crédito, y el pago guarda
    precio de lista, crédito y de dónde salió.
 3. Pagar dos veces no duplica: un pago ya descontado no se vuelve a descontar,
    y confirmar dos veces no cierra dos veces.
 4. El Pago descontado no vuelve a regir si el VIP vence antes.
 5. Con licencia del colegio no hay crédito.
 6. Con la regla en "ninguno", lo de antes.
"""
from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from tests.test_bot_gratuito_b4 import app_db  # noqa: F401
from tests.test_pagos_pasarela_simulada import ACUDIENTE, _filas, _h, _pagar, escenario  # noqa: F401

pytestmark = pytest.mark.planes_reales

PAGO = 490_000
VIP = 1_290_000


def _sesion_y_usuario(Sesion, user_id):
    from app.db.models import User

    s = Sesion()
    return s, s.get(User, user_id)


def _comprar_pago(c, h):
    _, r = _pagar(c, h, "pago")
    assert r.json()["estado"] == "aprobado", r.text
    return r.json()


# --- 1 · la cuenta -----------------------------------------------------------------


def test_credito_con_todos_los_dias_mitad_y_ninguno(escenario):
    from app.db.models import UserPlan
    from app.services import pagos_service

    app, Sesion, ids = escenario
    with TestClient(app) as c:
        _comprar_pago(c, _h(c, "sara@pago.dev"))
    s, u = _sesion_y_usuario(Sesion, ids["sara"])
    try:
        fila = s.query(UserPlan).filter(UserPlan.user_id == u.id).one()
        total = (fila.hasta - fila.desde).total_seconds() / 86400

        # Pagado hace un instante: recupera todo.
        todos = pagos_service.credito_al_subir(s, u, "vip", fila.desde + timedelta(minutes=1))
        assert todos.monto == PAGO
        assert todos.plan == "pago" and todos.hasta == fila.hasta

        # A la mitad: la mitad (el día empezado cuenta como no usado).
        mitad = pagos_service.credito_al_subir(s, u, "vip", fila.desde + timedelta(days=total / 2))
        dias = round(total)
        assert mitad.monto == round(PAGO * (dias - int(total / 2)) / dias)
        assert abs(mitad.monto - PAGO / 2) <= PAGO / dias

        # Vencido: nada.
        assert pagos_service.credito_al_subir(s, u, "vip", fila.hasta).monto == 0
        # Y no hay crédito para comprar el mismo plan o uno menor.
        assert pagos_service.credito_al_subir(s, u, "pago", fila.desde).monto == 0
    finally:
        s.close()


def test_el_credito_nunca_deja_el_total_negativo(escenario, monkeypatch):
    from app.data import precios_planes
    from app.services import pagos_service

    app, Sesion, ids = escenario
    with TestClient(app) as c:
        _comprar_pago(c, _h(c, "sara@pago.dev"))
    monkeypatch.setitem(precios_planes.PRECIOS_PLANES, "vip", 100_000)
    s, u = _sesion_y_usuario(Sesion, ids["sara"])
    try:
        compra = pagos_service.evaluar_compra(s, u, "vip")
    finally:
        s.close()
    assert compra.credito == 100_000 and compra.a_pagar == 0


# --- 2 · lo que se cobra y se guarda -------------------------------------------------


def test_subir_a_vip_cobra_la_diferencia_y_lo_guarda(escenario):
    from app.db.models import Pago

    app, Sesion, ids = escenario
    with TestClient(app) as c:
        h = _h(c, "sara@pago.dev")
        pagado = _comprar_pago(c, h)
        oferta = c.get("/api/v1/planes/oferta", headers=h).json()
        creado, r = _pagar(c, h, "vip")
        plan = c.get("/api/v1/me/plan", headers=h).json()
        otra = c.get("/api/v1/planes/oferta", headers=h).json()

    vip = oferta["planes"][1]
    assert vip["precio"] == VIP and vip["credito"] == PAGO and vip["a_pagar"] == VIP - PAGO
    assert vip["credito_plan"] == "pago" and vip["credito_nombre_plan"] == "Pago"
    assert vip["credito_hasta"] is not None
    # Regla definitiva desde el 29-11 (JP): ya no se manda como provisional.
    assert "credito_provisional" not in oferta
    assert oferta["plan_activado_por_asesor"] is False
    # El plan Pago no tiene crédito (no hay nada menor que descontar).
    assert oferta["planes"][0]["credito"] == 0 and oferta["planes"][0]["a_pagar"] == PAGO

    assert creado["monto"] == VIP - PAGO and creado["precio_lista"] == VIP and creado["credito"] == PAGO
    assert r.json()["estado"] == "aprobado" and plan["plan"] == "vip"
    # Ya con VIP, nada que comprar ni que descontar.
    assert otra["planes"][1]["credito"] == 0

    s = Sesion()
    try:
        p = s.query(Pago).filter(Pago.referencia == creado["referencia"]).one()
        [d] = p.credito_detalle
        assert d["referencia"] == pagado["referencia"] and d["credito"] == PAGO
        assert d["dias_restantes"] == d["dias_totales"]
    finally:
        s.close()


# --- 3 · no se duplica ------------------------------------------------------------


def test_pagar_dos_veces_no_duplica_el_credito_ni_el_cierre(escenario):
    from app.services import pagos_service

    app, Sesion, ids = escenario
    with TestClient(app) as c:
        h = _h(c, "sara@pago.dev")
        _comprar_pago(c, h)
        # Dos pagos VIP creados a la vez (dos pestañas), con el mismo crédito.
        r1 = c.post("/api/v1/me/pagos", json={"plan": "vip", "metodo": "tarjeta", **ACUDIENTE}, headers=h).json()
        r2 = c.post("/api/v1/me/pagos", json={"plan": "vip", "metodo": "tarjeta", **ACUDIENTE}, headers=h).json()
        assert r1["credito"] == PAGO and r2["credito"] == PAGO
        a = c.post(f"/api/v1/me/pagos/{r1['id']}/confirmar", json={"ultimos4": "4242"}, headers=h).json()
        # Confirmar dos veces el mismo: idempotente.
        a2 = c.post(f"/api/v1/me/pagos/{r1['id']}/confirmar", json={"ultimos4": "4242"}, headers=h).json()
        # El segundo ya no aplica (tiene VIP): no se cobra.
        b = c.post(f"/api/v1/me/pagos/{r2['id']}/confirmar", json={"ultimos4": "4242"}, headers=h).json()
    assert a["estado"] == "aprobado" and a2["estado"] == "aprobado" and b["estado"] == "rechazado"

    filas = _filas(Sesion, ids["sara"])
    assert sorted(f.plan for f in filas) == ["gratis", "pago", "vip"]
    s, u = _sesion_y_usuario(Sesion, ids["sara"])
    try:
        # El pago ya descontado no vuelve a dar crédito (p. ej. al renovar el VIP).
        assert pagos_service.credito_al_subir(s, u, "vip").monto == 0
    finally:
        s.close()


# --- 4 · el Pago queda cerrado -------------------------------------------------------


def test_el_pago_descontado_no_vuelve_si_el_vip_vence_antes(escenario):
    from app.db.models import UserPlan
    from app.services import plan_service

    app, Sesion, ids = escenario
    with TestClient(app) as c:
        h = _h(c, "sara@pago.dev")
        _comprar_pago(c, h)
        # Un Pago que dura más que el VIP (p. ej. 6 meses de VIP para un
        # profesional): sin el cierre, al vencer el VIP volvería el Pago.
        s = Sesion()
        try:
            fila = s.query(UserPlan).filter(UserPlan.user_id == ids["sara"]).one()
            fila.hasta = fila.desde + timedelta(days=900)
            s.commit()
        finally:
            s.close()
        _, r = _pagar(c, h, "vip")
        assert r.json()["estado"] == "aprobado"
    s, u = _sesion_y_usuario(Sesion, ids["sara"])
    try:
        vip = s.query(UserPlan).filter(UserPlan.user_id == u.id, UserPlan.plan == "vip").one()
        cierre = s.query(UserPlan).filter(UserPlan.user_id == u.id, UserPlan.plan == "gratis").one()
        assert cierre.hasta is None and cierre.desde < vip.desde
        assert "cierre del plan Pago" in cierre.metodo
        assert plan_service.plan_vigente(s, u).plan == "vip"
        assert plan_service.plan_vigente(s, u, vip.hasta + timedelta(days=1)).plan == "gratis"
    finally:
        s.close()


def test_una_renovacion_de_pago_que_no_arrancaba_no_le_gana_al_vip(escenario):
    from app.db.models import UserPlan
    from app.services import plan_service

    app, Sesion, ids = escenario
    with TestClient(app) as c:
        h = _h(c, "sara@pago.dev")
        _comprar_pago(c, h)
        s = Sesion()
        try:
            # El Pago vence en 20 días: entra en la ventana de renovación.
            fila = s.query(UserPlan).filter(UserPlan.user_id == ids["sara"]).one()
            fila.desde = datetime.utcnow() - timedelta(days=345)
            fila.hasta = datetime.utcnow() + timedelta(days=20)
            s.commit()
        finally:
            s.close()
        _, ren = _pagar(c, h, "pago")
        assert ren.json()["es_renovacion"] is True
        oferta = c.get("/api/v1/planes/oferta", headers=h).json()
        _, r = _pagar(c, h, "vip")
        assert r.json()["estado"] == "aprobado"
    vip_oferta = oferta["planes"][1]
    # 20 días del primero + la renovación completa.
    assert PAGO < vip_oferta["credito"] < 2 * PAGO

    s, u = _sesion_y_usuario(Sesion, ids["sara"])
    try:
        renovacion = (
            s.query(UserPlan).filter(UserPlan.user_id == u.id, UserPlan.plan == "pago")
            .order_by(UserPlan.desde.desc()).first()
        )
        vip = (
            s.query(UserPlan).filter(UserPlan.user_id == u.id, UserPlan.plan == "vip")
            .order_by(UserPlan.desde).first()
        )
        dentro = renovacion.desde + timedelta(days=1)
        assert plan_service.plan_vigente(s, u, dentro).plan == "vip"
        assert plan_service.plan_vigente(s, u, vip.hasta + timedelta(days=1)).plan == "gratis"
    finally:
        s.close()


# --- 5 y 6 · sin crédito --------------------------------------------------------------


def test_con_licencia_del_colegio_el_vip_no_tiene_credito(escenario):
    from tests.test_planes_d1 import _colegio

    app, Sesion, ids = escenario
    s, u = _sesion_y_usuario(Sesion, ids["sara"])
    try:
        u.school_id = _colegio(s).id
        s.commit()
    finally:
        s.close()
    with TestClient(app) as c:
        h = _h(c, "sara@pago.dev")
        vip = c.get("/api/v1/planes/oferta", headers=h).json()["planes"][1]
        creado, _ = _pagar(c, h, "vip")
    assert vip["comprable"] is True and vip["credito"] == 0 and vip["a_pagar"] == VIP
    assert creado["monto"] == VIP and creado["credito"] is None
    assert sorted(f.plan for f in _filas(Sesion, ids["sara"])) == ["vip"]


def test_con_la_regla_en_ninguno_se_cobra_completo(escenario, monkeypatch):
    from app.data import precios_planes

    monkeypatch.setattr(precios_planes, "CREDITO_AL_SUBIR", "ninguno")
    app, Sesion, ids = escenario
    with TestClient(app) as c:
        h = _h(c, "sara@pago.dev")
        _comprar_pago(c, h)
        creado, _ = _pagar(c, h, "vip")
    assert creado["monto"] == VIP and creado["credito"] is None
    assert "gratis" not in [f.plan for f in _filas(Sesion, ids["sara"])]
