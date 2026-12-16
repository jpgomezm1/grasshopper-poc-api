"""El avance de un estudiante es UNA cifra en toda la app (29-11-2026).

La auditoría del 29-11 vio al mismo estudiante en 20 % (colegio), 30 %
(acudiente), 17 % (su Journey) y 10 % (el resumen). Aquí se arma UN estudiante
y se le pide el avance por cada puerta: el dashboard del estudiante (de ahí
lo leen /journey, el inicio, el resumen y el PDF), la lista, el detalle y el
CSV del colegio, el tablero del acudiente y el CRM. Tienen que decir lo mismo.

Para probarlo al revés: devolver cualquiera de esos endpoints a su fórmula
vieja (p. ej. `pct += 30.0` en `list_children_for_parent`) rompe
`test_las_cuatro_puertas_dicen_lo_mismo`.
"""
from __future__ import annotations

import csv
import io
from datetime import datetime, timedelta
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool


@pytest.fixture()
def app_with_db(monkeypatch):
    sqlite_url = "sqlite:///:memory:"
    engine = create_engine(
        sqlite_url, connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    monkeypatch.setenv("DATABASE_URL", sqlite_url)
    from app.db import database as dbmod

    monkeypatch.setattr(dbmod, "engine", engine)
    monkeypatch.setattr(dbmod, "SessionLocal", SessionLocal)

    def _get_db():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    from app.db.models import Base

    Base.metadata.create_all(bind=engine)
    from app.main import app

    app.dependency_overrides[dbmod.get_db] = _get_db
    from app.services import school_panel_service as sps

    sps._DASHBOARD_CACHE.clear()
    sps._REPORTS_CACHE.clear()
    from app.core.rate_limiter import limiter

    limiter.reset()
    yield app, SessionLocal
    app.dependency_overrides.clear()
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


def _token(user) -> str:
    from app.api.v1.auth import create_access_token

    return create_access_token({"sub": str(user.id)})


def _H(user) -> dict:
    return {"Authorization": f"Bearer {_token(user)}"}


def _sembrar(SessionLocal, *, grado="11", tests=("mbti",), ingles=False, rutas=0):
    """Colegio + admin + estudiante de 11° + acudiente. Devuelve los tres usuarios."""
    from app.api.v1.auth import get_password_hash
    from app.db.models import (
        License,
        OnboardingStatus,
        ParentRelationship,
        Route,
        RouteStatus,
        School,
        Session as JourneySession,
        User,
        UserRole,
        VocationalTestResult,
    )

    db = SessionLocal()
    school = School(name="Colegio Avance", slug="colegio-avance")
    db.add(school)
    db.flush()
    db.add(
        License(
            school_id=school.id,
            tier="pro",
            seats=50,
            expires_at=datetime.utcnow() + timedelta(days=365),
        )
    )
    pw = get_password_hash("clave-de-prueba-123")
    admin = User(
        email="rector@avance.test", hashed_password=pw, name="Rector",
        role=UserRole.SCHOOL_ADMIN, school_id=school.id,
        onboarding_status=OnboardingStatus.COMPLETED,
    )
    est = User(
        email="estudiante@avance.test", hashed_password=pw, name="Estudiante",
        role=UserRole.STUDENT, school_id=school.id,
        onboarding_status=OnboardingStatus.COMPLETED,
        onboarding_answers={"life_stage": "high_school", "grade": grado},
        english_test_completed=ingles,
    )
    papa = User(
        email="papa@avance.test", hashed_password=pw, name="Acudiente",
        role=UserRole.PARENT, onboarding_status=OnboardingStatus.COMPLETED,
    )
    db.add_all([admin, est, papa])
    db.flush()
    db.add(ParentRelationship(parent_user_id=papa.id, student_user_id=est.id,
                              relationship_type="madre", is_active=True))
    for t in tests:
        db.add(VocationalTestResult(user_id=est.id, test_id=t, scores={}, answers={}))
    if rutas:
        sess = JourneySession(user_id=est.id)
        db.add(sess)
        db.flush()
        for i in range(rutas):
            db.add(Route(session_id=sess.id, key=f"ruta_{i}", name=f"Ruta {i}", why="x", what_it_looks_like="x", next_step="x",
                         is_generic=False,
                         status=RouteStatus.ACTIVE))
    db.commit()
    for u in (admin, est, papa):
        db.refresh(u)
    db.expunge_all()
    db.close()
    return admin, est, papa


def _cifras(client, SessionLocal, admin, est, papa) -> dict:
    """El avance del mismo estudiante, pedido por cada puerta."""
    out = {}

    r = client.get("/api/v1/me/dashboard", headers=_H(est))
    assert r.status_code == 200, r.text
    out["estudiante"] = r.json()["avance"]["porcentaje"]

    r = client.get("/api/v1/school/me/students", headers=_H(admin))
    assert r.status_code == 200, r.text
    fila = next(i for i in r.json()["items"] if i["id"] == str(est.id))
    out["colegio_lista"] = fila["completion_pct"]

    r = client.get(f"/api/v1/school/me/students/{est.id}", headers=_H(admin))
    assert r.status_code == 200, r.text
    out["colegio_detalle"] = r.json()["completion_pct"]
    out["_pasos_colegio"] = r.json()["avance_pasos"]

    r = client.get("/api/v1/school/me/students/export.csv", headers=_H(admin))
    assert r.status_code == 200, r.text
    filas = list(csv.DictReader(io.StringIO(r.text.lstrip("\ufeff"))))
    out["colegio_csv"] = int(next(f for f in filas if f["Correo"] == est.email)["Avance (%)"])

    r = client.get("/api/v1/parent/me", headers=_H(papa))
    assert r.status_code == 200, r.text
    out["acudiente"] = r.json()["children"][0]["progress_pct"]

    # CRM · el mismo cálculo que usa el detalle del lead (journey_progress 0..1).
    from app.db.models import User
    from app.services import crm_service

    db = SessionLocal()
    try:
        u = db.query(User).filter(User.id == est.id).one()
        out["crm"] = round(crm_service._get_journey_snapshot(db, u).journey_progress * 100)
    finally:
        db.close()
    return out


def _sin_privadas(d: dict) -> dict:
    return {k: v for k, v in d.items() if not k.startswith("_")}


@pytest.mark.parametrize(
    "kwargs, esperado",
    [
        # 11°: onboarding + iStrong/MBTI/Big Five + inglés + rutas = 6 pasos.
        (dict(tests=(), ingles=False, rutas=0), 14),          # solo onboarding · 1/7 (Motivadores se pide al empezar)
        (dict(tests=("mbti",), ingles=False, rutas=0), 33),    # 2/6
        (dict(tests=("mbti", "istrong"), ingles=True, rutas=1), 83),  # 5/6
        (dict(tests=("mbti", "istrong", "bigfive"), ingles=True, rutas=2), 100),
    ],
)
def test_las_cuatro_puertas_dicen_lo_mismo(app_with_db, kwargs, esperado):
    app, SessionLocal = app_with_db
    admin, est, papa = _sembrar(SessionLocal, **kwargs)
    client = TestClient(app)
    cifras = _sin_privadas(_cifras(client, SessionLocal, admin, est, papa))
    assert set(cifras.values()) == {esperado}, cifras


def test_el_colegio_ve_de_donde_sale_el_numero(app_with_db):
    app, SessionLocal = app_with_db
    admin, est, papa = _sembrar(SessionLocal, tests=("mbti",))
    client = TestClient(app)
    pasos = _cifras(client, SessionLocal, admin, est, papa)["_pasos_colegio"]
    assert [p["id"] for p in pasos] == [
        "onboarding", "test:istrong", "test:mbti", "test:bigfive", "ingles", "rutas",
    ]
    assert [p["hecho"] for p in pasos] == [True, False, True, False, False, False]


def test_noveno_no_cuenta_el_ingles(app_with_db):
    """A 9° el inglés no le toca (matriz de permisos): no puede ser un paso pendiente."""
    app, SessionLocal = app_with_db
    admin, est, papa = _sembrar(SessionLocal, grado="9", tests=("vark",))
    client = TestClient(app)
    cifras = _cifras(client, SessionLocal, admin, est, papa)
    ids = [p["id"] for p in cifras["_pasos_colegio"]]
    assert "ingles" not in ids
    # onboarding + vark de 5 pasos (onboarding, vark, motivadores, holland, rutas)
    assert set(_sin_privadas(cifras).values()) == {40}


def test_redondeo_igual_que_el_front():
    """`Math.round` redondea 62,5 a 63; `round()` de Python daría 62."""
    from app.services.avance_service import _redondear

    assert _redondear(5, 8) == 63
    assert _redondear(1, 6) == 17
    assert _redondear(0, 6) == 0
    assert _redondear(0, 0) == 0
