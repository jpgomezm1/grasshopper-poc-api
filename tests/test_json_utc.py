"""Las fechas-hora salen de la API con zona UTC (`...Z`).

El defecto: la base guarda `datetime.utcnow()` sin zona y la API lo devolvía
igual (`"2026-11-29T15:00:00"`). El navegador lee eso como hora local, y en
Colombia cada "Última actividad" salía cinco horas adelantada.

Se prueban los tres caminos por los que sale una fecha (modelo de Pydantic,
diccionario con `datetime`, diccionario con `.isoformat()`) y, sobre HTTP real
contra la app de verdad, `/auth/me` con un `created_at` sin zona leído de la
base. Si se quita `default_response_class` de `app/main.py`, ese test falla.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Optional

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.json_utc import UTCJSONResponse, marcar_utc

HORA = datetime(2026, 11, 29, 15, 0, 7)  # sin zona, como sale de la base


# ---------------------------------------------------------------------------
# marcar_utc · qué se toca y qué no

@pytest.mark.parametrize(
    "entra, sale",
    [
        ("2026-11-29T15:00:07", "2026-11-29T15:00:07Z"),
        ("2026-11-29T15:00:07.123456", "2026-11-29T15:00:07.123456Z"),
        ("2026-11-29T15:00", "2026-11-29T15:00Z"),
        # Ya trae zona: no se toca.
        ("2026-11-29T15:00:07Z", "2026-11-29T15:00:07Z"),
        ("2026-11-29T15:00:07+00:00", "2026-11-29T15:00:07+00:00"),
        ("2026-11-29T10:00:07-05:00", "2026-11-29T10:00:07-05:00"),
        # Fecha sin hora: es un día del calendario, no un instante.
        ("2026-11-29", "2026-11-29"),
        # Texto que menciona una fecha no es una fecha.
        ("Vence el 2026-11-29T15:00:07", "Vence el 2026-11-29T15:00:07"),
        ("2026-11-29T15:00:07 aprox", "2026-11-29T15:00:07 aprox"),
        ("hola", "hola"),
        ("", ""),
    ],
)
def test_marcar_utc_textos(entra, sale):
    assert marcar_utc(entra) == sale


def test_marcar_utc_recorre_anidados_y_respeta_llaves_y_otros_tipos():
    contenido = {
        "2026-11-29T15:00:07": "llave intacta",
        "lista": [{"en": "2026-11-29T15:00:07"}, 3, None, True, 1.5],
        "tupla": ("2026-11-29T15:00:07",),
    }
    assert marcar_utc(contenido) == {
        "2026-11-29T15:00:07": "llave intacta",
        "lista": [{"en": "2026-11-29T15:00:07Z"}, 3, None, True, 1.5],
        "tupla": ["2026-11-29T15:00:07Z"],
    }


# ---------------------------------------------------------------------------
# Los tres caminos de serialización, con la clase de respuesta

class _ConFecha(BaseModel):
    en: datetime
    opcional: Optional[datetime] = None
    dia: date


def _app_minima() -> TestClient:
    mini = FastAPI(default_response_class=UTCJSONResponse)

    @mini.get("/modelo", response_model=_ConFecha)
    def modelo():
        return _ConFecha(en=HORA, opcional=HORA + timedelta(hours=1), dia=HORA.date())

    @mini.get("/dict")
    def dict_con_datetime():
        return {"en": HORA, "consciente": HORA.replace(tzinfo=timezone.utc)}

    @mini.get("/isoformat")
    def dict_con_isoformat():
        return {"en": HORA.isoformat(), "items": [{"en": HORA.isoformat()}]}

    return TestClient(mini)


def test_modelo_pydantic_sale_con_zona_y_la_fecha_sin_hora_no_cambia():
    r = _app_minima().get("/modelo")
    assert r.json() == {
        "en": "2026-11-29T15:00:07Z",
        "opcional": "2026-11-29T16:00:07Z",
        "dia": "2026-11-29",
    }


def test_dict_con_datetime_sale_con_zona_y_el_consciente_no_se_duplica():
    r = _app_minima().get("/dict")
    assert r.json() == {
        "en": "2026-11-29T15:00:07Z",
        # Ya traía zona: queda como la escribe `isoformat()`, sin agregarle Z.
        "consciente": "2026-11-29T15:00:07+00:00",
    }


def test_dict_con_isoformat_a_mano_sale_con_zona():
    r = _app_minima().get("/isoformat")
    assert r.json() == {
        "en": "2026-11-29T15:00:07Z",
        "items": [{"en": "2026-11-29T15:00:07Z"}],
    }


def test_la_hora_con_z_es_la_misma_hora_utc():
    # Lo que de verdad importa: el texto con Z, leído con zona, es el mismo
    # instante UTC que guardó la base (no se corrió ni se convirtió nada).
    texto = marcar_utc(HORA.isoformat())
    leida = datetime.fromisoformat(texto.replace("Z", "+00:00"))
    assert leida == HORA.replace(tzinfo=timezone.utc)


# ---------------------------------------------------------------------------
# La app de verdad · sobre HTTP, con una fecha sin zona leída de la base

def test_todas_las_rutas_de_la_app_usan_la_respuesta_utc():
    from fastapi.routing import APIRoute

    from app.main import app

    rutas = [r for r in app.routes if isinstance(r, APIRoute)]
    assert rutas
    sin_utc = [r.path for r in rutas if r.response_class is not UTCJSONResponse
               and r.response_class.__name__ == "JSONResponse"]
    assert sin_utc == []


@pytest.fixture()
def app_with_db(monkeypatch):
    sqlite_url = "sqlite:///:memory:"
    engine = create_engine(
        sqlite_url,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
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


def test_auth_me_devuelve_created_at_de_la_base_con_zona_utc(app_with_db):
    app, SessionLocal = app_with_db
    from app.api.v1.auth import get_password_hash
    from app.db.models import OnboardingStatus, User, UserRole

    db = SessionLocal()
    try:
        u = User(
            email="zona@test.co",
            hashed_password=get_password_hash("testpass123"),
            name="Zona",
            role=UserRole.STUDENT,
            onboarding_status=OnboardingStatus.NOT_STARTED,
            created_at=HORA,
        )
        db.add(u)
        db.commit()
    finally:
        db.close()

    client = TestClient(app)
    r = client.post("/api/v1/auth/login", json={"email": "zona@test.co", "password": "testpass123"})
    assert r.status_code == 200, r.text
    me = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {r.json()['access_token']}"})
    assert me.status_code == 200, me.text
    assert me.json()["created_at"] == "2026-11-29T15:00:07Z"


# ---------------------------------------------------------------------------
# Textos que arma el backend (notificaciones, correos, motivos): hora de Colombia

def test_en_colombia_convierte_la_hora_guardada_en_utc():
    from app.core.hora_colombia import en_colombia

    # La sesión de las 10 a. m. de Colombia se guarda como las 15:00 UTC.
    assert en_colombia(datetime(2026, 12, 1, 15, 0)).strftime("%d/%m/%Y %H:%M") == "01/12/2026 10:00"
    # Cerca de la medianoche UTC la fecha es la del día anterior en Colombia.
    assert f"{en_colombia(datetime(2027, 11, 30, 2, 0)):%d/%m/%Y}" == "29/11/2027"
    # Una fecha con zona (lo que llega del front con `toISOString()`) también.
    assert en_colombia(datetime(2026, 12, 1, 15, 0, tzinfo=timezone.utc)).hour == 10
