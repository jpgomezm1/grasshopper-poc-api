"""Auditoría UI/UX 29-11 (colegio #5) · el colegio no entra a la administración de la agencia.

La psicóloga del colegio tenía "Catálogo" en su menú y abría `/admin/catalog`: el
panel interno de Mentoring con alianzas, prioridades comerciales, tier, revisión de
enlaces y "Exportar Excel". El backend se lo servía porque `/programs` solo pedía
super_admin para escribir. Protege, contra el endpoint real (TestClient + SQLite):

  1. Admin del colegio, psicóloga y acudiente reciben 403 en TODO `/programs`
     (listado, facetas, detalle, por slug, export, crear, editar, borrar, importar,
     subir imágenes), aunque el programa exista y esté activo.
  2. `/programs/{id}/roi` sigue abierto: es la tarjeta de la oferta del estudiante.
  3. El equipo de la agencia (super admin, orientador, comercial) sigue leyendo.
  4. Barrido: ningún GET de `/admin/*`, `/gh/*` ni `/programs` le responde 200 a un
     rol del colegio ni al estudiante, salvo los que son suyos a propósito (lista
     corta abajo). Si alguien agrega un endpoint de agencia sin guardia, este test
     lo encuentra.
  5. Decisión de JP (29-11): el estudiante tampoco entra a `/programs` (veía la
     alianza y la prioridad comercial de cada programa); solo a `/{id}/roi`.
"""
from __future__ import annotations

import re
import uuid

import pytest
from fastapi.testclient import TestClient

from tests.test_programs_list_nullable_b042 import _login, _user, app_with_db  # noqa: F401

ROLES_DEL_COLEGIO = ["school_admin", "psychologist", "parent"]
# Quien no es de la agencia: el colegio, el acudiente y el estudiante.
FUERA_DE_LA_AGENCIA = ROLES_DEL_COLEGIO + ["student"]


def _sembrar(SessionLocal) -> str:
    from app.db.models import Program

    db = SessionLocal()
    try:
        p = Program(
            program_id="p-colegio", name="Colorado State", slug="colorado-state",
            country="Estados Unidos", institution="Colorado State", type="pregrado",
            raw={"category": "Universidad"}, priority=10, currency="USD",
            alliance_type="estandar", active=True,
        )
        db.add(p)
        db.commit()
        return str(p.id)
    finally:
        db.close()


def _cliente(app_with_db, rol: str):
    from app.db.models import UserRole

    app, SessionLocal = app_with_db
    pid = _sembrar(SessionLocal)
    email = _user(SessionLocal, f"{rol}@x.com", UserRole(rol))
    client = TestClient(app)
    return client, {"Authorization": f"Bearer {_login(client, email)}"}, pid


@pytest.mark.parametrize("rol", FUERA_DE_LA_AGENCIA)
def test_el_colegio_no_lee_el_catalogo_de_la_agencia(app_with_db, rol):
    c, h, pid = _cliente(app_with_db, rol)
    for url in (
        "/api/v1/programs",
        "/api/v1/programs/facetas",
        f"/api/v1/programs/{pid}",
        "/api/v1/programs/by-slug/colorado-state",
        "/api/v1/programs/export.xlsx",
    ):
        r = c.get(url, headers=h)
        assert r.status_code == 403, (rol, url, r.status_code)


@pytest.mark.parametrize("rol", FUERA_DE_LA_AGENCIA)
def test_el_colegio_no_escribe_el_catalogo(app_with_db, rol):
    c, h, pid = _cliente(app_with_db, rol)
    assert c.patch(f"/api/v1/programs/{pid}", json={"priority": 1}, headers=h).status_code == 403
    assert c.delete(f"/api/v1/programs/{pid}", headers=h).status_code == 403
    # Con el cuerpo vacío: el 403 va en una dependencia y sale antes que el 422.
    assert c.post("/api/v1/programs", json={}, headers=h).status_code == 403
    assert c.post("/api/v1/programs/import?commit=false", headers=h).status_code == 403
    assert c.post(f"/api/v1/programs/{pid}/upload-image", headers=h).status_code == 403
    assert c.post(f"/api/v1/programs/{pid}/upload-logo", headers=h).status_code == 403


