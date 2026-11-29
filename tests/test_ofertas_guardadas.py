"""Auditoría UI/UX 29-11 (ofertas O-3) · los favoritos se guardan de verdad.

El corazón de las tarjetas sólo cambiaba en pantalla; el endpoint existía pero
aceptaba cualquier texto y su lista devolvía ids sueltos que ninguna vista podía
pintar. Aquí se prueba el camino real (TestClient + SQLite), sin mocks:

* guardar valida que el programa exista y guarda su UUID (aunque llegue el slug);
* guardar dos veces no duplica;
* la lista trae la oferta entera, y `null` si el programa salió del catálogo;
* quitar borra también una fila vieja guardada por slug;
* cada quien ve sólo lo suyo, y sin plan no hay favoritos (la llave del router).
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

# El mismo SQLite en memoria y los mismos programas sembrados que el test del
# catálogo liviano · así los dos prueban contra el mismo contrato de `Oferta`.
from tests.test_b051_ofertas_slim import (  # noqa: F401
    _login,
    _seed_programs,
    _student,
    app_with_db,
)

EMAIL = "b051.student@grasshopper.dev"


def _cliente(app_with_db):
    app, SessionLocal = app_with_db
    _seed_programs(SessionLocal, n=3)
    _student(SessionLocal)
    client = TestClient(app)
    h = {"Authorization": f"Bearer {_login(client, EMAIL)}"}
    ofertas = client.get("/api/v1/ofertas?slim=true", headers=h).json()
    return client, h, ofertas, SessionLocal


def _otro_estudiante(SessionLocal, email):
    from app.api.v1.auth import get_password_hash
    from app.db.models import OnboardingStatus, User

    db = SessionLocal()
    try:
        db.add(User(email=email, hashed_password=get_password_hash("testpass123"),
                    name="Otro", onboarding_status=OnboardingStatus.NOT_STARTED))
        db.commit()
    finally:
        db.close()


def test_guardar_y_listar_trae_la_oferta(app_with_db):
    client, h, ofertas, _ = _cliente(app_with_db)
    o = ofertas[0]

    r = client.post("/api/v1/ofertas/saved", json={"oferta_id": o["id"]}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["ofertaId"] == o["id"]

    lista = client.get("/api/v1/ofertas/saved", headers=h).json()
    assert len(lista) == 1
    assert lista[0]["ofertaId"] == o["id"]
    assert lista[0]["oferta"]["id"] == o["id"]
    assert lista[0]["oferta"]["slug"] == o["slug"]


def test_guardar_dos_veces_no_duplica(app_with_db):
    client, h, ofertas, _ = _cliente(app_with_db)
    o = ofertas[0]
    a = client.post("/api/v1/ofertas/saved", json={"oferta_id": o["id"]}, headers=h).json()
    b = client.post("/api/v1/ofertas/saved", json={"oferta_id": o["id"]}, headers=h).json()
    assert a["id"] == b["id"]
    assert len(client.get("/api/v1/ofertas/saved", headers=h).json()) == 1


def test_guardar_por_slug_guarda_el_uuid(app_with_db):
    client, h, ofertas, _ = _cliente(app_with_db)
    o = ofertas[1]
    r = client.post("/api/v1/ofertas/saved", json={"oferta_id": o["slug"]}, headers=h)
    assert r.status_code == 200
    assert r.json()["ofertaId"] == o["id"]
    # Y quitarlo por UUID (lo único que conoce el front) lo quita de verdad.
    client.delete(f"/api/v1/ofertas/saved/{o['id']}", headers=h)
    assert client.get("/api/v1/ofertas/saved", headers=h).json() == []


def test_id_inexistente_da_404_y_no_crea_fila(app_with_db):
    client, h, _, _ = _cliente(app_with_db)
    r = client.post("/api/v1/ofertas/saved", json={"oferta_id": "no-existe"}, headers=h)
    assert r.status_code == 404
    r = client.post("/api/v1/ofertas/saved",
                    json={"oferta_id": "00000000-0000-0000-0000-000000000000"}, headers=h)
    assert r.status_code == 404
    assert client.get("/api/v1/ofertas/saved", headers=h).json() == []


def test_fila_vieja_por_slug_se_lista_y_se_quita_por_uuid(app_with_db):
    from app.db.models import SavedOferta, User

    client, h, ofertas, SessionLocal = _cliente(app_with_db)
    o = ofertas[2]
    db = SessionLocal()
    try:
        u = db.query(User).filter(User.email == EMAIL).one()
        db.add(SavedOferta(user_id=u.id, oferta_id=o["slug"]))
        db.commit()
    finally:
        db.close()

    lista = client.get("/api/v1/ofertas/saved", headers=h).json()
    assert lista[0]["oferta"]["id"] == o["id"]

    client.delete(f"/api/v1/ofertas/saved/{o['id']}", headers=h)
    assert client.get("/api/v1/ofertas/saved", headers=h).json() == []


def test_programa_retirado_sale_con_oferta_null(app_with_db):
    from app.db.models import Program

    client, h, ofertas, SessionLocal = _cliente(app_with_db)
    o = ofertas[0]
    client.post("/api/v1/ofertas/saved", json={"oferta_id": o["id"]}, headers=h)
    db = SessionLocal()
    try:
        db.query(Program).filter(Program.slug == o["slug"]).update({"active": False})
        db.commit()
    finally:
        db.close()

    lista = client.get("/api/v1/ofertas/saved", headers=h).json()
    assert len(lista) == 1
    assert lista[0]["oferta"] is None


def test_cada_quien_ve_lo_suyo(app_with_db):
    client, h, ofertas, SessionLocal = _cliente(app_with_db)
    client.post("/api/v1/ofertas/saved", json={"oferta_id": ofertas[0]["id"]}, headers=h)

    _otro_estudiante(SessionLocal, "otro.guardados@grasshopper.dev")
    h2 = {"Authorization": f"Bearer {_login(client, 'otro.guardados@grasshopper.dev')}"}
    assert client.get("/api/v1/ofertas/saved", headers=h2).json() == []
    # Y que el otro "quite" mi favorito no toca el mío.
    client.delete(f"/api/v1/ofertas/saved/{ofertas[0]['id']}", headers=h2)
    assert len(client.get("/api/v1/ofertas/saved", headers=h).json()) == 1


@pytest.mark.planes_reales
def test_sin_plan_no_hay_favoritos(app_with_db):
    """Los favoritos viven bajo la llave `programas` (pago), como el catálogo."""
    app, SessionLocal = app_with_db
    _student(SessionLocal)
    client = TestClient(app)
    h = {"Authorization": f"Bearer {_login(client, EMAIL)}"}
    assert client.get("/api/v1/ofertas/saved", headers=h).status_code == 402
