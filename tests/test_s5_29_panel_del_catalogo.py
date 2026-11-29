"""S5-29 · el panel del catálogo filtra por continente, país, tipo y prioridad.

JP a Verónica (26-11 [01:08:39]): *"te voy a montar en la vista administración…
que tú los puedas filtrar por continente, por país, por tipo de programa"*. Ella
le dedica la próxima semana a editar el listado. Protege, contra el endpoint
real (TestClient + SQLite):

  1. El país junta las variantes de escritura ("USA" y "Estados Unidos").
  2. El continente sale del país, y "ASIA" / "International" tienen el suyo.
  3. El tipo es el visible de S5-25, no la columna `type` (que miente).
  4. La prioridad filtra por nivel y "sin" trae lo no priorizado.
  5. Cada fila trae tipo, país en español y continente para leerla sin adivinar.
  6. Las facetas cuentan, y `/facetas` no choca con `/{program_id}`.
  7. Quien no es super admin (orientador) no ve ni cuenta los inactivos. El
     estudiante ya no entra a este router (decisión de JP, 29-11).
"""
from __future__ import annotations

from fastapi.testclient import TestClient

from tests.test_programs_list_nullable_b042 import _login, _user, app_with_db  # noqa: F401


def _sembrar(SessionLocal):
    from app.db.models import Program

    filas = [
        # nombre, país como viene, type, raw.category, priority, activo
        ("Summer Discovery", "USA", "vacacional", "Summer School", None, True),
        ("Colorado State", "Estados Unidos", "pregrado", "Universidad", 10, True),
        ("Canadore College", "Canada", "curso_corto", "College", 6, True),
        ("University of Roehampton", "UK", "curso_corto", "University", 2, True),
        ("LTL language school", "ASIA", "vacacional", "Camps", None, True),
        ("Oxford House", "International", "curso_corto", "Instituto Idiomas", None, True),
        ("Cerrada", "Spain", "pregrado", "Universidad", None, False),
    ]
    db = SessionLocal()
    try:
        for i, (nombre, pais, tipo, clase, prio, activo) in enumerate(filas):
            db.add(Program(
                program_id=f"p{i}", name=nombre, slug=f"p-{i}", country=pais,
                institution=nombre, type=tipo, raw={"category": clase},
                priority=prio, currency="USD", alliance_type="estandar", active=activo,
            ))
        db.commit()
    finally:
        db.close()


def _cliente(app_with_db, rol="super_admin"):
    from app.db.models import UserRole

    app, SessionLocal = app_with_db
    _sembrar(SessionLocal)
    email = _user(SessionLocal, f"{rol}@x.com", UserRole(rol))
    client = TestClient(app)
    token = _login(client, email)
    return client, {"Authorization": f"Bearer {token}"}


def _nombres(r):
    assert r.status_code == 200, r.text
    return sorted(i["name"] for i in r.json()["items"])


def test_el_pais_junta_las_variantes(app_with_db):
    c, h = _cliente(app_with_db)
    assert _nombres(c.get("/api/v1/programs?pais=US", headers=h)) == ["Colorado State", "Summer Discovery"]


def test_continente(app_with_db):
    c, h = _cliente(app_with_db)
    assert _nombres(c.get("/api/v1/programs?continente=norteamerica", headers=h)) == [
        "Canadore College", "Colorado State", "Summer Discovery",
    ]
    assert _nombres(c.get("/api/v1/programs?continente=asia", headers=h)) == ["LTL language school"]
    assert _nombres(c.get("/api/v1/programs?continente=varios", headers=h)) == ["Oxford House"]


def test_el_tipo_es_el_visible_no_la_columna(app_with_db):
    c, h = _cliente(app_with_db)
    # Por `type` las dos serían "vacacional"; por tipo visible son campamentos.
    assert _nombres(c.get("/api/v1/programs?tipo=campamento", headers=h)) == [
        "LTL language school", "Summer Discovery",
    ]
    assert _nombres(c.get("/api/v1/programs?tipo=universidad", headers=h)) == ["University of Roehampton"]


def test_filtros_combinados_y_sin_resultados(app_with_db):
    c, h = _cliente(app_with_db)
    assert _nombres(c.get("/api/v1/programs?pais=US&tipo=pregrado", headers=h)) == ["Colorado State"]
    assert _nombres(c.get("/api/v1/programs?pais=NZ", headers=h)) == []


def test_prioridad(app_with_db):
    c, h = _cliente(app_with_db)
    assert _nombres(c.get("/api/v1/programs?prioridad=1", headers=h)) == ["Colorado State"]
    assert _nombres(c.get("/api/v1/programs?prioridad=3", headers=h)) == ["University of Roehampton"]
    assert "Summer Discovery" in _nombres(c.get("/api/v1/programs?prioridad=sin&active=true", headers=h))


def test_cada_fila_trae_lo_derivado(app_with_db):
    c, h = _cliente(app_with_db)
    item = c.get("/api/v1/programs?search=Summer", headers=h).json()["items"][0]
    assert item["tipo_label"] == "Campamento de verano"
    assert item["pais_nombre"] == "Estados Unidos"
    assert item["continente"] == "norteamerica"


def test_facetas(app_with_db):
    c, h = _cliente(app_with_db)
    r = c.get("/api/v1/programs/facetas", headers=h)
    assert r.status_code == 200, r.text
    f = r.json()
    paises = {p["iso"]: p["total"] for p in f["paises"]}
    assert paises["US"] == 2  # "USA" + "Estados Unidos"
    assert "ES" not in paises  # la inactiva no cuenta por defecto
    tipos = {t["id"]: t["total"] for t in f["tipos"]}
    assert tipos["campamento"] == 2
    assert f["prioridades"] == {"1": 1, "2": 1, "3": 1, "sin": 3}


def test_el_orientador_no_cuenta_inactivos(app_with_db):
    c, h = _cliente(app_with_db, rol="gh_advisor")
    r = c.get("/api/v1/programs/facetas?active=false", headers=h)
    assert r.status_code == 200, r.text
    assert "ES" not in {p["iso"] for p in r.json()["paises"]}


def test_el_estudiante_no_entra_a_las_facetas(app_with_db):
    c, h = _cliente(app_with_db, rol="student")
    assert c.get("/api/v1/programs/facetas", headers=h).status_code == 403


def test_el_patch_devuelve_la_fila_completa(app_with_db):
    """El panel reemplaza la fila con la respuesta del PATCH."""
    c, h = _cliente(app_with_db)
    item = c.get("/api/v1/programs?search=Summer", headers=h).json()["items"][0]
    r = c.patch(f"/api/v1/programs/{item['id']}", json={"active": False}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["active"] is False
    assert r.json()["tipo_label"] == "Campamento de verano"
    assert r.json()["pais_nombre"] == "Estados Unidos"
