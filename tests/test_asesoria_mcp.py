"""`/v1/asesoria` · el catálogo para el MCP de las asesoras (2026-12-07).

Protege, contra el endpoint real (TestClient + SQLite):

  1. Apagado por defecto: sin `MCP_SERVICE_TOKEN` responde 503, no abre nada.
  2. Sin token o con uno equivocado, 401.
  3. Las instituciones salen con su convenio y SIN comisiones ni contactos:
     lo que devuelve Claude termina copiado en un WhatsApp a una familia.
  4. El estado del convenio se filtra sin mayúsculas ("Al Día" / "Al día").
  5. Cada institución cuenta sus programas activos del catálogo investigado.
  6. El detalle de un programa trae su fuente, su confianza y el convenio.
  7. La lista sin texto funciona (alfabética) y una etapa inventada da 422.

Lo que SQLite no puede ejercitar —pgvector, `ANY(...)`, el `?|` de jsonb del
indicador `vendible`— corre en Postgres; aquí se comprueba que su falla no
tumba la respuesta (cae a `vendible=False` y vecinos vacíos).
"""
from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient

from tests.test_programs_list_nullable_b042 import app_with_db  # noqa: F401

TOKEN = "token-de-prueba-asesoria"


@pytest.fixture
def con_token(monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "mcp_service_token", TOKEN)
    return {"X-Service-Token": TOKEN}


def _sembrar(SessionLocal):
    from app.db.models import InstitutionCatalog, ProgramaInvestigado

    db = SessionLocal()
    try:
        insts = [
            ("Universidad Alfa", "Canadá", "Al Día", ["pregrado"], "Shorelight", None),
            ("Colegio Beta", "Canadá", "Al día", ["idiomas"], None, None),
            ("Instituto Gamma", "Australia", "Vencido", None, None, None),
            ("Escuela Delta", "España", "Al Día", ["todos"], None, "No acepta internacionales"),
        ]
        for nombre, pais, estado, niveles, grupo, sin_oferta in insts:
            db.add(InstitutionCatalog(
                name=nombre, country=pais, agreement_status=estado,
                niveles_autorizados=niveles, partner_group=grupo,
                sin_oferta_vendible=sin_oferta, active=True,
                commissions={"pregrado": "15%"}, contact_name="Ana Pérez",
                contact_email="ana@alfa.edu", website="https://alfa.edu",
            ))
        programas = [
            ("Diseño Gráfico", "Universidad Alfa", "bachelor", True),
            ("Animación 3D", "Universidad Alfa", "diplomado", True),
            ("Cerrado", "Universidad Alfa", "bachelor", False),
            ("Inglés General", "Colegio Beta", "curso_corto", True),
        ]
        ids = {}
        for nombre, inst, nivel, activo in programas:
            pid = uuid.uuid4()
            ids[nombre] = str(pid)
            db.add(ProgramaInvestigado(
                id=pid, nombre=nombre, institucion=inst, pais="Canadá", ciudad="Toronto",
                nivel=nivel, area="Artes", url_fuente=f"https://fuente/{nombre}",
                confianza="publicado", activo=activo,
            ))
        db.commit()
        return ids
    finally:
        db.close()


def _cliente(app_with_db):
    app, SessionLocal = app_with_db
    return TestClient(app), _sembrar(SessionLocal)


def test_apagado_sin_variable(app_with_db, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "mcp_service_token", "")
    c, _ = _cliente(app_with_db)
    r = c.get("/api/v1/asesoria/instituciones", headers={"X-Service-Token": "cualquiera"})
    assert r.status_code == 503


def test_token_ausente_o_equivocado(app_with_db, con_token):
    c, _ = _cliente(app_with_db)
    assert c.get("/api/v1/asesoria/instituciones").status_code == 401
    assert c.get("/api/v1/asesoria/instituciones",
                 headers={"X-Service-Token": "otro"}).status_code == 401


