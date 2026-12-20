"""Fichas verificadas (`/v1/asesoria/fichas`, migración 092 · 2026-12-19).

Protege, contra el endpoint real (TestClient + SQLite):

  1. Escribir está apagado sin `FICHAS_SERVICE_TOKEN` (503) y el token del MCP NO
     escribe (401): si el de Vercel se filtra, no cambia lo que se dice a una familia.
  2. El token de escritura sí lee el catálogo (la app de leads usa uno solo).
  3. Una ficha sin fuentes, o con una fuente que no es http(s), se rechaza.
  4. La ficha guardada sale en el detalle del programa, con `vigente`, y un PUT
     nuevo la reemplaza entera (no mezcla requisitos de dos fechas).
  5. La vigencia tiene tope: pedir 5 años da uno.
  6. La visa se cruza con el país del programa sin tildes ("Canada" ↔ "Canadá").
  7. Un índice de fuente fuera de rango baja a -1 en vez de tumbar la ficha.
"""
from __future__ import annotations

import uuid
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from tests.test_programs_list_nullable_b042 import app_with_db  # noqa: F401

MCP = "token-mcp"
ESCRIBE = "token-fichas"
FUENTE = {"titulo": "Admisiones", "url": "https://alfa.edu/admisiones"}


@pytest.fixture
def tokens(monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "mcp_service_token", MCP)
    monkeypatch.setattr(get_settings(), "fichas_service_token", ESCRIBE)
    return {"mcp": {"X-Service-Token": MCP}, "escribe": {"X-Service-Token": ESCRIBE}}


def _programa(SessionLocal) -> str:
    from app.db.models import ProgramaInvestigado

    db = SessionLocal()
    try:
        pid = uuid.uuid4()
        db.add(ProgramaInvestigado(
            id=pid, nombre="Data Science MSc", institucion="Universidad Alfa", pais="Canadá",
            ciudad="Vancouver", nivel="master", area="Datos", url_fuente="https://alfa.edu/ds",
            confianza="publicado", activo=True,
        ))
        db.commit()
        return str(pid)
    finally:
        db.close()


def _ficha(**extra):
    base = {
        "resumen": "Maestría de 10 meses.",
        "idioma": "IELTS 7.0 sin banda menor a 6.5",
        "requisitos": [{"tipo": "admision", "nombre": "Título de pregrado", "detalle": "Con promedio B+",
                        "obligatorio": True, "fuente": 0}],
        "fechas": [{"que": "Cierre de aplicación", "cuando": "2027-02-01", "fuente": 0}],
        "costos": [{"concepto": "Matrícula", "valor": "CAD 52.000 total", "fuente": 0}],
        "advertencias": ["La fecha de 2028 no está publicada."],
        "fuentes": [FUENTE],
    }
    base.update(extra)
    return base


def test_escribir_apagado_sin_variable(app_with_db, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "fichas_service_token", "")
    app, SessionLocal = app_with_db
    pid = _programa(SessionLocal)
    r = TestClient(app).put(f"/api/v1/asesoria/fichas/programas/{pid}", json=_ficha(),
                            headers={"X-Service-Token": "x"})
    assert r.status_code == 503


def test_el_token_del_mcp_no_escribe(app_with_db, tokens):
    app, SessionLocal = app_with_db
    pid = _programa(SessionLocal)
    r = TestClient(app).put(f"/api/v1/asesoria/fichas/programas/{pid}", json=_ficha(),
                            headers=tokens["mcp"])
    assert r.status_code == 401


def test_quien_escribe_tambien_lee(app_with_db, tokens):
    app, SessionLocal = app_with_db
    pid = _programa(SessionLocal)
    r = TestClient(app).get(f"/api/v1/asesoria/programas/{pid}", headers=tokens["escribe"])
    assert r.status_code == 200, r.text
    assert r.json()["ficha"] is None


@pytest.mark.parametrize("fuentes", [[], [{"titulo": "x", "url": "javascript:alert(1)"}]])
def test_sin_fuentes_validas_no_se_guarda(app_with_db, tokens, fuentes):
    app, SessionLocal = app_with_db
    pid = _programa(SessionLocal)
    r = TestClient(app).put(f"/api/v1/asesoria/fichas/programas/{pid}",
                            json=_ficha(fuentes=fuentes), headers=tokens["escribe"])
    assert r.status_code == 422


