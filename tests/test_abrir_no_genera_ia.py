"""Abrir una pantalla nunca genera IA (auditoría UI/UX del 29-11-2026).

Los GET que el front llama al montar —la lectura completa, la lectura de cada
test, el estado del journey, el check-in de año— generaban con IA si no había
caché vigente (incluido el vencimiento de 24 h sin cambios). Ahora solo leen; la
generación la piden un evento (guardar un test) o un botón (los POST).

**La frontera simulada es el SDK de Anthropic** (`Messages.create`), no las
funciones de este repo: si cualquier camino llega al modelo, el contador lo ve.
Cada test comprueba los dos lados: el GET no llama, y el POST del botón sí.
"""
from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.v1 import recommendations as rec_module


@pytest.fixture()
def llamadas_al_sdk(monkeypatch):
    """Cuenta cada llamada que llega al SDK de Anthropic y la hace fallar."""
    import anthropic
    from anthropic.resources.messages import Messages
    from app.core import ai_client

    llamadas = []

    def _create(self, *a, **k):
        llamadas.append(k.get("model"))
        raise anthropic.APIConnectionError(request=None)  # type: ignore[arg-type]

    monkeypatch.setattr(Messages, "create", _create)
    monkeypatch.setattr(ai_client, "_client", None)
    monkeypatch.setattr(ai_client, "get_client", lambda: anthropic.Anthropic(api_key="sk-test", max_retries=0))
    return llamadas


@pytest.fixture()
def env(monkeypatch):
    engine = create_engine(
        "sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool,
    )
    SL = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    from app.db import database as dbmod
    monkeypatch.setattr(dbmod, "engine", engine)
    monkeypatch.setattr(dbmod, "SessionLocal", SL)
    monkeypatch.setattr(rec_module, "SessionLocal", SL)

    def _get_db():
        db = SL()
        try:
            yield db
        finally:
            db.close()

    from app.db.models import Base
    Base.metadata.create_all(bind=engine)
    from app.main import app
    app.dependency_overrides[dbmod.get_db] = _get_db
    from app.core.rate_limiter import limiter
    limiter.reset()
    rec_module._GENERATING.clear()
    rec_module._ACTUALIZANDO.clear()
    rec_module._FAILURES.clear()
    with TestClient(app) as client:
        yield client, SL
    app.dependency_overrides.clear()
    rec_module._GENERATING.clear()
    rec_module._ACTUALIZANDO.clear()
    rec_module._FAILURES.clear()


def _estudiante(client, SL, email, con_test=True):
    r = client.post("/api/v1/auth/register", json={
        "email": email, "password": "Test2026!", "name": "Abrir",
        "acepta_tratamiento_datos": True,
    })
    assert r.status_code in (200, 201), r.text
    H = {"Authorization": f"Bearer {r.json()['access_token']}"}
    from app.db.models import User, VocationalTestResult
    db = SL()
    u = db.query(User).filter(User.email == email).first()
    uid = u.id
    if con_test:
        db.add(VocationalTestResult(user_id=uid, test_id="holland",
                                    answers={"h-r-1": 5}, scores={"R": 80, "I": 60}))
        db.commit()
    db.close()
    return H, uid


def _lectura_guardada(SL, uid, *, mismo_hash=True, hace=timedelta(hours=30)):
    """Una lectura guardada · por defecto vencida por TIEMPO pero con los mismos insumos."""
    from app.db.models import ConsolidatedProfileCache, User
    from app.schemas.consolidated_profile import ConsolidatedProfile
    from app.data.ofertas import get_all_ofertas
    from app.services.consolidation_service import gather_user_inputs, hash_inputs

    db = SL()
    user = db.query(User).filter(User.id == uid).first()
    perfil = ConsolidatedProfile(
        summary_narrative="Te mueve entender cómo funcionan las cosas y explicarlas a otros con calma. " * 5,
        strengths=["Análisis", "Curiosidad", "Constancia"],
        interests=["datos", "ciencia", "tecnología"],
    )
    db.add(ConsolidatedProfileCache(
        user_id=uid,
        profile_hash=hash_inputs(gather_user_inputs(db, user)) if mismo_hash else "hash-viejo",
        profile_data=perfil.model_dump(mode="json"),
        # Modo demo (tabla programs vacía): ids del catálogo estático.
        recommendations_data=[{
            "program_id": get_all_ofertas()[0]["id"],
            "program_name": "Administración de empresas",
            "why_match": "Encaja con tu perfil analítico y con lo que te interesa.",
            "match_score": 80, "budget_fit": "match",
        }],
        generated_at=datetime.utcnow() - hace,
    ))
    db.commit()
    db.close()


