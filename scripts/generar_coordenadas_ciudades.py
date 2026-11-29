"""Genera `app/data/coordenadas_ciudades.json` · las coordenadas del mapa de Programas.

    # 1. Bajar las fuentes abiertas (una vez, a una carpeta cualquiera):
    #    https://download.geonames.org/export/dump/cities1000.zip   (descomprimir)
    #    https://download.geonames.org/export/dump/admin1CodesASCII.txt
    #    https://developers.google.com/public-data/docs/canonical/countries_csv
    #      (guardar la página como countries_google.html)
    # 2. Correr contra la base (solo lectura) o contra un volcado de /v1/lugares:
    python scripts/generar_coordenadas_ciudades.py --fuentes <carpeta>
    python scripts/generar_coordenadas_ciudades.py --fuentes <carpeta> --desde-json lugares.json

## Por qué una tabla estática y no un geocodificador

El mapa salía vacío porque dependía de la tabla `lugares`, que llena
`geocodificar_lugares.py` preguntándole a Nominatim, y eso nunca se corrió en
producción. Una tabla versionada en el repo no depende de un servicio externo,
no se llama en caliente, se revisa en un diff y se regenera con este script
cuando el catálogo traiga ciudades nuevas.

## Cómo empareja (y por qué así)

Cada lugar llega con la clave de `services/lugares.clave_lugar` (`gb:london`)
y el nombre como lo escribió la agencia. Para cada uno se prueban, en orden,
variantes cada vez menos literales, y se queda la primera que exista **en ese
país** en GeoNames:

  1. el nombre tal cual (normalizado: sin tildes, sin puntuación, `saint`=`st`);
  2. un alias escrito a mano (`ALIAS`, abajo) para los nombres en español que
     GeoNames no trae (`San Luis` → `St. Louis`). El alias es un NOMBRE, no una
     coordenada: la coordenada siempre sale de GeoNames;
  3. sin el sufijo de estado o provincia (`Amherst, MA`), que además se usa para
     escoger entre homónimos;
  4. cada trozo de un campo con varias ciudades (`Madrid, Valencia, Canarias`),
     el primero que sea ciudad de ese país.

Entre varias ciudades con el mismo nombre en el país (`Columbia`, `Victoria`)
gana la de más población: es una regla fija y se reporta en `ambiguas` para que
alguien pueda revisarla. Si el nombre es una región administrativa (`Ontario`,
`Queensland`) se marca `region` y se usa el centroide de sus ciudades ponderado
por población (sale de los mismos datos, no se escribe a mano). Lo que no case
se lista en `sin_casar` y en el mapa cae al centroide del país con
`precision='pais'`. **Nunca se inventa una coordenada.**

## Fuentes y licencia

* GeoNames `cities1000` y `admin1CodesASCII` · https://www.geonames.org ·
  CC BY 4.0.
* Centroides de países · Google DSPL `countries.csv` ·
  https://developers.google.com/public-data/docs/canonical/countries_csv ·
  CC BY 4.0.
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
from collections import defaultdict
from datetime import date
from typing import Dict, Iterable, List, Optional, Tuple

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services.lugares import _plano  # noqa: E402

SALIDA = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "app", "data", "coordenadas_ciudades.json",
)

#: Los países que GeoNames guarda con otro código. Chipre del Norte no tiene ISO
#: propio (ver `services/lugares.py`); GeoNames pone sus ciudades bajo Chipre.
PAIS_EN_GEONAMES = {"XNC": "CY"}

#: Nombre que usa la agencia → nombre que GeoNames sí reconoce, en ese país.
#: Solo nombres: la coordenada sale siempre de GeoNames. Cada entrada se revisó
#: contra los datos (país + institución que cuelga de ese lugar).
ALIAS: Dict[Tuple[str, str], str] = {
    ("US", "san luis"): "St. Louis",
    ("US", "nueva orleans"): "New Orleans",
    ("US", "nueva york"): "New York City",
    ("US", "new york"): "New York City",
    ("US", "filadelfia"): "Philadelphia",
    ("US", "misisipi"): "Mississippi",
    ("US", "washington d c"): "Washington, D.C.",
    ("US", "washington dc"): "Washington, D.C.",
    ("BE", "bruselas"): "Brussels",
    ("CY", "famagusta"): "Famagusta",
    # Regiones escritas en español · casan como región (admin1 de GeoNames).
    ("US", "nueva jersey"): "New Jersey",
    ("US", "carolina del norte"): "North Carolina",
    ("AU", "nueva gales del sur"): "New South Wales",
    ("GB", "gales"): "Wales",
    ("ES", "mallorca"): "Balearic Islands",
    # Antiguos municipios que hoy son distritos de Toronto (y una errata de
    # Toronto): el punto correcto a nivel de ciudad es Toronto.
    ("CA", "north york"): "Toronto",
    ("CA", "scarborough"): "Toronto",
    ("CA", "downsview"): "Toronto",
    ("CA", "rexdale"): "Toronto",
    ("CA", "totonto"): "Toronto",
    # Erratas de grafía de una ciudad que sí está en GeoNames.
    ("CA", "st catharine s"): "St. Catharines",
    ("CA", "st catherines"): "St. Catharines",
    ("GB", "carlise"): "Carlisle",
    ("US", "fryegurg"): "Fryeburg",
}

#: Homónimos dentro del país, resueltos mirando QUÉ institución cuelga de ese
#: lugar en el catálogo (consultado en producción el 29-11): `Madison` es Drew
#: University (New Jersey), no Wisconsin; `Auburn` es Auburn University
#: (Alabama), no Washington. Va el NOMBRE de la región; el código lo da GeoNames.
#: Los que no están aquí se quedan con la ciudad más poblada y salen en
#: `ambiguas` del JSON para revisarlos.
DESAMBIGUAR: Dict[Tuple[str, str], str] = {
    ("GB", "bangor"): "Wales",                 # Bangor University
    ("AU", "perth"): "Western Australia",      # University of Western Australia
    ("ES", "salamanca"): "Castille and León",  # Universidad Pontificia de Salamanca
    ("CA", "victoria"): "British Columbia",    # Camosun · University of Victoria
    ("CA", "windsor"): "Ontario",              # University of Windsor
    ("CA", "hamilton"): "Ontario",             # Mohawk College
    ("US", "miami"): "Florida",                # FIU
    ("US", "lawrence"): "Kansas",              # University of Kansas
    ("US", "san marcos"): "Texas",             # Texas State (218 de 355; CSUSM 137)
    ("US", "columbia"): "South Carolina",      # University of South Carolina
    ("US", "birmingham"): "Alabama",           # UAB
    ("US", "dayton"): "Ohio",                  # University of Dayton
    ("US", "nashville"): "Tennessee",
    ("US", "philadelphia"): "Pennsylvania",
    ("US", "buffalo"): "New York",             # University at Buffalo
    ("US", "reno"): "Nevada",                  # University of Nevada, Reno
    ("US", "macon"): "Georgia",                # Mercer University
    ("US", "montclair"): "New Jersey",         # Montclair State
    ("US", "troy"): "New York",                # RPI (147 de 148)
    ("US", "auburn"): "Alabama",               # Auburn University
    ("US", "blacksburg"): "Virginia",          # Virginia Tech
    ("US", "hempstead"): "New York",           # Hofstra
    ("US", "springfield"): "Illinois",         # UIS (127 de 144)
    ("US", "wayne"): "New Jersey",             # William Paterson University
    ("US", "garden city"): "New York",         # Adelphi University
    ("US", "cleveland"): "Ohio",               # Cleveland State
    ("US", "san antonio"): "Texas",
    ("US", "newark"): "New Jersey",            # NJIT
    ("US", "madison"): "New Jersey",           # Drew University
    ("US", "boston"): "Massachusetts",
    ("US", "stockton"): "California",          # University of the Pacific
    ("US", "brookville"): "New York",          # LIU Post (Long Island)
    ("US", "fairfax"): "Virginia",             # George Mason
    ("US", "brooklyn"): "New York",
    ("US", "baltimore"): "Maryland",
    ("US", "greensburg"): "Pennsylvania",      # Seton Hill University
    ("US", "toledo"): "Ohio",                  # University of Toledo
    ("US", "lebanon"): "Illinois",             # McKendree University
}

#: Abreviaturas de estado/provincia que aparecen como sufijo (`Amherst, MA`).
#: Se traducen al NOMBRE de la región y el código se busca en admin1CodesASCII,
#: para no depender de códigos numéricos escritos a mano.
ABREVIATURAS = {
    "US": {
        "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas",
        "CA": "California", "CO": "Colorado", "CT": "Connecticut",
        "DE": "Delaware", "DC": "Washington, D.C.", "FL": "Florida",
        "GA": "Georgia", "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois",
        "IN": "Indiana", "IA": "Iowa", "KS": "Kansas", "KY": "Kentucky",
        "LA": "Louisiana", "ME": "Maine", "MD": "Maryland",
        "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota",
        "MS": "Mississippi", "MO": "Missouri", "MT": "Montana",
        "NE": "Nebraska", "NV": "Nevada", "NH": "New Hampshire",
        "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York",
        "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio",
        "OK": "Oklahoma", "OR": "Oregon", "PA": "Pennsylvania",
        "RI": "Rhode Island", "SC": "South Carolina", "SD": "South Dakota",
        "TN": "Tennessee", "TX": "Texas", "UT": "Utah", "VT": "Vermont",
        "VA": "Virginia", "WA": "Washington", "WV": "West Virginia",
        "WI": "Wisconsin", "WY": "Wyoming",
    },
    "CA": {
        "AB": "Alberta", "BC": "British Columbia", "MB": "Manitoba",
        "NB": "New Brunswick", "NL": "Newfoundland and Labrador",
        "NS": "Nova Scotia", "ON": "Ontario", "PE": "Prince Edward Island",
        "QC": "Quebec", "SK": "Saskatchewan",
    },
    "AU": {
        "ACT": "Australian Capital Territory", "NSW": "New South Wales",
        "NT": "Northern Territory", "QLD": "Queensland",
        "SA": "South Australia", "TAS": "Tasmania", "VIC": "Victoria",
        "WA": "Western Australia",
    },
}

_SEPARADORES = re.compile(r"\s*(?:,|/|;|\sy\s|\sand\s|&|\(|\)|\s-\s)\s*")


def normalizar(texto: Optional[str]) -> str:
    """Para emparejar: lo de `_plano` y además sin puntuación y `saint`=`st`.

    Así `Washington D. C.` = `Washington, D.C.` y `Saint John` = `St. John`.
    """
    t = _plano(texto)
    t = re.sub(r"[.,'’`´\-]", " ", t)
    t = re.sub(r"\bsaint\b", "st", t)
    t = re.sub(r"\bsainte\b", "ste", t)
    t = re.sub(r"\bmount\b", "mt", t)
    return re.sub(r"\s+", " ", t).strip()


class GeoNames:
    def __init__(self, carpeta: str):
        # admin1: (pais, codigo) -> nombre, y (pais, nombre normalizado) -> codigo
        self.admin1_por_nombre: Dict[Tuple[str, str], str] = {}
        with open(os.path.join(carpeta, "admin1CodesASCII.txt"), encoding="utf-8") as f:
            for linea in f:
                partes = linea.rstrip("\n").split("\t")
                if len(partes) < 3:
                    continue
                pais, codigo = partes[0].split(".", 1)
                for nombre in (partes[1], partes[2]):
                    self.admin1_por_nombre[(pais, normalizar(nombre))] = codigo

        # ciudades: (pais, nombre normalizado) -> [fila], separado por "tier":
        # el nombre oficial pesa más que un nombre alternativo.
        self.oficial: Dict[Tuple[str, str], List[dict]] = defaultdict(list)
        self.alterno: Dict[Tuple[str, str], List[dict]] = defaultdict(list)
        self.por_admin1: Dict[Tuple[str, str], List[dict]] = defaultdict(list)
        with open(os.path.join(carpeta, "cities1000.txt"), encoding="utf-8") as f:
            for linea in f:
                c = linea.rstrip("\n").split("\t")
                fila = {
                    "geonameid": int(c[0]),
                    "nombre": c[1],
                    "lat": round(float(c[4]), 5),
                    "lng": round(float(c[5]), 5),
                    "pais": c[8],
                    "admin1": c[10],
                    "poblacion": int(c[14] or 0),
                }
                oficiales = {normalizar(c[1]), normalizar(c[2])}
                for n in oficiales:
                    if n:
                        self.oficial[(c[8], n)].append(fila)
                for alt in c[3].split(","):
                    n = normalizar(alt)
                    if n and n not in oficiales:
                        self.alterno[(c[8], n)].append(fila)
                self.por_admin1[(c[8], c[10])].append(fila)

    def ciudad(
        self, pais: str, nombre: str, admin1: Optional[str] = None
    ) -> Tuple[Optional[dict], int]:
        """La ciudad de más población con ese nombre · y cuántas había."""
        n = normalizar(nombre)
        if not n:
            return None, 0
        for indice in (self.oficial, self.alterno):
            candidatas = indice.get((pais, n), [])
            if admin1:
                candidatas = [c for c in candidatas if c["admin1"] == admin1]
            # Una misma ciudad puede aparecer dos veces (nombre y asciiname).
            unicas = {c["geonameid"]: c for c in candidatas}.values()
            if unicas:
                mejor = max(unicas, key=lambda c: c["poblacion"])
                return mejor, len(unicas)
        return None, 0

    def region(self, pais: str, nombre: str) -> Optional[Tuple[str, float, float]]:
        """Si el nombre es un estado/provincia · su centroide ponderado."""
        codigo = self.admin1_por_nombre.get((pais, normalizar(nombre)))
        if not codigo:
            return None
        ciudades = self.por_admin1.get((pais, codigo), [])
        peso = sum(max(c["poblacion"], 1) for c in ciudades)
        if not ciudades or not peso:
            return None
        lat = sum(c["lat"] * max(c["poblacion"], 1) for c in ciudades) / peso
        lng = sum(c["lng"] * max(c["poblacion"], 1) for c in ciudades) / peso
        return codigo, round(lat, 4), round(lng, 4)

    def codigo_admin1(self, pais: str, sufijo: str) -> Optional[str]:
        sufijo = sufijo.strip().upper().replace(".", "")
        nombre = ABREVIATURAS.get(pais, {}).get(sufijo)
        if nombre:
            return self.admin1_por_nombre.get((pais, normalizar(nombre)))
        return self.admin1_por_nombre.get((pais, normalizar(sufijo)))


def leer_centroides(carpeta: str) -> Dict[str, Tuple[float, float]]:
    """Las filas `<td>ISO</td><td>lat</td><td>lng</td>` de la página de Google."""
    texto = open(os.path.join(carpeta, "countries_google.html"), encoding="utf-8").read()
    centroides = {}
    patron = re.compile(
        r"<td>([A-Z]{2})</td>\s*<td>(-?[\d.]+)</td>\s*<td>(-?[\d.]+)</td>\s*<td>([^<]*)</td>"
    )
    for iso, lat, lng, _nombre in patron.findall(html.unescape(texto)):
        centroides[iso] = (round(float(lat), 4), round(float(lng), 4))
    return centroides


def emparejar(geo: GeoNames, iso: str, ciudad: str) -> dict:
    """Las variantes de la cabecera del módulo, en orden · la primera que case."""
    pais = PAIS_EN_GEONAMES.get(iso, iso)
    intentos: List[Tuple[str, Optional[str], str]] = []  # (nombre, admin1, como)

    def agregar(nombre: Optional[str], admin1: Optional[str], como: str) -> None:
        if nombre and normalizar(nombre):
            alias = ALIAS.get((pais, normalizar(nombre)))
            if alias:
                intentos.append((alias, admin1, f"{como}+alias"))
            intentos.append((nombre, admin1, como))

    region_fija = DESAMBIGUAR.get((pais, normalizar(ciudad)))
    agregar(ciudad, geo.codigo_admin1(pais, region_fija) if region_fija else None, "exacto")
    # `Amherst, MA` · `Columbia, Missouri` · el sufijo escoge entre homónimos.
    m = re.match(r"^(.*?)[,\s]+([A-Za-z .]{2,30})$", ciudad.strip())
    if m:
        admin1 = geo.codigo_admin1(pais, m.group(2))
        if admin1:
            agregar(m.group(1), admin1, "sufijo")
    trozos = [t.strip() for t in _SEPARADORES.split(ciudad) if t and len(t.strip()) > 2]
    if len(trozos) > 1:
        for t in trozos:
            fija = DESAMBIGUAR.get((pais, normalizar(t)))
            agregar(t, geo.codigo_admin1(pais, fija) if fija else None, "recortado")

    # En Estados Unidos un estado suele llamarse como algún pueblo (`California`
    # casaba con California, Maryland; `Oregon` con Oregon, Ohio). Si el campo
    # entero es el nombre de un estado y no hay alias que diga otra cosa, es el
    # estado. Solo aquí: en España `Madrid` es región y ciudad, y es la ciudad.
    if pais == "US" and not ALIAS.get((pais, normalizar(ciudad))):
        region = geo.region(pais, ciudad)
        if region:
            codigo, lat, lng = region
            return {"lat": lat, "lng": lng, "precision": "region",
                    "nombre_geonames": ciudad, "como": f"region {pais}.{codigo}"}

    for nombre, admin1, como in intentos:
        fila, homonimos = geo.ciudad(pais, nombre, admin1)
        if fila:
            return {
                "lat": fila["lat"], "lng": fila["lng"], "precision": "ciudad",
                "geonameid": fila["geonameid"], "nombre_geonames": fila["nombre"],
                "admin1": fila["admin1"],
                "como": como, "homonimos": homonimos,
            }

    # ¿Es una región? Primero el campo entero, luego cada trozo.
    for nombre in [ciudad, *(ALIAS.get((pais, normalizar(t)), t) for t in trozos)]:
        nombre = ALIAS.get((pais, normalizar(nombre)), nombre)
        region = geo.region(pais, nombre)
        if region:
            codigo, lat, lng = region
            return {
                "lat": lat, "lng": lng, "precision": "region",
                "nombre_geonames": nombre, "como": f"region {pais}.{codigo}",
            }
    return {}


def lugares_de_la_base() -> Iterable[Tuple[str, str, int]]:
    """(clave, ciudad, total) · con la MISMA agregación del endpoint, en solo lectura."""
    from sqlalchemy import create_engine, event
    from sqlalchemy.orm import sessionmaker

    from app.api.v1.lugares import listar_lugares

    url = os.environ["DATABASE_URL"].replace("postgres://", "postgresql://", 1)
    motor = create_engine(url)

    @event.listens_for(motor, "begin")
    def _solo_lectura(conn):  # noqa: ANN001
        conn.exec_driver_sql("SET TRANSACTION READ ONLY")

    sesion = sessionmaker(bind=motor)()
    try:
        r = listar_lugares(pais=None, db=sesion, current_user=None)
        for l in r.lugares:
            yield l.clave, l.ciudad or "", l.instituciones + l.programas
    finally:
        sesion.close()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--fuentes", required=True, help="carpeta con los archivos de GeoNames y Google")
    ap.add_argument("--desde-json", help="volcado de /v1/lugares en vez de leer la base")
    ap.add_argument("--salida", default=SALIDA)
    args = ap.parse_args()

    if args.desde_json:
        datos = json.load(open(args.desde_json, encoding="utf-8"))
        lugares = [
            (l["clave"], l.get("ciudad") or "", l["instituciones"] + l["programas"])
            for l in datos["lugares"]
        ]
    else:
        lugares = list(lugares_de_la_base())

    geo = GeoNames(args.fuentes)
    centroides = leer_centroides(args.fuentes)

    ciudades: Dict[str, dict] = {}
    sin_casar: List[dict] = []
    ambiguas: List[dict] = []
    for clave, ciudad, total in sorted(lugares):
        iso = clave.split(":", 1)[0].upper()
        # Se prueba con el nombre que vio la agencia y con el de la clave (que ya
        # pasó por la tabla de traducciones de `services/lugares.py`).
        r = emparejar(geo, iso, ciudad) or emparejar(geo, iso, clave.split(":", 1)[1])
        if not r:
            sin_casar.append({"clave": clave, "ciudad": ciudad, "opciones": total})
            continue
        if r.pop("homonimos", 1) > 1:
            ambiguas.append({"clave": clave, "escogida": r["nombre_geonames"],
                             "geonameid": r.get("geonameid"), "opciones": total})
        ciudades[clave] = r

    # Los centroides de país solo para los países que aparecen · y XNC sin
    # centroide: no tiene fila propia y prestarle el de Chipre sería inventar.
    paises = sorted({c.split(":", 1)[0].upper() for c, _, _ in lugares})
    centro = {iso: {"lat": centroides[iso][0], "lng": centroides[iso][1]}
              for iso in paises if iso in centroides}

    salida = {
        "_fuentes": [
            "GeoNames cities1000 + admin1CodesASCII · https://www.geonames.org · CC BY 4.0",
            "Centroides de país: Google DSPL countries.csv · "
            "https://developers.google.com/public-data/docs/canonical/countries_csv · CC BY 4.0",
        ],
        "_generado": date.today().isoformat(),
        "_como": "scripts/generar_coordenadas_ciudades.py · no editar a mano: regenerar",
        "ciudades": ciudades,
        "paises": centro,
        "sin_casar": sorted(sin_casar, key=lambda x: -x["opciones"]),
        "ambiguas": sorted(ambiguas, key=lambda x: -x["opciones"]),
    }
    with open(args.salida, "w", encoding="utf-8", newline="\n") as f:
        json.dump(salida, f, ensure_ascii=False, indent=1, sort_keys=False)
        f.write("\n")

    total = sum(t for _, _, t in lugares)
    con_ciudad = sum(t for c, _, t in lugares if ciudades.get(c, {}).get("precision") == "ciudad")
    con_region = sum(t for c, _, t in lugares if ciudades.get(c, {}).get("precision") == "region")
    print(f"{len(lugares)} lugares · {len(ciudades)} con coordenada · {len(sin_casar)} sin casar")
    print(f"opciones: ciudad {con_ciudad / total:.1%} · región {con_region / total:.1%} · "
          f"resto al país {1 - (con_ciudad + con_region) / total:.1%}")
    print("\nSin casar (caen al centroide del país):")
    for s in salida["sin_casar"]:
        print(f"  {s['opciones']:>5}  {s['clave']}  ({s['ciudad']})")
    print(f"\nAmbiguas ({len(ambiguas)}) · se escogió la de más población:")
    for a in salida["ambiguas"]:
        print(f"  {a['opciones']:>5}  {a['clave']} → {a['escogida']} "
              f"({ciudades[a['clave']].get('admin1')}, {a['geonameid']})")


if __name__ == "__main__":
    main()
