"""Psicóloga del colegio (29-11) · consulta de programas y expediente imprimible.

1. `/v1/school/programas` · la vista de solo consulta para orientar:
   (a) entra la psicóloga y el admin del colegio; el estudiante y el acudiente no
   (b) ⭐ la respuesta NO trae nada comercial (alianza, prioridad, tier, revisión
       de enlaces, slug de la ficha) aunque la ficha sí lo tenga
   (c) ⭐ no llama a IA ni a embeddings · se prueba con la frontera envenenada
       (el SDK de Anthropic y el cliente de embeddings revientan si se tocan)
   (d) los filtros son SQL y cuentan sin su propia dimensión
   (e) lo "posiblemente cerrado" no aparece, igual que para el estudiante

2. `/v1/gh/students/{id}/dossier` · lo que lee la impresión del colegio
   (`/school/psy/students/:id/print`): la psicóloga de OTRO colegio recibe 403,
   igual que el admin del colegio, el estudiante y el acudiente.

SQLite in-memory + TestClient · mismo patrón que `test_counselor_sync_endpoint.py`.
"""
from __future__ import annotations

import re
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool


@pytest.fixture()
def app_with_db(monkeypatch):
    sqlite_url = "sqlite:///:memory:"
    engine = create_engine(
        sqlite_url, connect_args={"check_same_thread": False}, poolclass=StaticPool,
    )
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    monkeypatch.setenv("DATABASE_URL", sqlite_url)
    monkeypatch.setenv("BITRIX_WEBHOOK_URL", "")
    from app.db import database as dbmod
    monkeypatch.setattr(dbmod, "engine", engine)
    monkeypatch.setattr(dbmod, "SessionLocal", TestingSessionLocal)

    def _override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    from app.db.models import Base
    Base.metadata.create_all(bind=engine)

    from app.main import app
    app.dependency_overrides[dbmod.get_db] = _override_get_db

    from app.core.rate_limiter import limiter as gh_limiter
    gh_limiter.reset()

    yield app, TestingSessionLocal

    app.dependency_overrides.clear()
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


CLAVE = "testpass123"


def _colegio(S, nombre):
    from app.db.models import School

    db = S()
    try:
        s = School(name=nombre, slug=re.sub(r"[^a-z0-9]+", "-", nombre.lower()).strip("-"))
        db.add(s)
        db.commit()
        db.refresh(s)
        return s.id
    finally:
        db.close()


def _usuario(S, email, rol, *, school_id=None):
    from app.db.models import OnboardingStatus, User, UserRole
    from app.api.v1.auth import get_password_hash

    db = S()
    try:
        u = User(
            email=email, hashed_password=get_password_hash(CLAVE), name="Persona",
            role=getattr(UserRole, rol), onboarding_status=OnboardingStatus.NOT_STARTED,
            school_id=school_id,
        )
        db.add(u)
        db.commit()
        db.refresh(u)
        return u.id
    finally:
        db.close()


def _token(client, email):
    r = client.post("/api/v1/auth/login", json={"email": email, "password": CLAVE})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def _catalogo(S):
    """Una ficha con TODO lo comercial lleno y tres programas que cuelgan de ella."""
    from app.db.models import Program, ProgramaInvestigado

    db = S()
    try:
        ficha = Program(
            program_id="CA-TOR-001", name="Universidad de Toronto · ficha", slug="u-toronto-secreto",
            country="Canada", city="Toronto", institution="University of Toronto",
            type="pregrado", duration_months=48, cost_total=40000, currency="CAD",
            budget_tier="alto", alliance_type="premium_secreto", priority=950,
            language_requirement="IELTS 6.5", language_requirement_detail="TOEFL 100",
            academic_requirements=["Bachillerato completo", {"promedio": "4.0/5"}],
            active=True,
        )
        db.add(ficha)
        db.flush()
        ids = {}
        for clave, nombre, area, nivel, caidas in [
            ("psico", "Psychology BSc", "Ciencias Sociales", "bachelor", 0),
            ("vet", "Veterinary Medicine", "Salud y Medicina", "bachelor", None),
            ("cerrado", "Closed Program", "Ciencias Sociales", "bachelor", 2),
        ]:
            pi = ProgramaInvestigado(
                institucion="University of Toronto", nombre=nombre, pais="Canadá",
                ciudad="Toronto", nivel=nivel, area=area, duracion="4 años",
                url_fuente=f"https://utoronto.ca/{clave}", activo=True,
                program_id=ficha.id, confianza="publicado", enlace_caidas_seguidas=caidas,
                enlace_estado="vivo",
            )
            db.add(pi)
            db.flush()
            ids[clave] = str(pi.id)
        otro = ProgramaInvestigado(
            institucion="Universidad de Madrid", nombre="Psicología", pais="España",
            ciudad="Madrid", nivel="pregrado", area="Ciencias Sociales", activo=True,
        )
        db.add(otro)
        db.commit()
        ids["madrid"] = str(otro.id)
        return ids
    finally:
        db.close()