# ---------------------------------------------------------------------------
# GET /recommendations/me · la lectura completa
# ---------------------------------------------------------------------------

def test_me_sin_lectura_responde_missing_sin_llamar_al_modelo(env, llamadas_al_sdk):
    client, SL = env
    H, _ = _estudiante(client, SL, "abrir.missing@example.com")

    r = client.get("/api/v1/recommendations/me", headers=H)

    assert r.status_code == 200, r.text
    assert r.json()["status"] == "missing"
    assert llamadas_al_sdk == []
    assert not rec_module._GENERATING  # tampoco dejó nada encolado


def test_me_vencida_solo_por_tiempo_sigue_lista_sin_llamar(env, llamadas_al_sdk):
    client, SL = env
    H, uid = _estudiante(client, SL, "abrir.ttl@example.com")
    _lectura_guardada(SL, uid, mismo_hash=True, hace=timedelta(hours=30))

    r = client.get("/api/v1/recommendations/me", headers=H)

    assert r.status_code == 200, r.text
    assert r.json()["status"] == "ready"
    assert r.json()["profile"]["summary_narrative"].startswith("Te mueve")
    assert llamadas_al_sdk == []


def test_me_con_insumos_nuevos_devuelve_lo_guardado_como_stale(env, llamadas_al_sdk):
    client, SL = env
    H, uid = _estudiante(client, SL, "abrir.stale@example.com")
    _lectura_guardada(SL, uid, mismo_hash=False, hace=timedelta(minutes=5))

    r = client.get("/api/v1/recommendations/me", headers=H)

    assert r.status_code == 200, r.text
    assert r.json()["status"] == "stale"
    assert r.json()["profile"] is not None
    assert llamadas_al_sdk == []


def test_el_boton_preparar_si_llega_al_modelo(env, llamadas_al_sdk):
    client, SL = env
    H, _ = _estudiante(client, SL, "abrir.boton@example.com")

    r = client.post("/api/v1/recommendations/generate", headers=H, json={})

    assert r.status_code == 200, r.text
    assert r.json()["status"] == "generating"
    # La generación corrió en segundo plano (TestClient la ejecuta) y llegó al SDK.
    assert len(llamadas_al_sdk) >= 1


# ---------------------------------------------------------------------------
# GET /vocational-tests/{id}/interpretation · la lectura de un test
# ---------------------------------------------------------------------------

def test_lectura_de_test_get_no_genera_y_el_post_si(env, llamadas_al_sdk):
    client, SL = env
    H, _ = _estudiante(client, SL, "abrir.test@example.com")

    r = client.get("/api/v1/vocational-tests/holland/interpretation", headers=H)
    assert r.status_code == 200, r.text
    assert r.json()["falta"] is True
    assert r.json()["available"] is False
    assert llamadas_al_sdk == []

    r = client.post("/api/v1/vocational-tests/holland/interpretation", headers=H)
    assert r.status_code == 200, r.text
    assert r.json()["generando"] is True
    assert len(llamadas_al_sdk) >= 1


def test_lectura_de_test_get_con_force_ya_no_regenera(env, llamadas_al_sdk):
    client, SL = env
    H, _ = _estudiante(client, SL, "abrir.force@example.com")

    r = client.get("/api/v1/vocational-tests/holland/interpretation?force=true", headers=H)

    assert r.status_code == 200
    assert llamadas_al_sdk == []


