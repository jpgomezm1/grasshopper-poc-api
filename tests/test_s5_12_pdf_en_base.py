"""S5-12 · Sprint 5 (2026-11-27) · el PDF del informe se guarda en la base y se sirve.

En producción `STORAGE_BACKEND=stub`: el PDF vivía solo en la memoria del
servidor y el enlace de descarga era `https://stub.local/…`. "Descargar PDF"
llevaba a una página de error y "Enviar por correo" no encontraba el archivo.
Decisión de JP: guardarlo en la base (solo el último de cada estudiante) y
servirlo desde `GET /v1/reports/{id}/pdf?t=<token firmado>`.

Base SQLite real; se reemplazan solo las recomendaciones y el render del PDF.
"""
from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.v1 import reports as ruta
from app.db.models import Base, Report
from app.services import report_service as rs

PDF = b"%PDF-1.4 informe de prueba"


@pytest.fixture
def db():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    s = sessionmaker(bind=engine)()
    yield s
    s.close()


@pytest.fixture
def sin_ia(monkeypatch):
    monkeypatch.setattr(rs, "generate_recommendations",
                        lambda db, u, **kw: ({}, [], SimpleNamespace(profile_hash="h1"), True))
    monkeypatch.setattr(rs, "_build_payload_for_user", lambda db, u, p, r: ({}, None))
    monkeypatch.setattr(rs, "render_report_pdf", lambda payload: PDF)


def _estudiante():
    return SimpleNamespace(id=uuid.uuid4(), email="a@b.com", name="Ana")


def test_generar_guarda_el_pdf_en_la_base_y_da_un_enlace_del_backend(db, sin_ia):
    report, enlace, _ = rs.generate_and_store_report(db, _estudiante())
    assert db.get(Report, report.id).pdf_bytes == PDF
    assert enlace.startswith(f"/v1/reports/{report.id}/pdf?t=")
    assert "stub.local" not in enlace


def test_solo_se_conserva_el_pdf_del_ultimo_informe(db, sin_ia):
    u = _estudiante()
    viejo, _, _ = rs.generate_and_store_report(db, u)
    nuevo, _, _ = rs.generate_and_store_report(db, u)
    db.expire_all()
    assert db.get(Report, viejo.id).pdf_bytes is None
    assert db.get(Report, nuevo.id).pdf_bytes == PDF


def test_la_ruta_entrega_el_pdf_con_un_token_valido(db, sin_ia):
    report, enlace, _ = rs.generate_and_store_report(db, _estudiante())
    token = enlace.split("t=", 1)[1]
    r = ruta.get_report_pdf(report.id, t=token, db=db)
    assert r.body == PDF
    assert r.media_type == "application/pdf"


def test_sin_token_o_con_el_de_otro_informe_no_entrega_nada(db, sin_ia):
    u = _estudiante()
    a, enlace_a, _ = rs.generate_and_store_report(db, u)
    b, _, _ = rs.generate_and_store_report(db, _estudiante())
    with pytest.raises(HTTPException) as e:
        ruta.get_report_pdf(a.id, t="", db=db)
    assert e.value.status_code == 403
    with pytest.raises(HTTPException):
        ruta.get_report_pdf(b.id, t=enlace_a.split("t=", 1)[1], db=db)


def test_enviar_por_correo_adjunta_el_pdf_de_la_base(db, sin_ia, monkeypatch):
    adjuntos = []

    def falso_envio(*, to, student_name, report_pdf_bytes, school_name=None):
        adjuntos.append(report_pdf_bytes)
        return SimpleNamespace(provider="falso", delivered=True, message_id="m1", reason=None)

    monkeypatch.setattr(rs, "send_report_email", falso_envio)
    u = _estudiante()
    monkeypatch.setattr(rs, "get_target_user", lambda db, rep: u)
    monkeypatch.setattr(rs, "_resolve_school", lambda db, user: None)
    report, _, _ = rs.generate_and_store_report(db, u)
    rs.send_report_via_email(db, report, SimpleNamespace(role="student"))
    assert adjuntos == [PDF]
