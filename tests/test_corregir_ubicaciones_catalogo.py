"""`scripts/corregir_ubicaciones_catalogo.py` · ciudades y países mal registrados.

Se prueba con la tabla REAL del script (no una de juguete) sobre SQLite:
  * la simulación no escribe;
  * `--aplicar` corrige sólo ciudad y país, respalda antes y no desactiva nada;
  * el campus por programa gana sobre la sede de la institución;
  * una segunda pasada no encuentra nada (idempotente);
  * la clave del mapa (`clave_lugar`) cambia de verdad: `it:miami` → `it:milano`.
"""
from __future__ import annotations

import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import corregir_ubicaciones_catalogo as cu  # noqa: E402
from app.db.models import Program, ProgramaInvestigado  # noqa: E402
from app.services.lugares import clave_lugar  # noqa: E402
from tests.test_stale_recommendation_cache import db_session  # noqa: F401,E402


def _pi(db, institucion, ciudad, pais, url, activo=True, nombre="Programa"):
    fila = ProgramaInvestigado(
        institucion=institucion, nombre=nombre, nivel="bachelor",
        ciudad=ciudad, pais=pais, url_fuente=url, activo=activo, area="Artes",
    )
    db.add(fila)
    return fila


def _ficha(db, institucion, ciudad, pais, slug):
    fila = Program(
        program_id=slug, slug=slug, name=institucion, institution=institucion,
        city=ciudad, country=pais, type="universidad", active=True,
    )
    db.add(fila)
    return fila


@pytest.fixture
def campus_json(tmp_path):
    ruta = tmp_path / "campus.json"
    ruta.write_text(json.dumps({"programas": [{
        "institucion": "University of Exeter",
        "url_fuente": "https://www.exeter.ac.uk/undergraduate-degrees/bsc-marine-biology/",
        "ciudad_de": "Cornwall", "pais_de": "Reino Unido",
        "ciudad_a": "Penryn", "pais_a": "Reino Unido",
        "campus_leido": "Penryn Campus",
    }]}), encoding="utf-8")
    return str(ruta)


@pytest.fixture
def catalogo(db_session):  # noqa: F811
    db = db_session
    filas = {
        "marangoni": _pi(db, "Istituto Marangoni", "Miami", "Italia", "https://m/1"),
        "marangoni_baja": _pi(db, "Istituto Marangoni", "Miami", "Italia", "https://m/2",
                              activo=False),
        "ulster": _pi(db, "Ulster University", "Jordanstown, Belfast", "Irlanda", "https://u/1"),
        "exeter_penryn": _pi(db, "University of Exeter", "Cornwall", "Reino Unido",
                             "https://www.exeter.ac.uk/undergraduate-degrees/bsc-marine-biology/"),
        "exeter_otro": _pi(db, "University of Exeter", "Cornwall", "Reino Unido", "https://e/2"),
        "bexhill": _pi(db, "Bexhill 6th Form College", "Penland Road", "Reino Unido", "https://b/1"),
        # Una FIU en Miami es correcta · no se toca aunque se llame igual.
        "fiu": _pi(db, "FIU - Florida International University", "Miami", "Estados Unidos",
                   "https://f/1"),
        "ficha_ucd": _ficha(db, "University College Dublin", "Dublin", "UK", "ucd"),
        "ficha_ulster": _ficha(db, "Ulster University", "Jordanstown, Belfast", "Ireland", "ulster"),
    }
    db.commit()
    return db, filas


def test_la_simulacion_no_escribe(catalogo, campus_json, tmp_path):
    db, filas = catalogo
    r = cu.correr(db, aplicar=False, ruta_campus=campus_json, dir_respaldo=str(tmp_path))
    assert r["filas"] == 8
    assert r["respaldo"] is None
    db.expire_all()
    assert filas["marangoni"].ciudad == "Miami"
    assert not list(tmp_path.glob("respaldo_*"))


def test_aplicar_corrige_ciudad_y_pais_y_respalda(catalogo, campus_json, tmp_path):
    db, filas = catalogo
    r = cu.correr(db, aplicar=True, ruta_campus=campus_json, dir_respaldo=str(tmp_path))
    db.expire_all()

    assert (filas["marangoni"].ciudad, filas["marangoni"].pais) == ("Milano", "Italia")
    # Las inactivas también se corrigen, y siguen inactivas.
    assert filas["marangoni_baja"].ciudad == "Milano"
    assert filas["marangoni_baja"].activo is False
    assert (filas["ulster"].ciudad, filas["ulster"].pais) == ("Belfast", "Reino Unido")
    # El campus leído en la página gana sobre la sede principal.
    assert filas["exeter_penryn"].ciudad == "Penryn"
    assert filas["exeter_otro"].ciudad == "Exeter"
    assert filas["bexhill"].ciudad == "Bexhill-on-Sea"
    assert (filas["ficha_ucd"].city, filas["ficha_ucd"].country) == ("Dublin", "Ireland")
    assert (filas["ficha_ulster"].city, filas["ficha_ulster"].country) == ("Belfast", "UK")
    # Lo correcto no se toca, y los demás campos tampoco.
    assert filas["fiu"].ciudad == "Miami" and filas["fiu"].pais == "Estados Unidos"
    assert filas["marangoni"].url_fuente == "https://m/1"
    assert filas["marangoni"].area == "Artes"

    respaldo = json.loads(open(r["respaldo"], encoding="utf-8").read())
    assert len(respaldo) == 8
    viejo = next(x for x in respaldo if x["id"] == str(filas["marangoni"].id))
    assert (viejo["ciudad"], viejo["pais"]) == ("Miami", "Italia")


def test_es_idempotente(catalogo, campus_json, tmp_path):
    db, _ = catalogo
    cu.correr(db, aplicar=True, ruta_campus=campus_json, dir_respaldo=str(tmp_path))
    segunda = cu.correr(db, aplicar=True, ruta_campus=campus_json, dir_respaldo=str(tmp_path))
    assert segunda["filas"] == 0
    assert segunda["respaldo"] is None


def test_la_clave_del_mapa_queda_bien(catalogo, campus_json, tmp_path):
    """Lo que ven lista, búsqueda, filtro de país y mapa sale de esta clave."""
    db, filas = catalogo
    antes = {k: clave_lugar(f.ciudad, f.pais) for k, f in filas.items()
             if isinstance(f, ProgramaInvestigado)}
    assert antes["marangoni"] == "it:miami"
    assert antes["ulster"] == "ie:jordanstown, belfast"

    cu.correr(db, aplicar=True, ruta_campus=campus_json, dir_respaldo=str(tmp_path))
    db.expire_all()
    assert clave_lugar(filas["marangoni"].ciudad, filas["marangoni"].pais) == "it:milano"
    assert clave_lugar(filas["ulster"].ciudad, filas["ulster"].pais) == "gb:belfast"
    assert clave_lugar(filas["ficha_ucd"].city, filas["ficha_ucd"].country) == "ie:dublin"


def test_la_tabla_de_campus_versionada_es_coherente():
    """Cada fila del JSON del repo pasa de un lugar errado a uno con ciudad."""
    filas = cu.correcciones_por_programa()
    assert filas, "falta data/catalogo/revision/campus_por_programa_*.json"
    for c in filas:
        assert c.url_fuente and c.ciudad_a and c.pais_a
        assert (c.ciudad_de, c.pais_de) in {
            ("Cornwall", "Reino Unido"),
            ("Jordanstown, Belfast", "Irlanda"),
            ("South Wales", "Reino Unido"),
        }
        assert c.pais_a == "Reino Unido"
