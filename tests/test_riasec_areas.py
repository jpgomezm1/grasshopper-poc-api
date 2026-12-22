"""`GET /asesoria/riasec/areas` · el código de intereses del diagnóstico de leads.

Lo consume la app de leads ("Diagnóstico de futuro"): con el código que sale de su test
corto, pide qué áreas del catálogo buscar y cómo contar cada letra.
"""
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.test_programs_list_nullable_b042 import app_with_db  # noqa: F401

TOKEN = "token-de-prueba-riasec"
RUTA = "/api/v1/asesoria/riasec/areas"


@pytest.fixture
def cliente(app_with_db, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "mcp_service_token", TOKEN)
    app, _ = app_with_db
    return TestClient(app)


def _get(c, codigo, token=TOKEN):
    return c.get(RUTA, params={"codigo": codigo}, headers={"X-Service-Token": token})


def test_sin_token_no_entra(cliente):
    assert cliente.get(RUTA, params={"codigo": "S"}).status_code == 401
    assert _get(cliente, "S", token="otro").status_code == 401


@pytest.mark.parametrize("codigo", ["X", "SS", "SAEC", "S1", ""])
def test_codigo_invalido_da_422(cliente, codigo):
    assert _get(cliente, codigo).status_code == 422


def test_un_codigo_de_tres_letras(cliente):
    from app.services.areas import AREAS, areas_para_riasec

    r = _get(cliente, "sae")
    assert r.status_code == 200
    d = r.json()
    assert d["codigo"] == "SAE"
    assert d["version"] == "riasec-areas-v1"
    # Las letras, en el orden de fuerza que mandó quien llama.
    assert [l["letra"] for l in d["letras"]] == ["S", "A", "E"]
    assert d["letras"][0] == {
        "letra": "S", "nombre": "Social", "verbo": "ayudar",
        "descripcion": "Cooperativo, ayuda a otros",
        "carreras": ["Educación", "Salud", "Trabajo Social", "Psicología", "Enfermería"],
    }
    # Las áreas son las de la búsqueda, con los nombres exactos del filtro `area`.
    nombres = [a["area"] for a in d["areas"]]
    assert nombres == areas_para_riasec(["S", "A", "E"])
    assert set(nombres) <= set(AREAS)
    # La primera es la referencia (1.0) y nunca sube.
    afinidades = [a["afinidad"] for a in d["areas"]]
    assert afinidades[0] == 1.0
    assert afinidades == sorted(afinidades, reverse=True)
    assert all(0 < a <= 1 for a in afinidades)


def test_el_cruce_de_dos_letras_va_primero(cliente):
    # I + S: Salud la respaldan las dos letras, así que le gana a Educación (solo S).
    nombres = [a["area"] for a in _get(cliente, "IS").json()["areas"]]
    assert nombres.index("Salud y Medicina") < nombres.index("Educación")


def test_los_textos_dicen_lo_mismo_que_la_plataforma():
    """La copia de HOLLAND_CODES y LE_ATRAE no se puede desfasar del frontend."""
    from app.data.riasec_letras import RIASEC_LETRAS

    front = Path(__file__).resolve().parents[2] / "journey-compass" / "src" / "lib"
    tipos, lectura = front / "types" / "vocationalTests.ts", front / "lecturaDelResultado.ts"
    if not (tipos.exists() and lectura.exists()):
        pytest.skip("el frontend no está junto a este repo")

    ts = tipos.read_text(encoding="utf-8")
    for letra, datos in RIASEC_LETRAS.items():
        bloque = re.search(rf"\n  {letra}: \{{(.*?)\n  \}}", ts, re.S).group(1)
        assert f"name: '{datos['nombre']}'" in bloque, letra
        assert f"description: '{datos['descripcion']}'" in bloque, letra
        carreras = ", ".join(f"'{c}'" for c in datos["carreras"])
        assert f"careers: [{carreras}]" in bloque, letra

    verbos = re.search(r"const LE_ATRAE[^{]*\{([^}]*)\}", lectura.read_text(encoding="utf-8")).group(1)
    for letra, datos in RIASEC_LETRAS.items():
        assert f"{letra}: '{datos['verbo']}'" in verbos, letra
