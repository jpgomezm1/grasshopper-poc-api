"""Pantalla de pago (2026-11-29) · la pasarela simulada y lo que activa.

Lo que protegen estos tests:
 1. Un pago aprobado activa el plan (fila en `user_plans` hecha por el sistema,
    con la referencia) y abre los permisos; uno rechazado no.
 2. Confirmar dos veces no crea dos planes.
 3. No hay atajo: crear el pago no activa nada, el estudiante no puede mandar
    `estado` ni usar el panel de la agencia, y confirmar es solo de SU pago.
 4. El backend nunca recibe el número completo de la tarjeta.
 5. Los precios salen del backend (`precios_planes`) y lo que incluye cada plan,
    de la matriz de permisos.
 6. Menor de edad → paga el acudiente. Renovación y "ya lo tienes".
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from tests.test_bot_gratuito_b4 import app_db  # noqa: F401
from tests.test_planes_d1 import _plan, _usuario

pytestmark = pytest.mark.planes_reales

ONCE = {"life_stage": "high_school", "grade": "11"}


def _crear(Sesion, email, *, respuestas=None, nacimiento=None, rol=None):
    s = Sesion()
    try:
        u = _usuario(s, email, role=rol)
        u.name = email.split("@")[0].title()
        u.onboarding_answers = dict(respuestas or {})
        u.birthdate = nacimiento
        s.commit()
        return u.id
    finally:
        s.close()


def _h(c, email):
    r = c.post("/api/v1/auth/login", json={"email": email, "password": "testpass123"})
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


ACUDIENTE = {"pagador_tipo": "acudiente", "pagador_nombre": "Marta Gómez", "pagador_correo": "marta@familia.dev"}


@pytest.fixture()
def escenario(app_db):
    from app.db.models import UserRole

    app, Sesion = app_db
    ids = {
        # 11°, menor de edad.
        "sara": _crear(Sesion, "sara@pago.dev", respuestas=ONCE, nacimiento=date(2010, 3, 1)),
        # Profesional adulto.
        "pro": _crear(Sesion, "pro@pago.dev", respuestas={"life_stage": "working"}, nacimiento=date(1994, 1, 1)),
        "comercial": _crear(Sesion, "comercial@pago.dev", rol=UserRole.GH_COMMERCIAL),
    }
    return app, Sesion, ids


def _filas(Sesion, user_id):
    from app.db.models import UserPlan

    s = Sesion()
    try:
        return s.query(UserPlan).filter(UserPlan.user_id == user_id).all()
    finally:
        s.close()


def _pagar(c, h, plan="pago", *, ultimos4="4242", banco=None, metodo="tarjeta", pagador=ACUDIENTE):
    r = c.post("/api/v1/me/pagos", json={"plan": plan, "metodo": metodo, **pagador}, headers=h)
    assert r.status_code == 201, r.text
    cuerpo = {"ultimos4": ultimos4} if ultimos4 else {}
    if banco:
        cuerpo["banco"] = banco
    return r.json(), c.post(f"/api/v1/me/pagos/{r.json()['id']}/confirmar", json=cuerpo, headers=h)


# --- 1 · aprobado activa, rechazado no ------------------------------------------


def test_pago_aprobado_activa_el_plan_y_abre_los_permisos(escenario):
    app, Sesion, ids = escenario
    with TestClient(app) as c:
        h = _h(c, "sara@pago.dev")
        antes = c.get("/api/v1/me/permisos", headers=h).json()
        creado, r = _pagar(c, h, "pago")
        despues = c.get("/api/v1/me/permisos", headers=h).json()
    assert creado["estado"] == "pendiente" and creado["simulado"] is True
    assert r.status_code == 200, r.text
    pago = r.json()
    assert pago["estado"] == "aprobado"
    assert pago["es_renovacion"] is False
    assert pago["referencia"].startswith("SIM-")
    assert antes["plan"] == "gratis" and not antes["funciones"]["chat_hopper"]["permitido"]
    assert despues["plan"] == "pago" and despues["funciones"]["chat_hopper"]["permitido"]
    [fila] = _filas(Sesion, ids["sara"])
    assert fila.plan == "pago"
    assert fila.activado_por_id is None
    assert fila.metodo == f"pasarela simulada · {pago['referencia']}"
    # 12 meses para colegio.
    assert 360 <= (fila.hasta - fila.desde).days <= 366


def test_pago_rechazado_no_activa_nada(escenario):
    app, Sesion, ids = escenario
    with TestClient(app) as c:
        h = _h(c, "sara@pago.dev")
        _, tarjeta = _pagar(c, h, ultimos4="0002")
        _, pse = _pagar(c, h, metodo="pse", ultimos4=None, banco="banco_rechazo")
        permisos = c.get("/api/v1/me/permisos", headers=h).json()
    assert tarjeta.json()["estado"] == "rechazado" and "0002" in tarjeta.json()["motivo"]
    assert pse.json()["estado"] == "rechazado"
    assert permisos["plan"] == "gratis"
    assert _filas(Sesion, ids["sara"]) == []


def test_tras_un_rechazo_se_reintenta_con_un_pago_nuevo(escenario):
    app, _, _ = escenario
    with TestClient(app) as c:
        h = _h(c, "sara@pago.dev")
        malo, _ = _pagar(c, h, ultimos4="0002")
        # Confirmar otra vez el rechazado no lo vuelve aprobado.
        otra = c.post(f"/api/v1/me/pagos/{malo['id']}/confirmar", json={"ultimos4": "4242"}, headers=h)
        bueno, r = _pagar(c, h)
        lista = c.get("/api/v1/me/pagos", headers=h).json()
    assert otra.json()["estado"] == "rechazado"
    assert r.json()["estado"] == "aprobado" and bueno["referencia"] != malo["referencia"]
    assert [p["estado"] for p in lista] == ["aprobado", "rechazado"]


# --- 2 · idempotente --------------------------------------------------------------


def test_confirmar_dos_veces_no_duplica_el_plan(escenario):
    app, Sesion, ids = escenario
    with TestClient(app) as c:
        h = _h(c, "sara@pago.dev")
        creado, r1 = _pagar(c, h)
        r2 = c.post(f"/api/v1/me/pagos/{creado['id']}/confirmar", json={"ultimos4": "4242"}, headers=h)
    assert r1.json()["estado"] == r2.json()["estado"] == "aprobado"
    assert len(_filas(Sesion, ids["sara"])) == 1


# --- 3 · sin atajos ---------------------------------------------------------------


def test_crear_el_pago_no_activa_y_no_se_puede_mandar_el_estado(escenario):
    app, Sesion, ids = escenario
    with TestClient(app) as c:
        h = _h(c, "sara@pago.dev")
        r = c.post("/api/v1/me/pagos", json={"plan": "vip", "metodo": "tarjeta", "estado": "aprobado", **ACUDIENTE}, headers=h)
        assert r.status_code == 422
        r = c.post("/api/v1/me/pagos", json={"plan": "vip", "metodo": "tarjeta", **ACUDIENTE}, headers=h)
        assert r.status_code == 201
        assert c.get("/api/v1/me/plan", headers=h).json()["plan"] == "gratis"
        # Ni el panel de la agencia.
        assert c.post(f"/api/v1/admin/planes/{ids['sara']}", json={"plan": "vip"}, headers=h).status_code == 403
    assert _filas(Sesion, ids["sara"]) == []


def test_no_se_confirma_el_pago_de_otro(escenario):
    app, Sesion, ids = escenario
    with TestClient(app) as c:
        creado = c.post(
            "/api/v1/me/pagos", json={"plan": "pago", "metodo": "nequi", **ACUDIENTE}, headers=_h(c, "sara@pago.dev"),
        ).json()
        r = c.post(f"/api/v1/me/pagos/{creado['id']}/confirmar", json={"ultimos4": "1234"}, headers=_h(c, "pro@pago.dev"))
    assert r.status_code == 404
    assert _filas(Sesion, ids["sara"]) == [] and _filas(Sesion, ids["pro"]) == []


def test_con_una_pasarela_real_el_navegador_no_confirma(escenario, monkeypatch):
    """Si mañana hay proveedor real, la confirmación llega por webhook, no del front."""
    from app.services import pasarela as modulo
    from app.services.pasarela.simulada import PasarelaSimulada

    class Real(PasarelaSimulada):
        proveedor = "real"
        simulada = False
        confirma_el_cliente = False

    monkeypatch.setitem(modulo.PASARELAS, "real", Real)
    monkeypatch.setenv("PASARELA_PROVEEDOR", "real")
    app, Sesion, ids = escenario
    with TestClient(app) as c:
        h = _h(c, "sara@pago.dev")
        creado = c.post("/api/v1/me/pagos", json={"plan": "pago", "metodo": "tarjeta", **ACUDIENTE}, headers=h).json()
        r = c.post(f"/api/v1/me/pagos/{creado['id']}/confirmar", json={"ultimos4": "4242"}, headers=h)
    assert creado["simulado"] is False and creado["referencia"].startswith("MEN-")
    assert r.status_code == 409
    assert _filas(Sesion, ids["sara"]) == []


def test_el_interruptor_apaga_la_compra(escenario, monkeypatch):
    monkeypatch.setenv("PASARELA_PROVEEDOR", "ninguna")
    app, _, _ = escenario
    with TestClient(app) as c:
        h = _h(c, "sara@pago.dev")
        oferta = c.get("/api/v1/planes/oferta", headers=h).json()
        r = c.post("/api/v1/me/pagos", json={"plan": "pago", "metodo": "tarjeta", **ACUDIENTE}, headers=h)
    assert oferta["pagos_activos"] is False
    assert r.status_code == 503


def test_quien_no_es_estudiante_no_compra(escenario):
    app, _, _ = escenario
    with TestClient(app) as c:
        h = _h(c, "comercial@pago.dev")
        assert c.get("/api/v1/planes/oferta", headers=h).status_code == 403
        r = c.post("/api/v1/me/pagos", json={"plan": "pago", "metodo": "tarjeta", "pagador_tipo": "estudiante"}, headers=h)
        assert r.status_code == 403


# --- 4 · nunca la tarjeta completa ------------------------------------------------


def test_el_backend_nunca_recibe_el_numero_completo_de_la_tarjeta(escenario):
    app, Sesion, ids = escenario
    with TestClient(app) as c:
        h = _h(c, "sara@pago.dev")
        r = c.post(
            "/api/v1/me/pagos",
            json={"plan": "pago", "metodo": "tarjeta", "numero_tarjeta": "4242424242424242", **ACUDIENTE},
            headers=h,
        )
        assert r.status_code == 422
        creado = c.post("/api/v1/me/pagos", json={"plan": "pago", "metodo": "tarjeta", **ACUDIENTE}, headers=h).json()
        for cuerpo in ({"ultimos4": "4242424242424242"}, {"ultimos4": "4242", "numero": "4242424242424242"}, {"ultimos4": "42a2"}):
            r = c.post(f"/api/v1/me/pagos/{creado['id']}/confirmar", json=cuerpo, headers=h)
            assert r.status_code == 422, cuerpo
    from app.db.models import Pago

    s = Sesion()
    try:
        for p in s.query(Pago).all():
            assert "4242424242424242" not in repr({c.name: getattr(p, c.name) for c in Pago.__table__.columns})
            assert p.estado == "pendiente"
    finally:
        s.close()


# --- 5 · precios y lo que incluye, del backend -----------------------------------


def test_la_oferta_trae_los_precios_del_backend_y_lo_que_incluye_la_matriz(escenario, monkeypatch):
    from app.data import precios_planes

    monkeypatch.setitem(precios_planes.PRECIOS_PLANES, "pago", 123_456)
    app, _, _ = escenario
    with TestClient(app) as c:
        once = c.get("/api/v1/planes/oferta", headers=_h(c, "sara@pago.dev")).json()
        pro = c.get("/api/v1/planes/oferta", headers=_h(c, "pro@pago.dev")).json()
    pago, vip = once["planes"]
    assert (pago["plan"], pago["precio"], pago["moneda"]) == ("pago", 123_456, "COP")
    assert vip["precio"] == precios_planes.PRECIOS_PLANES["vip"]
    assert once["precio_provisional"] is True and once["simulado"] is True
    assert (pago["meses"], pro["planes"][0]["meses"]) == (12, 6)
    claves = [i["clave"] for i in pago["incluye"]]
    # 11° tiene kit de aplicación; el profesional no.
    assert "kit_aplicacion" in claves
    assert "kit_aplicacion" not in [i["clave"] for i in pro["planes"][0]["incluye"]]
    # Lo de VIP solo en VIP, marcado; el Profiler como "pronto".
    assert "sesion_1a1" not in claves
    vip_items = {i["clave"]: i for i in vip["incluye"]}
    assert vip_items["sesion_1a1"]["solo_vip"] and vip_items["profiler"]["pronto"]
    assert "iStrong" in pago["incluye"][0]["nombre"]
    assert once["requiere_acudiente"] is True and pro["requiere_acudiente"] is False


# --- 6 · quién paga, renovación y "ya lo tienes" ----------------------------------


def test_con_el_pago_de_prueba_un_menor_activa_su_plan_sin_datos(escenario):
    """JP, 2026-12-16 · mientras no se cobre nada, es un clic: ni tarjeta ni acudiente."""
    app, Sesion, ids = escenario
    with TestClient(app) as c:
        h = _h(c, "sara@pago.dev")
        creado = c.post("/api/v1/me/pagos", json={"plan": "vip", "metodo": "tarjeta", "pagador_tipo": "estudiante"}, headers=h)
        assert creado.status_code in (200, 201), creado.text
        r = c.post(f"/api/v1/me/pagos/{creado.json()['id']}/confirmar", json={}, headers=h)
    assert r.json()["estado"] == "aprobado" and r.json()["simulado"] is True
    assert len(_filas(Sesion, ids["sara"])) == 1


def test_con_una_pasarela_real_un_menor_no_paga_solo(escenario, monkeypatch):
    from app.services import pasarela as modulo
    from app.services.pasarela.simulada import PasarelaSimulada

    class Real(PasarelaSimulada):
        proveedor = "real"
        simulada = False

    monkeypatch.setitem(modulo.PASARELAS, "real", Real)
    monkeypatch.setenv("PASARELA_PROVEEDOR", "real")
    app, _, _ = escenario
    with TestClient(app) as c:
        h = _h(c, "sara@pago.dev")
        r = c.post("/api/v1/me/pagos", json={"plan": "pago", "metodo": "tarjeta", "pagador_tipo": "estudiante"}, headers=h)
        assert r.status_code == 422 and "acudiente" in r.json()["detail"]
        r = c.post("/api/v1/me/pagos", json={"plan": "pago", "metodo": "tarjeta", "pagador_tipo": "acudiente"}, headers=h)
        assert r.status_code == 422
        # El profesional adulto paga él mismo, con sus datos por defecto.
        creado, r = _pagar(c, _h(c, "pro@pago.dev"), pagador={"pagador_tipo": "estudiante"})
    assert creado["pagador_correo"] == "pro@pago.dev" and r.json()["estado"] == "aprobado"


def test_profesional_dura_seis_meses(escenario):
    app, Sesion, ids = escenario
    with TestClient(app) as c:
        _pagar(c, _h(c, "pro@pago.dev"), pagador={"pagador_tipo": "estudiante"})
    [fila] = _filas(Sesion, ids["pro"])
    assert 180 <= (fila.hasta - fila.desde).days <= 184


def test_con_vip_no_compra_pago_y_de_pago_sube_a_vip(escenario):
    app, Sesion, ids = escenario
    with TestClient(app) as c:
        h = _h(c, "sara@pago.dev")
        _pagar(c, h, "pago")
        oferta = c.get("/api/v1/planes/oferta", headers=h).json()
        assert oferta["planes"][0]["comprable"] is False  # ya tiene Pago, lejos de vencer
        _, r = _pagar(c, h, "vip")
        assert r.json()["estado"] == "aprobado"
        assert c.get("/api/v1/me/plan", headers=h).json()["plan"] == "vip"
        r = c.post("/api/v1/me/pagos", json={"plan": "pago", "metodo": "tarjeta", **ACUDIENTE}, headers=h)
    assert r.status_code == 409 and "VIP" in r.json()["detail"]


def test_renovar_arranca_cuando_vence_el_actual(escenario):
    app, Sesion, ids = escenario
    vence = datetime.utcnow() + timedelta(days=20)
    s = Sesion()
    try:
        from app.db.models import User

        _plan(s, s.get(User, ids["sara"]), "pago", datetime.utcnow() - timedelta(days=340), vence)
    finally:
        s.close()
    with TestClient(app) as c:
        h = _h(c, "sara@pago.dev")
        oferta = c.get("/api/v1/planes/oferta", headers=h).json()
        _, r = _pagar(c, h, "pago")
        # Ya renovado: la segunda renovación queda lejos y no se ofrece.
        otra = c.get("/api/v1/planes/oferta", headers=h).json()
    assert oferta["planes"][0]["es_renovacion"] is True
    assert r.json()["estado"] == "aprobado" and r.json()["es_renovacion"] is True
    nueva = max(_filas(Sesion, ids["sara"]), key=lambda f: f.creado_en)
    assert abs((nueva.desde - vence).total_seconds()) < 2
    assert otra["planes"][0]["comprable"] is False and "renovarlo desde" in otra["planes"][0]["motivo_no_comprable"]


def test_con_licencia_del_colegio_no_se_compra(escenario):
    from tests.test_planes_d1 import _colegio

    app, Sesion, ids = escenario
    s = Sesion()
    try:
        from app.db.models import User

        colegio = _colegio(s)
        s.get(User, ids["sara"]).school_id = colegio.id
        s.commit()
    finally:
        s.close()
    with TestClient(app) as c:
        h = _h(c, "sara@pago.dev")
        oferta = c.get("/api/v1/planes/oferta", headers=h).json()
        r = c.post("/api/v1/me/pagos", json={"plan": "pago", "metodo": "tarjeta", **ACUDIENTE}, headers=h)
    assert oferta["planes"][0]["comprable"] is False and "colegio" in oferta["planes"][0]["motivo_no_comprable"]
    # VIP sí: la licencia da Pago, no VIP.
    assert oferta["planes"][1]["comprable"] is True
    assert r.status_code == 409


# --- la agencia lo ve ---------------------------------------------------------------


def test_la_agencia_ve_que_el_plan_vino_de_un_pago_simulado(escenario):
    app, _, ids = escenario
    with TestClient(app) as c:
        _, r = _pagar(c, _h(c, "sara@pago.dev"))
        ref = r.json()["referencia"]
        h = _h(c, "comercial@pago.dev")
        detalle = c.get(f"/api/v1/admin/planes/{ids['sara']}", headers=h).json()
        pagos = c.get("/api/v1/admin/pagos?simulado=true", headers=h).json()
        assert c.get("/api/v1/admin/pagos", headers=_h(c, "sara@pago.dev")).status_code == 403
    [fila] = detalle["historial"]
    assert fila["activado_por"] == "el sistema"
    assert fila["pago_simulado"] is True and fila["pago_referencia"] == ref
    assert [p["referencia"] for p in pagos] == [ref]


def test_aprobar_queda_en_la_auditoria(escenario):
    from app.db.models import AuditLog

    app, Sesion, _ = escenario
    with TestClient(app) as c:
        _, r = _pagar(c, _h(c, "sara@pago.dev"))
    s = Sesion()
    try:
        [log] = s.query(AuditLog).filter(AuditLog.action == "plan.pagado").all()
        assert log.payload["referencia"] == r.json()["referencia"] and log.payload["simulado"] is True
    finally:
        s.close()