@pytest.fixture()
def frontera_envenenada(monkeypatch):
    """Si algo toca el SDK de Anthropic o el proveedor de embeddings, el test cae."""
    from app.core import ai_client
    from app.services import embeddings

    def _boom(*a, **k):
        raise AssertionError("la consulta de programas del colegio no debe llamar a IA")

    monkeypatch.setattr(ai_client, "get_client", _boom)
    monkeypatch.setattr(embeddings, "_cliente", _boom)


_PROHIBIDOS = {
    "alliance_type", "priority", "prioridad", "budget_tier", "revision", "slug",
    "oferta_slug", "enlace_estado", "enlace_caidas_seguidas", "enlace_revisado_en",
}


def _claves(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield k
            yield from _claves(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _claves(v)


# ---------------------------------------------------------------------------
# 1. Programas
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("rol", ["STUDENT", "PARENT", "GH_COMMERCIAL"])
def test_programas_niega_a_quien_no_es_del_colegio(app_with_db, rol):
    app, S = app_with_db
    colegio = _colegio(S, "Cumbres")
    _usuario(S, "x@x.com", rol, school_id=colegio if rol != "GH_COMMERCIAL" else None)
    client = TestClient(app)
    h = _token(client, "x@x.com")
    assert client.get("/api/v1/school/programas", headers=h).status_code == 403
    assert client.get(f"/api/v1/school/programas/{uuid.uuid4()}", headers=h).status_code == 403


def test_programas_sin_token(app_with_db):
    app, _ = app_with_db
    assert TestClient(app).get("/api/v1/school/programas").status_code in (401, 403)


@pytest.mark.parametrize("rol", ["PSYCHOLOGIST", "SCHOOL_ADMIN"])
def test_lista_y_ficha_sin_nada_comercial_ni_ia(app_with_db, frontera_envenenada, rol):
    app, S = app_with_db
    colegio = _colegio(S, "Cumbres")
    ids = _catalogo(S)
    _usuario(S, "equipo@x.com", rol, school_id=colegio)
    client = TestClient(app)
    h = _token(client, "equipo@x.com")

    r = client.get("/api/v1/school/programas", headers=h)
    assert r.status_code == 200, r.text
    lista = r.json()
    # El "posiblemente cerrado" no aparece (igual que para el estudiante).
    nombres = {p["nombre"] for p in lista["programas"]}
    assert nombres == {"Psychology BSc", "Veterinary Medicine", "Psicología"}
    assert lista["total"] == 3
    assert not (_PROHIBIDOS & set(_claves(lista)))

    d = client.get(f"/api/v1/school/programas/{ids['psico']}", headers=h)
    assert d.status_code == 200, d.text
    ficha = d.json()
    assert not (_PROHIBIDOS & set(_claves(ficha)))
    # Ninguno de los valores comerciales viaja, ni siquiera dentro de otro campo.
    # Sin los UUID: son al azar y de vez en cuando uno trae "950" adentro, y la prueba fallaba sola.
    texto = re.sub(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", "", d.text)
    for secreto in ("premium_secreto", "u-toronto-secreto", "950", "alto"):
        assert secreto not in texto
    # Lo público sí: enlace oficial, idioma, requisitos y costo estimado.
    assert ficha["url_fuente"] == "https://utoronto.ca/psico"
    datos = ficha["institucion_datos"]
    assert datos["idioma"] == "IELTS 6.5 · TOEFL 100"
    assert datos["requisitos"] == ["Bachillerato completo", "promedio: 4.0/5"]
    assert datos["costo_estimado"]["matricula"]["moneda"] == "CAD"
    assert [o["nombre"] for o in ficha["otros_de_la_institucion"]] == ["Veterinary Medicine"]


def test_filtros_sql_y_conteos_sin_su_propia_dimension(app_with_db, frontera_envenenada):
    app, S = app_with_db
    colegio = _colegio(S, "Cumbres")
    _catalogo(S)
    _usuario(S, "psi@x.com", "PSYCHOLOGIST", school_id=colegio)
    client = TestClient(app)
    h = _token(client, "psi@x.com")

    r = client.get("/api/v1/school/programas", params={"pais": "Canadá"}, headers=h).json()
    assert r["total"] == 2
    # La lista de países se cuenta sin el país elegido: España sigue ofrecida.
    assert {o["valor"]: o["programas"] for o in r["filtros"]["pais"]} == {"Canadá": 2, "España": 1}
    assert {o["valor"] for o in r["filtros"]["area"]} == {"Ciencias Sociales", "Salud y Medicina"}

    r = client.get("/api/v1/school/programas", params={"area": "Ciencias Sociales"}, headers=h).json()
    assert {p["nombre"] for p in r["programas"]} == {"Psychology BSc", "Psicología"}

    r = client.get("/api/v1/school/programas", params={"q": "veterin"}, headers=h).json()
    assert [p["nombre"] for p in r["programas"]] == ["Veterinary Medicine"]

    r = client.get("/api/v1/school/programas", params={"nivel": "pregrado"}, headers=h).json()
    assert [p["nombre"] for p in r["programas"]] == ["Psicología"]


def test_ficha_cerrada_o_inexistente_da_404(app_with_db):
    app, S = app_with_db
    colegio = _colegio(S, "Cumbres")
    ids = _catalogo(S)
    _usuario(S, "psi@x.com", "PSYCHOLOGIST", school_id=colegio)
    client = TestClient(app)
    h = _token(client, "psi@x.com")
    assert client.get(f"/api/v1/school/programas/{ids['cerrado']}", headers=h).status_code == 404
    assert client.get("/api/v1/school/programas/no-es-uuid", headers=h).status_code == 404


# ---------------------------------------------------------------------------
# 2. El expediente que imprime el colegio
# ---------------------------------------------------------------------------


def test_impresion_del_expediente_solo_para_la_psicologa_de_su_colegio(app_with_db):
    app, S = app_with_db
    cumbres = _colegio(S, "Cumbres")
    otro = _colegio(S, "Otro Colegio")
    alumno = _usuario(S, "alumno@x.com", "STUDENT", school_id=cumbres)
    _usuario(S, "psi@x.com", "PSYCHOLOGIST", school_id=cumbres)
    _usuario(S, "psi.otra@x.com", "PSYCHOLOGIST", school_id=otro)
    _usuario(S, "admin@x.com", "SCHOOL_ADMIN", school_id=cumbres)
    _usuario(S, "papa@x.com", "PARENT", school_id=cumbres)
    client = TestClient(app)
    url = f"/api/v1/gh/students/{alumno}/dossier"

    propia = client.get(url, headers=_token(client, "psi@x.com"))
    assert propia.status_code == 200, propia.text
    assert propia.json()["demographics"]["email"] == "alumno@x.com"

    for quien in ("psi.otra@x.com", "admin@x.com", "papa@x.com", "alumno@x.com"):
        assert client.get(url, headers=_token(client, quien)).status_code == 403, quien