def test_instituciones_sin_comisiones_ni_contactos(app_with_db, con_token):
    c, _ = _cliente(app_with_db)
    r = c.get("/api/v1/asesoria/instituciones", headers=con_token)
    assert r.status_code == 200, r.text
    filas = r.json()
    assert {f["nombre"] for f in filas} == {"Universidad Alfa", "Colegio Beta",
                                             "Instituto Gamma", "Escuela Delta"}
    crudo = r.text.lower()
    for prohibido in ("15%", "ana pérez", "ana@alfa.edu", "commission", "contact"):
        assert prohibido not in crudo, prohibido
    alfa = next(f for f in filas if f["nombre"] == "Universidad Alfa")
    assert alfa["grupo"] == "Shorelight"
    assert alfa["niveles_autorizados"] == ["pregrado"]


def test_estado_del_convenio_sin_mayusculas(app_with_db, con_token):
    c, _ = _cliente(app_with_db)
    r = c.get("/api/v1/asesoria/instituciones?estado_convenio=al día", headers=con_token)
    assert r.status_code == 200, r.text
    assert {f["nombre"] for f in r.json()} == {"Universidad Alfa", "Colegio Beta", "Escuela Delta"}


def test_solo_con_oferta_vendible(app_with_db, con_token):
    c, _ = _cliente(app_with_db)
    r = c.get("/api/v1/asesoria/instituciones?solo_con_oferta_vendible=true", headers=con_token)
    # Gamma no tiene niveles autorizados y Delta se investigó sin oferta colocable.
    assert {f["nombre"] for f in r.json()} == {"Universidad Alfa", "Colegio Beta"}


def test_cuenta_programas_activos(app_with_db, con_token):
    c, _ = _cliente(app_with_db)
    filas = c.get("/api/v1/asesoria/instituciones?q=alfa", headers=con_token).json()
    assert len(filas) == 1
    # Tres programas, uno inactivo: cuenta dos.
    assert filas[0]["programas_en_catalogo"] == 2


def test_detalle_de_institucion(app_with_db, con_token):
    c, _ = _cliente(app_with_db)
    alfa = c.get("/api/v1/asesoria/instituciones?q=alfa", headers=con_token).json()[0]
    r = c.get(f"/api/v1/asesoria/instituciones/{alfa['institucion_id']}", headers=con_token)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["programas_por_nivel"] == {"bachelor": 1, "diplomado": 1}
    assert {p["nombre"] for p in d["programas"]} == {"Diseño Gráfico", "Animación 3D"}


def test_detalle_de_programa(app_with_db, con_token):
    c, ids = _cliente(app_with_db)
    r = c.get(f"/api/v1/asesoria/programas/{ids['Diseño Gráfico']}", headers=con_token)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["url_fuente"] == "https://fuente/Diseño Gráfico"
    assert d["confianza"] == "publicado"
    assert d["convenio"]["nombre"] == "Universidad Alfa"
    assert d["convenio"]["estado_convenio"] == "Al Día"


def test_programa_inactivo_no_existe(app_with_db, con_token):
    c, ids = _cliente(app_with_db)
    assert c.get(f"/api/v1/asesoria/programas/{ids['Cerrado']}", headers=con_token).status_code == 404


def test_lista_sin_texto_y_etapa_invalida(app_with_db, con_token):
    c, _ = _cliente(app_with_db)
    r = c.get("/api/v1/asesoria/programas", headers=con_token)
    assert r.status_code == 200, r.text
    assert r.json()["total"] == 3
    assert c.get("/api/v1/asesoria/programas?etapa=astronauta", headers=con_token).status_code == 422


def test_todas_las_rutas_tienen_token_y_limite_de_uso():
    """Cada búsqueda con texto gasta la clave de OpenAI de producción: sin freno no."""
    from app.main import app

    # Las de `/fichas` escriben con otro token · las cubre `test_fichas_verificadas`.
    rutas = [r for r in app.routes if getattr(r, "path", "").startswith("/api/v1/asesoria/")
             and not r.path.startswith("/api/v1/asesoria/fichas/")]
    assert len(rutas) == 8  # + /riasec/areas (diagnóstico de leads, 2026-12-22)
    for r in rutas:
        nombres = [getattr(d.call, "__qualname__", "") for d in r.dependant.dependencies]
        assert "_token_de_servicio" in nombres, r.path
        assert sum("rate_limit" in n for n in nombres) == 2, r.path
