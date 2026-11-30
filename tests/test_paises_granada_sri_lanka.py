"""Granada y Sri Lanka en la tabla de países (30-11).

St. George's University y ACBT estaban registradas en Estados Unidos; al
moverlas a su país real, ese país tiene que existir o sus programas salen del
mapa y del filtro.
"""
from app.services.lugares import clave_lugar, continente, es_pais_desconocido, pais_canonico
from app.services.paises import CANONICO


def test_granada_es_el_pais_del_caribe():
    assert pais_canonico("Granada").iso == "GD"
    assert pais_canonico("Grenada").iso == "GD"
    assert clave_lugar("St. George's", "Granada") == "gd:st. george's"
    assert continente("Granada") == "latinoamerica"


def test_sri_lanka():
    assert pais_canonico("Sri Lanka").iso == "LK"
    assert clave_lugar("Colombo", "Sri Lanka") == "lk:colombo"
    assert continente("Sri Lanka") == "asia"
    assert not es_pais_desconocido("Sri Lanka")


def test_filtro_de_paises_los_conoce():
    assert CANONICO["grenada"] == "Granada"
    assert CANONICO["sri lanka"] == "Sri Lanka"