def test_ficha_sale_en_el_detalle_y_se_reemplaza(app_with_db, tokens):
    app, SessionLocal = app_with_db
    c = TestClient(app)
    pid = _programa(SessionLocal)
    r = c.put(f"/api/v1/asesoria/fichas/programas/{pid}", json=_ficha(), headers=tokens["escribe"])
    assert r.status_code == 200, r.text

    ficha = c.get(f"/api/v1/asesoria/programas/{pid}", headers=tokens["mcp"]).json()["ficha"]
    assert ficha["vigente"] is True
    assert ficha["idioma"].startswith("IELTS 7.0")
    assert ficha["costos"][0]["valor"] == "CAD 52.000 total"
    assert ficha["requisitos"][0]["nombre"] == "Título de pregrado"

    nueva = _ficha(requisitos=[{"nombre": "Carta de motivación", "fuente": 0}], costos=[])
    assert c.put(f"/api/v1/asesoria/fichas/programas/{pid}", json=nueva,
                 headers=tokens["escribe"]).status_code == 200
    ficha = c.get(f"/api/v1/asesoria/programas/{pid}", headers=tokens["mcp"]).json()["ficha"]
    assert [q["nombre"] for q in ficha["requisitos"]] == ["Carta de motivación"]
    assert ficha["costos"] == []


def test_vigencia_con_tope_y_vencida(app_with_db, tokens):
    app, SessionLocal = app_with_db
    c = TestClient(app)
    pid = _programa(SessionLocal)
    hace_dos_anios = "2024-12-01T00:00:00"
    r = c.put(f"/api/v1/asesoria/fichas/programas/{pid}",
              json=_ficha(verificado_en=hace_dos_anios, vigencia_dias=365),
              headers=tokens["escribe"])
    assert r.status_code == 200, r.text
    from app.services.fichas import sin_zona

    # La API serializa las fechas con zona (UTC); la base las guarda sin ella.
    hasta = sin_zona(datetime.fromisoformat(r.json()["vigente_hasta"].replace("Z", "+00:00")))
    assert (hasta - datetime.fromisoformat(hace_dos_anios)).days == 365
    ficha = c.get(f"/api/v1/asesoria/programas/{pid}", headers=tokens["mcp"]).json()["ficha"]
    assert ficha["vigente"] is False

    r = c.put(f"/api/v1/asesoria/fichas/programas/{pid}", json=_ficha(vigencia_dias=1825),
              headers=tokens["escribe"])
    assert r.status_code == 422


def test_visa_se_cruza_sin_tildes(app_with_db, tokens):
    app, SessionLocal = app_with_db
    c = TestClient(app)
    pid = _programa(SessionLocal)
    visa = {"pais": "Canada", "tipo": "Study permit", "fondos": "CAD 22.895 + matrícula",
            "requisitos": [{"tipo": "visa", "nombre": "Carta de aceptación", "fuente": 0}],
            "fuentes": [{"titulo": "IRCC", "url": "https://www.canada.ca/study-permit"}]}
    assert c.put("/api/v1/asesoria/fichas/visas", json=visa, headers=tokens["escribe"]).status_code == 200
    # Un segundo PUT del mismo país con tilde actualiza la misma fila.
    visa["pais"] = "Canadá"
    assert c.put("/api/v1/asesoria/fichas/visas", json=visa, headers=tokens["escribe"]).status_code == 200

    todas = c.get("/api/v1/asesoria/visas", headers=tokens["mcp"]).json()
    assert len(todas) == 1 and todas[0]["pais"] == "Canadá"
    detalle = c.get(f"/api/v1/asesoria/programas/{pid}", headers=tokens["mcp"]).json()
    assert detalle["visa"]["tipo"] == "Study permit"
    assert detalle["visa"]["vigente"] is True


