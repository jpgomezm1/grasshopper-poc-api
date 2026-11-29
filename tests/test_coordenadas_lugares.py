"""El mapa de Programas con coordenadas (2026-11-29).

El mapa salía con "0 lugares en el mapa" porque `/v1/lugares` sólo leía la
caché `lugares`, que llena un script contra Nominatim que nunca se corrió en
producción. Ahora las coordenadas salen de una tabla estática generada desde
GeoNames (`app/data/coordenadas_ciudades.json`).

Se prueban tres cosas:
  * que el endpoint devuelva coordenadas reales para ciudades conocidas, con el
    camino real (la tabla del repo, no un mock);
  * que lo que no casa caiga al país y lo diga (`precision='pais'`);
  * que el emparejador del script reconozca las variantes que trae el catálogo
    (tildes, puntuación, sufijos de estado, varios lugares en un campo, nombres
    en español, homónimos).
"""
from __future__ import annotations

import json
import math
import os

import pytest

from app.services.lugares import _tabla_de_coordenadas, coordenadas_de
from tests.test_stale_recommendation_cache import db_session  # noqa: F401


def _km(a_lat, a_lng, b_lat, b_lng):
    """Distancia por la esfera · basta para decir "esto está en otro país"."""
    p1, p2 = math.radians(a_lat), math.radians(b_lat)
    dp, dl = p2 - p1, math.radians(b_lng - a_lng)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(h))


class TestTablaDelRepo:
    @pytest.mark.parametrize(
        "clave,lat,lng",
        [
            ("gb:london", 51.51, -0.13),
            ("au:melbourne", -37.81, 144.96),
            ("ca:toronto", 43.70, -79.42),
            ("es:madrid", 40.42, -3.70),
            # Nombres en español que casan por alias · la coordenada es la de
            # GeoNames para St. Louis y New Orleans, no una escrita a mano.
            ("us:san luis", 38.63, -90.20),
            ("us:nueva orleans", 29.95, -90.08),
            # Homónimos resueltos por la institución: Drew University está en
            # Madison, New Jersey, no en Wisconsin.
            ("us:madison", 40.76, -74.42),
            ("gb:bangor", 53.23, -4.13),
        ],
    )
    def test_ciudades_conocidas_tienen_su_coordenada(self, clave, lat, lng):
        coords = coordenadas_de(clave)
        assert coords is not None
        assert coords[2] == "ciudad"
        assert _km(coords[0], coords[1], lat, lng) < 25

    def test_una_ciudad_que_no_esta_cae_al_pais_y_lo_dice(self):
        lat, lng, precision = coordenadas_de("gb:una ciudad que no existe")
        centro = _tabla_de_coordenadas()["paises"]["GB"]
        assert precision == "pais"
        assert (lat, lng) == (centro["lat"], centro["lng"])

    def test_un_estado_es_region_no_ciudad(self):
        # `California` casaba con un pueblo de Maryland antes de la regla.
        lat, lng, precision = coordenadas_de("us:california")
        assert precision == "region"
        assert _km(lat, lng, 36.8, -119.4) < 400

    def test_sin_pais_conocido_no_se_inventa_nada(self):
        assert coordenadas_de("zz:ninguna") is None
        assert coordenadas_de(None) is None
        assert coordenadas_de("sin-dos-puntos") is None

    def test_ninguna_ciudad_queda_en_otro_pais(self):
        """El error que más daño hace: un pin plausible en el país equivocado.

        Ninguna ciudad de la tabla puede quedar a más de 5.500 km del centro de
        su país (Hawái queda a ~4.000 del de EE. UU.). `Miami` registrado en
        Italia, por ejemplo, tiene que caer al centro de Italia, no a Florida.
        """
        tabla = _tabla_de_coordenadas()
        for clave, fila in tabla["ciudades"].items():
            assert -90 <= fila["lat"] <= 90 and -180 <= fila["lng"] <= 180, clave
            centro = tabla["paises"].get(clave.split(":", 1)[0].upper())
            if centro:
                assert _km(fila["lat"], fila["lng"], centro["lat"], centro["lng"]) < 5500, clave

    def test_la_tabla_cita_su_fuente(self):
        fuentes = " ".join(_tabla_de_coordenadas()["_fuentes"])
        assert "GeoNames" in fuentes and "CC BY 4.0" in fuentes