@pytest.mark.parametrize("rol", ROLES_DEL_COLEGIO + ["student"])
def test_la_tarjeta_de_retorno_sigue_abierta(app_with_db, rol):
    c, h, pid = _cliente(app_with_db, rol)
    r = c.get(f"/api/v1/programs/{pid}/roi", headers=h)
    assert r.status_code != 403, r.text


def test_el_estudiante_lee_su_tarjeta_de_retorno(app_with_db):
    """No basta con que no sea 403: el estudiante recibe el cálculo."""
    c, h, pid = _cliente(app_with_db, "student")
    r = c.get(f"/api/v1/programs/{pid}/roi", headers=h)
    assert r.status_code == 200, r.text
    assert "rating" in r.json()


def test_el_estudiante_no_ve_alianza_ni_prioridad(app_with_db):
    """El motivo de la decisión: la respuesta del listado traía `alliance_type`
    y `priority`. Ahora no hay respuesta que leer."""
    c, h, _pid = _cliente(app_with_db, "student")
    r = c.get("/api/v1/programs", headers=h)
    assert r.status_code == 403
    assert "alliance_type" not in r.text and "priority" not in r.text


@pytest.mark.parametrize("rol", ["super_admin", "gh_advisor", "gh_commercial"])
def test_la_agencia_sigue_leyendo(app_with_db, rol):
    c, h, pid = _cliente(app_with_db, rol)
    assert c.get("/api/v1/programs", headers=h).status_code == 200
    assert c.get("/api/v1/programs/facetas", headers=h).status_code == 200
    assert c.get(f"/api/v1/programs/{pid}", headers=h).status_code == 200


# Lo que sí es del colegio aunque viva bajo /admin o /gh: el "Mi día" de la
# psicóloga lee sus tareas de /admin/commercial/today y sus sesiones de
# /gh/sessions (panel clínico, filtrado por su alcance).
PROPIOS = {
    ("psychologist", "/api/v1/admin/commercial/today"),
    ("psychologist", "/api/v1/gh/sessions"),
    # Panel clínico, con el mismo alcance que /gh/sessions: solo sus estudiantes
    # y sus sesiones (tests/test_equipo_roles.py).
    ("psychologist", "/api/v1/gh/risk-flags"),
    ("psychologist", "/api/v1/gh/sessions-stats"),
}
# Parámetros obligatorios para que la ruta llegue a la guardia y no se quede en 422.
QUERY = {
    "/api/v1/admin/search": "?q=abc",
    "/api/v1/admin/stats/timeseries": "?metric=signups",
}
PREFIJOS = ("/api/v1/admin", "/api/v1/gh", "/api/v1/programs")


@pytest.mark.parametrize("rol", FUERA_DE_LA_AGENCIA)
def test_barrido_de_rutas_de_agencia(app_with_db, rol):
    app, _ = app_with_db
    c, h, _pid = _cliente(app_with_db, rol)
    abiertas = []
    for ruta in app.routes:
        path = getattr(ruta, "path", "")
        if not path.startswith(PREFIJOS) or "GET" not in getattr(ruta, "methods", set()):
            continue
        if path == "/api/v1/programs/{program_id}/roi" or (rol, path) in PROPIOS:
            continue
        # Un id que no existe: 404 es aceptable (no hay nada que mostrar), 200 no.
        url = re.sub(r"\{[^}]+\}", str(uuid.uuid4()), path) + QUERY.get(path, "")
        s = c.get(url, headers=h).status_code
        if s not in (401, 403, 404):
            abiertas.append(f"{s} {path}")
    assert not abiertas, f"{rol} entra a rutas de la agencia: {abiertas}"