def test_indice_de_fuente_fuera_de_rango(app_with_db, tokens):
    app, SessionLocal = app_with_db
    c = TestClient(app)
    pid = _programa(SessionLocal)
    ficha = _ficha(requisitos=[{"nombre": "Pasaporte", "fuente": 7}])
    assert c.put(f"/api/v1/asesoria/fichas/programas/{pid}", json=ficha,
                 headers=tokens["escribe"]).status_code == 200
    req = c.get(f"/api/v1/asesoria/programas/{pid}", headers=tokens["mcp"]).json()["ficha"]["requisitos"]
    assert req[0]["fuente"] == -1


def test_programa_inexistente(app_with_db, tokens):
    app, _ = app_with_db
    r = TestClient(app).put(f"/api/v1/asesoria/fichas/programas/{uuid.uuid4()}", json=_ficha(),
                            headers=tokens["escribe"])
    assert r.status_code == 404


def test_las_rutas_de_escritura_piden_su_token():
    from app.main import app

    rutas = [r for r in app.routes if getattr(r, "path", "").startswith("/api/v1/asesoria/fichas/")]
    assert len(rutas) == 3
    for r in rutas:
        nombres = [getattr(d.call, "__qualname__", "") for d in r.dependant.dependencies]
        assert "token_de_escritura" in nombres, r.path
        assert "_token_de_servicio" not in nombres, r.path


def _ciudad(**extra):
    base = {
        "ciudad": "Vancouver", "pais": "Canada", "moneda": "cad", "lat": 49.28, "lon": -123.12,
        "costo_vida": [{"concepto": "Casa de familia", "valor": "CAD 1.100 al mes", "fuente": 0}],
        "costo_total": "Unos CAD 1.900 al mes",
        "planes": [{"titulo": "Stanley Park", "detalle": "En bici por el seawall"}],
        "fotos": [{"url": "https://upload.wikimedia.org/x/vancouver.jpg", "titulo": "Skyline",
                   "autor": "Ana", "licencia": "CC BY-SA 4.0",
                   "pagina": "https://commons.wikimedia.org/wiki/File:Vancouver.jpg"}],
        "fuentes": [{"titulo": "Ciudad", "url": "https://vancouver.ca"}],
    }
    base.update(extra)
    return base


def test_ciudad_se_guarda_y_sale_en_el_detalle(app_with_db, tokens):
    app, SessionLocal = app_with_db
    c = TestClient(app)
    from app.db.models import ProgramaInvestigado

    db = SessionLocal()
    pid = uuid.uuid4()
    db.add(ProgramaInvestigado(id=pid, nombre="Diseño", institucion="Alfa", pais="Canadá",
                               ciudad="Vancouver", nivel="diplomado", activo=True))
    db.commit(); db.close()
    r = c.put("/api/v1/asesoria/fichas/ciudades", json=_ciudad(), headers=tokens["escribe"])
    assert r.status_code == 200, r.text
    d = c.get(f"/api/v1/asesoria/programas/{pid}", headers=tokens["mcp"]).json()["ciudad_ficha"]
    assert d["moneda"] == "CAD" and d["vigente"] is True and d["lat"] == 49.28
    assert d["fotos"][0]["licencia"] == "CC BY-SA 4.0"
    lista = c.get("/api/v1/asesoria/ciudades?pais=Canadá", headers=tokens["mcp"]).json()
    assert [x["ciudad"] for x in lista] == ["Vancouver"]


def test_fotos_solo_de_bancos_con_licencia(app_with_db, tokens):
    app, _ = app_with_db
    mala = _ciudad(fotos=[{"url": "https://cualquier-blog.com/foto.jpg", "autor": "x",
                           "licencia": "?", "pagina": "https://cualquier-blog.com"}])
    r = TestClient(app).put("/api/v1/asesoria/fichas/ciudades", json=mala, headers=tokens["escribe"])
    assert r.status_code == 422


def test_ciudad_el_token_del_mcp_no_escribe(app_with_db, tokens):
    app, _ = app_with_db
    r = TestClient(app).put("/api/v1/asesoria/fichas/ciudades", json=_ciudad(), headers=tokens["mcp"])
    assert r.status_code == 401