class TestEndpoint:
    """El endpoint de verdad sobre una base SQLite · sin mockear la tabla."""

    def _poblar(self, db):
        from app.db.models import Program, ProgramaInvestigado

        db.add_all([
            Program(program_id="i1", name="A", slug="i1", country="UK",
                    city="London", institution="U London", type="pregrado", active=True),
            Program(program_id="i2", name="B", slug="i2", country="Canada",
                    city="Ontario", institution="U Ontario", type="pregrado", active=True),
        ])
        for i, (ciudad, pais) in enumerate([
            ("Londres", "Reino Unido"),
            ("Cornwall", "Reino Unido"),
            ("Famagusta", "Chipre del Norte"),
        ]):
            db.add(ProgramaInvestigado(
                institucion=f"U{i}", nombre=f"P{i}", nivel="pregrado", activo=True,
                url_fuente=f"https://u{i}.edu", dominio=f"u{i}.edu",
                ciudad=ciudad, pais=pais,
            ))
        # Uno dado de baja · la lista no lo muestra, así que el pin tampoco
        # puede contarlo.
        db.add(ProgramaInvestigado(
            institucion="Baja", nombre="Baja", nivel="pregrado", activo=False,
            url_fuente="https://baja.edu", dominio="baja.edu",
            ciudad="London", pais="UK",
        ))
        db.commit()

    def test_devuelve_coordenadas_y_su_precision(self, db_session):  # noqa: F811
        from app.api.v1.lugares import listar_lugares

        self._poblar(db_session)
        r = listar_lugares(pais=None, db=db_session, current_user=None)
        por_clave = {l.clave: l for l in r.lugares}

        londres = por_clave["gb:london"]
        assert londres.instituciones == 1 and londres.programas == 1
        assert londres.precision == "ciudad"
        assert _km(londres.lat, londres.lng, 51.51, -0.13) < 25

        assert por_clave["ca:ontario"].precision == "region"
        assert por_clave["gb:cornwall"].precision == "pais"
        assert por_clave["xnc:famagusta"].precision == "ciudad"

        assert r.sin_ubicacion.lugares_sin_coordenadas == 0
        assert r.sin_ubicacion.lugares_aproximados == 2

    def test_la_cache_de_geocodificacion_manda_si_existe(self, db_session):  # noqa: F811
        from app.api.v1.lugares import listar_lugares
        from app.db.models import Lugar

        self._poblar(db_session)
        db_session.add(Lugar(clave="gb:london", pais_iso="GB", lat=1.0, lng=2.0,
                             precision="ciudad", fuente="manual"))
        db_session.commit()
        r = listar_lugares(pais=None, db=db_session, current_user=None)
        londres = next(l for l in r.lugares if l.clave == "gb:london")
        assert (londres.lat, londres.lng) == (1.0, 2.0)


# --- El emparejador del script -------------------------------------------

_CIUDADES = [
    # geonameid, nombre, ascii, alternos, lat, lng, pais, admin1, poblacion
    (1, "Washington, D.C.", "Washington, D.C.", "Washington DC", 38.89, -77.03, "US", "DC", 689545),
    (2, "St. Louis", "St. Louis", "Saint Louis", 38.63, -90.20, "US", "MO", 301578),
    (3, "Amherst", "Amherst", "", 42.38, -72.52, "US", "MA", 39000),
    (4, "Amherst", "Amherst", "", 42.98, -78.80, "US", "NY", 122000),
    (5, "Dubai", "Dubai", "Dubái", 25.07, 55.17, "AE", "03", 3790000),
    (6, "New Orleans", "New Orleans", "Nueva Orleans", 29.95, -90.08, "US", "LA", 389617),
    (7, "Los Angeles", "Los Angeles", "", 34.05, -118.24, "US", "CA", 3970000),
    (8, "California", "California", "", 38.30, -76.51, "US", "MD", 13000),
    (9, "Québec", "Quebec", "", 46.81, -71.21, "CA", "10", 531902),
]


@pytest.fixture()
def geo(tmp_path):
    from scripts.generar_coordenadas_ciudades import GeoNames

    with open(tmp_path / "cities1000.txt", "w", encoding="utf-8") as f:
        for gid, nombre, ascii_, alt, lat, lng, pais, admin1, pob in _CIUDADES:
            # Las 19 columnas de GeoNames · sólo se usan las que lee el script.
            col = [str(gid), nombre, ascii_, alt, str(lat), str(lng), "P", "PPL",
                   pais, "", admin1, "", "", "", str(pob), "", "", "", ""]
            f.write("\t".join(col) + "\n")
    with open(tmp_path / "admin1CodesASCII.txt", "w", encoding="utf-8") as f:
        for codigo, nombre in [("US.MA", "Massachusetts"), ("US.NY", "New York"),
                               ("US.CA", "California"), ("US.LA", "Louisiana"),
                               ("US.MO", "Missouri"), ("US.DC", "Washington, D.C.")]:
            f.write(f"{codigo}\t{nombre}\t{nombre}\t0\n")
    return GeoNames(str(tmp_path))


class TestEmparejador:
    def test_normaliza_tildes_puntuacion_y_saint(self):
        from scripts.generar_coordenadas_ciudades import normalizar

        assert normalizar("Washington D. C.") == normalizar("Washington, D.C.")
        assert normalizar("Saint Louis") == normalizar("St. Louis")
        assert normalizar("Québec") == "quebec"

    @pytest.mark.parametrize(
        "pais,ciudad,geonameid",
        [
            ("US", "Washington D. C.", 1),
            ("US", "Saint Louis", 2),
            ("US", "San Luis", 2),            # alias en español
            ("US", "Nueva Orleans", 6),       # nombre alterno de GeoNames
            ("US", "Amherst, MA", 3),         # el sufijo escoge el homónimo
            ("US", "Amherst", 4),             # sin sufijo · el más poblado
            ("AE", "Malaysia, Dubai, Edinburgh", 5),  # el trozo que es de AE
        ],
    )
    def test_empareja_las_variantes_del_catalogo(self, geo, pais, ciudad, geonameid):
        from scripts.generar_coordenadas_ciudades import emparejar

        r = emparejar(geo, pais, ciudad)
        assert r["precision"] == "ciudad"
        assert r["geonameid"] == geonameid

    def test_un_estado_no_casa_con_un_pueblo_homonimo(self, geo):
        from scripts.generar_coordenadas_ciudades import emparejar

        r = emparejar(geo, "US", "California")
        assert r["precision"] == "region"
        # El centroide sale de las ciudades del estado (aquí sólo Los Ángeles).
        assert (round(r["lat"], 2), round(r["lng"], 2)) == (34.05, -118.24)

    def test_lo_que_no_casa_no_se_inventa(self, geo):
        from scripts.generar_coordenadas_ciudades import emparejar

        assert emparejar(geo, "US", "Penland Road") == {}
        # Una ciudad de otro país no casa aunque exista: Dubai no está en Malasia.
        assert emparejar(geo, "MY", "Dubai") == {}
