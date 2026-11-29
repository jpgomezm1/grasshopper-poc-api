"""Plan activado a mano por la agencia y después una compra en la app · JP, 29-11.

La agencia activa el plan Pago a mano (el estudiante pagó por transferencia) y
luego el estudiante compra el VIP en la pantalla de pago. El VIP cierra ese Pago
y no hay crédito (no hay precio pagado por la pasarela que prorratear). Si lo
pagó por fuera, pagaría dos veces. Decisión de JP:

  1. Antes de pagar, la oferta dice `plan_activado_por_asesor` y la pantalla
     avisa ("Tienes un plan activado por tu asesor…"). Un plan comprado por la
     pasarela, uno de colegio o ninguno no lo activan.
  2. Al aprobarse, el pago guarda la marca (quién lo activó y cuándo) y la
     agencia la lee en `/admin/pagos`, en la lista de `/admin/planes` y en el
     historial del estudiante; también queda en la auditoría.
  3. El cierre se mantiene: el VIP rige y el Pago a mano no vuelve.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from tests.test_bot_gratuito_b4 import app_db  # noqa: F401
from tests.test_pagos_pasarela_simulada import _h, _pagar, escenario  # noqa: F401

pytestmark = pytest.mark.planes_reales


def _activar_a_mano(c, ids, plan="pago"):
    h = _h(c, "comercial@pago.dev")
    r = c.post(
        f"/api/v1/admin/planes/{ids['sara']}",
        json={"plan": plan, "metodo": "transferencia"},
        headers=h,
    )
    assert r.status_code == 200, r.text
    return h


def test_la_oferta_avisa_si_el_plan_lo_activo_la_agencia(escenario):
    app, _, ids = escenario
    with TestClient(app) as c:
        h = _h(c, "sara@pago.dev")
        antes = c.get("/api/v1/planes/oferta", headers=h).json()
        _activar_a_mano(c, ids)
        despues = c.get("/api/v1/planes/oferta", headers=h).json()
    assert antes["plan_activado_por_asesor"] is False
    assert despues["plan_activado_por_asesor"] is True
    assert despues["plan_actual"] == "pago"
    # Sin crédito: no hay pago por la pasarela que prorratear.
    vip = despues["planes"][1]
    assert vip["comprable"] is True and vip["credito"] == 0


def test_un_plan_comprado_en_la_app_no_dispara_el_aviso(escenario):
    app, _, _ids = escenario
    with TestClient(app) as c:
        h = _h(c, "sara@pago.dev")
        _, r = _pagar(c, h, "pago")
        assert r.json()["estado"] == "aprobado"
        oferta = c.get("/api/v1/planes/oferta", headers=h).json()
    assert oferta["plan_activado_por_asesor"] is False


def test_subir_a_vip_deja_la_marca_para_la_agencia(escenario):
    from app.db.models import AuditLog, Pago

    app, Sesion, ids = escenario
    with TestClient(app) as c:
        hc = _activar_a_mano(c, ids)
        hs = _h(c, "sara@pago.dev")
        creado, r = _pagar(c, hs, "vip")
        assert r.json()["estado"] == "aprobado", r.text
        plan = c.get("/api/v1/me/plan", headers=hs).json()
        pagos = c.get("/api/v1/admin/pagos", headers=hc).json()
        lista = c.get("/api/v1/admin/planes", headers=hc).json()
        detalle = c.get(f"/api/v1/admin/planes/{ids['sara']}", headers=hc).json()
        # El estudiante no ve quién se lo activó: la marca es de la agencia.
        mios = c.get("/api/v1/me/pagos", headers=hs).json()

    # El cierre se mantiene: rige el VIP.
    assert plan["plan"] == "vip"

    [p] = pagos
    assert p["referencia"] == creado["referencia"]
    texto = p["plan_a_mano"]
    assert texto.startswith("Subió a VIP pagando; tenía un plan Pago activado a mano (por ")
    assert texto.endswith(").")

    [fila] = [f for f in lista if f["user_id"] == str(ids["sara"])]
    assert fila["aviso_pago"] == texto
    assert detalle["aviso_pago"] == texto
    [comprado] = [h for h in detalle["historial"] if h["pago_referencia"] == creado["referencia"]]
    assert comprado["pago_plan_a_mano"] == texto

    assert "plan_a_mano" not in mios[0]

    s = Sesion()
    try:
        pago = s.query(Pago).filter(Pago.referencia == creado["referencia"]).one()
        marca = pago.plan_a_mano
        assert marca["plan"] == "pago" and marca["metodo"] == "transferencia"
        assert marca["activado_por_id"] == str(ids["comercial"])
        [log] = s.query(AuditLog).filter(AuditLog.action == "plan.pagado").all()
        assert log.payload["plan_a_mano"]["texto"] == texto
    finally:
        s.close()


def test_sin_plan_a_mano_el_pago_no_lleva_marca(escenario):
    from app.db.models import Pago

    app, Sesion, ids = escenario
    with TestClient(app) as c:
        hs = _h(c, "sara@pago.dev")
        _pagar(c, hs, "pago")
        creado, _ = _pagar(c, hs, "vip")
        pagos = c.get("/api/v1/admin/pagos", headers=_h(c, "comercial@pago.dev")).json()
    assert all(p["plan_a_mano"] is None for p in pagos)
    s = Sesion()
    try:
        assert s.query(Pago).filter(Pago.referencia == creado["referencia"]).one().plan_a_mano is None
    finally:
        s.close()


def test_un_plan_gratis_puesto_a_mano_no_cuenta(escenario):
    """Bajar a gratis también es una fila de la agencia, pero no hay nada pagado."""
    app, _, ids = escenario
    with TestClient(app) as c:
        _activar_a_mano(c, ids, plan="gratis")
        oferta = c.get("/api/v1/planes/oferta", headers=_h(c, "sara@pago.dev")).json()
    assert oferta["plan_activado_por_asesor"] is False