# ---------------------------------------------------------------------------
# Mi proceso · GET /sessions/{id} y el POST que retoma la sesión
# ---------------------------------------------------------------------------

def _en_paso(SL, session_id, paso, answers=None):
    from uuid import UUID
    from app.db.models import Session
    db = SL()
    s = db.query(Session).filter(Session.id == UUID(session_id)).first()
    s.current_step = paso
    s.answers = answers or {"whyHere": "Quiero estudiar afuera", "lifeStage": "school"}
    s.ai_content = {}
    db.commit()
    db.close()


@pytest.mark.parametrize("paso", ["synthesis", "empathy"])
def test_journey_abrir_un_paso_con_ia_no_genera_y_preparar_si(env, llamadas_al_sdk, paso):
    client, SL = env
    H, _ = _estudiante(client, SL, f"abrir.journey.{paso}@example.com")
    sid = client.post("/api/v1/sessions", headers=H).json()["session_id"]
    _en_paso(SL, sid, paso)

    r = client.get(f"/api/v1/sessions/{sid}", headers=H)
    assert r.status_code == 200, r.text
    assert r.json()["step_id"] == paso
    assert r.json()["contenido_pendiente"] is True
    # Retomar desde "Mi proceso" (POST /sessions) tampoco genera.
    r = client.post("/api/v1/sessions", headers=H)
    assert r.json()["contenido_pendiente"] is True
    assert llamadas_al_sdk == []

    r = client.post(f"/api/v1/sessions/{sid}/preparar", headers=H)
    assert r.status_code == 200, r.text
    assert len(llamadas_al_sdk) >= 1
    # Lo preparado (aunque sea la plantilla de respaldo) queda guardado.
    assert r.json()["contenido_pendiente"] is False


def test_journey_con_insumos_nuevos_sirve_lo_anterior_desactualizado(env, llamadas_al_sdk):
    client, SL = env
    H, _ = _estudiante(client, SL, "abrir.journey.viejo@example.com")
    sid = client.post("/api/v1/sessions", headers=H).json()["session_id"]
    _en_paso(SL, sid, "synthesis")
    from uuid import UUID
    from app.db.models import Session
    db = SL()
    s = db.query(Session).filter(Session.id == UUID(sid)).first()
    s.ai_content = {"synthesis": {"hash": "de-antes", "data": {"text": "Lo que vi antes.", "chips": []}}}
    db.commit()
    db.close()

    r = client.get(f"/api/v1/sessions/{sid}", headers=H)

    assert r.json()["synthesis_text"] == "Lo que vi antes."
    assert r.json()["contenido_desactualizado"] is True
    assert llamadas_al_sdk == []


# ---------------------------------------------------------------------------
# Los GET que redactaban en cada llamada ya no son GET
# ---------------------------------------------------------------------------

def test_brief_del_asesor_y_preview_de_outreach_ya_no_son_get(env, llamadas_al_sdk):
    client, SL = env
    H, _ = _estudiante(client, SL, "abrir.brief@example.com")
    sid = client.post("/api/v1/sessions", headers=H).json()["session_id"]

    assert client.get(f"/api/v1/advisor-leads/{sid}/brief", headers=H).status_code == 405
    assert client.get("/api/v1/outreach/preview", headers=H).status_code == 405
    assert llamadas_al_sdk == []


def test_mientras_se_actualiza_no_devuelve_la_lectura_vieja(env, llamadas_al_sdk):
    """QA #23 · al pulsar "Actualizar", la vieja volvía a salir hasta recargar."""
    import time

    client, SL = env
    H, uid = _estudiante(client, SL, "abrir.actualiza@example.com")
    _lectura_guardada(SL, uid, mismo_hash=True, hace=timedelta(hours=30))
    rec_module._GENERATING[str(uid)] = time.time()
    rec_module._ACTUALIZANDO[str(uid)] = time.time()

    r = client.get("/api/v1/recommendations/me", headers=H)

    assert r.status_code == 200, r.text
    assert r.json()["status"] == "generating"
    assert llamadas_al_sdk == []
