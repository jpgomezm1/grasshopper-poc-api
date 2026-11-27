"""El informe se genera en segundo plano · 2026-11-27.

Probándolo en producción, la primera generación de un estudiante tardó ~90 s
(perfil + recomendaciones con IA + render). Heroku corta a los 30 s (H12): el
estudiante veía un error aunque el informe se terminaba de generar por detrás.

Con `en_segundo_plano=true` la ruta responde 202 al instante y la generación
corre después, con su propia sesión de base.
"""
from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from fastapi import BackgroundTasks
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.v1 import reports as ruta
from app.db import database
from app.db.models import Base, Report, User, UserRole
from app.services import report_service as rs

PDF = b"%PDF-1.4 en segundo plano"


@pytest.fixture
def fabrica(monkeypatch):
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    Fabrica = sessionmaker(bind=engine)
    monkeypatch.setattr(database, "SessionLocal", Fabrica)
    monkeypatch.setattr(rs, "generate_recommendations",
                        lambda db, u, **kw: ({}, [], SimpleNamespace(profile_hash="h"), True))
    monkeypatch.setattr(rs, "_build_payload_for_user", lambda db, u, p, r: ({}, None))
    monkeypatch.setattr(rs, "render_report_pdf", lambda payload: PDF)
    return Fabrica


def _crear_estudiante(Fabrica) -> uuid.UUID:
    s = Fabrica()
    u = User(id=uuid.uuid4(), email=f"{uuid.uuid4().hex[:8]}@t.com", role=UserRole.STUDENT,
             hashed_password="x")
    s.add(u)
    s.commit()
    uid = u.id
    s.close()
    return uid


def test_la_ruta_responde_202_al_instante_y_deja_la_tarea(fabrica):
    tareas = BackgroundTasks()
    estudiante = SimpleNamespace(id=uuid.uuid4(), role=UserRole.STUDENT)
    r = ruta.post_generate(background=tareas, en_segundo_plano=True,
                           current_user=estudiante, db=None)
    assert r.status_code == 202
    assert b'"estado":"generando"' in r.body and b'"desde"' in r.body
    assert len(tareas.tasks) == 1


def test_la_tarea_genera_y_guarda_el_informe(fabrica):
    uid = _crear_estudiante(fabrica)
    rs.generar_en_segundo_plano(uid)
    s = fabrica()
    informe = s.query(Report).filter(Report.user_id == uid).one()
    assert informe.pdf_bytes == PDF


def test_si_falla_no_revienta_y_libera_el_candado(fabrica, monkeypatch):
    uid = _crear_estudiante(fabrica)

    def roto(payload):
        raise RuntimeError("render caído")

    monkeypatch.setattr(rs, "render_report_pdf", roto)
    rs.generar_en_segundo_plano(uid)  # no lanza
    assert str(uid) not in rs._EN_CURSO


def test_no_genera_dos_veces_a_la_vez_para_el_mismo_estudiante(fabrica):
    uid = _crear_estudiante(fabrica)
    rs._EN_CURSO.add(str(uid))
    try:
        rs.generar_en_segundo_plano(uid)
    finally:
        rs._EN_CURSO.discard(str(uid))
    s = fabrica()
    assert s.query(Report).filter(Report.user_id == uid).count() == 0


def test_sin_el_parametro_todo_sigue_igual_que_antes():
    # Las demás llamadas (y las pruebas existentes) no cambian.
    import inspect

    firma = inspect.signature(ruta.post_generate)
    assert firma.parameters["en_segundo_plano"].default is False
