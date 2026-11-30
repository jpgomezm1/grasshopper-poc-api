"""Corrige ciudades y países mal registrados en el catálogo (29-11).

    python scripts/corregir_ubicaciones_catalogo.py            # simulación
    python scripts/corregir_ubicaciones_catalogo.py --aplicar  # escribe

## Por qué existe

Al arreglar el mapa de Programas (`7dec4d9`, coordenadas desde GeoNames)
quedaron 57 lugares en `sin_casar`, cayendo al centro de su país. Varios no
eran un problema del emparejador sino del dato:

  * `it:miami` · Istituto Marangoni con ciudad Miami y país Italia. La auditoría
    de agosto ya había concluido que Marangoni no tiene campus en Miami
    (`data/catalogo/CORRECCIONES.json`) y la ficha se corrigió a Milano/Italia,
    pero a sus programas sólo se les cambió el país.
  * `ie:jordanstown, belfast` · Ulster University registrada en Irlanda. Está en
    Irlanda del Norte, o sea en el Reino Unido.
  * `gb:dublin` · la ficha de University College Dublin con país UK.
  * `gb:cornwall`, `gb:south wales`, `gb:penland road` · un condado, una región
    y una calle donde iba la ciudad.

La clave del lugar (`services/lugares.clave_lugar`) se deriva de la ciudad y el
país de la fila, y de ella salen la lista por lugar, el filtro de país, la
búsqueda y el pin del mapa. Por eso se corrige **el dato** y no la tabla de
coordenadas: así lo ven igual todas las pantallas.

## Cómo se decidió cada ubicación

Por la institución, nunca por el nombre del lugar:

  1. **Campus por programa** · Exeter, Ulster y South Wales tienen varios
     campus y el catálogo les puso a todos sus programas el mismo lugar. El
     campus de cada uno se leyó en su página oficial (`url_fuente`, el campo
     "Campus"/"Location" de la ficha del curso) y quedó con su evidencia en
     `CAMPUS_POR_PROGRAMA` (un JSON versionado, ver abajo).
  2. **Sede de la institución** · lo que no tiene campus legible (página caída,
     curso en línea, ficha sin el campo) recibe la sede principal de su
     institución. Es la misma granularidad que tenía el dato malo —el valor
     errado venía de la ficha, no del programa— y es un hecho de la
     institución, no una deducción.

Lo que no se pudo confirmar NO está en las tablas: se lista en `SIN_CONFIRMAR`
para que JP decida.

## Garantías

  * Simulación por defecto. `--aplicar` escribe.
  * Antes de escribir guarda en `data/catalogo/revision/` un respaldo JSON de
    cada fila que va a tocar (id, ciudad y país de antes).
  * Idempotente: cada corrección filtra por el valor VIEJO, así que una segunda
    pasada no encuentra nada y lo dice ("nada que corregir").
  * Sólo toca ciudad y país. No desactiva nada, no borra nada.
"""
from __future__ import annotations

import argparse
import io
import json
import os
import sys
from dataclasses import dataclass
from datetime import date
from typing import Dict, List, Optional

if __name__ == "__main__":
    # La consola de Windows es cp1252 · sin esto muere al imprimir una tilde.
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

_RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _RAIZ)

from sqlalchemy.orm import Session  # noqa: E402

from app.db.models import Program, ProgramaInvestigado  # noqa: E402

DIR_REVISION = os.path.join(_RAIZ, "data", "catalogo", "revision")

#: Campus leído en la página oficial de cada programa (29-11). Lo genera una
#: lectura de `url_fuente` (sólo GET) y queda versionado para que el porqué de
#: cada fila se pueda revisar: trae el texto tal cual lo dice la página.
CAMPUS_POR_PROGRAMA = os.path.join(DIR_REVISION, "campus_por_programa_2026-11-29.json")

INVESTIGADOS = "programas_investigados"
FICHAS = "programs"


@dataclass(frozen=True)
class Correccion:
    """Una corrección: las filas con ese (institución, ciudad, país) pasan a otro.

    Se filtra por el valor viejo COMPLETO, no sólo por la institución: si la
    agencia ya lo arregló a mano o el dato cambió, la corrección no pisa nada.
    """

    tabla: str
    institucion: str
    ciudad_de: Optional[str]
    pais_de: Optional[str]
    ciudad_a: Optional[str]
    pais_a: Optional[str]
    porque: str
    #: Sólo para las correcciones por programa · la URL oficial del programa.
    url_fuente: Optional[str] = None


# ---------------------------------------------------------------------------
# Correcciones por institución
# ---------------------------------------------------------------------------
# Van DESPUÉS de las de campus por programa: recogen lo que la página del
# programa no permitió ubicar.

CORRECCIONES: List[Correccion] = [
    # ── Istituto Marangoni · it:miami ────────────────────────────────────
    # La auditoría de agosto (CORRECCIONES.json · FICHAS_A_CORREGIR.md): el
    # sitio no lista campus en Miami ni en EE. UU.; los reales son Milano (x2),
    # Firenze, Paris, London, Dubai, Riyadh, Mumbai, Shanghai, Shenzhen. La
    # ficha se corrigió entonces a Milano/Italia; sus 216 programas quedaron con
    # el país corregido y la ciudad vieja. Se alinean con su ficha.
    Correccion(INVESTIGADOS, "Istituto Marangoni", "Miami", "Italia", "Milano", "Italia",
               "no hay campus Marangoni en Miami; la ficha autorizada es Milano"),

    # ── Ulster University · ie:jordanstown, belfast ──────────────────────
    # Ulster está en Irlanda del Norte (Reino Unido). El campus de Jordanstown
    # (Newtownabbey) cerró al mudarse al nuevo campus de Belfast (York Street):
    # ulster.ac.uk lista hoy Belfast, Coleraine y Derry~Londonderry. Los
    # programas cuyo campus no se pudo leer van a Belfast, su sede principal.
    Correccion(INVESTIGADOS, "Ulster University", "Jordanstown, Belfast", "Irlanda",
               "Belfast", "Reino Unido",
               "Irlanda del Norte es Reino Unido; sede principal de Ulster: Belfast"),
    Correccion(FICHAS, "Ulster University", "Jordanstown, Belfast", "Ireland",
               "Belfast", "UK",
               "Irlanda del Norte es Reino Unido; sede principal de Ulster: Belfast"),

    # ── University of Exeter · gb:cornwall ───────────────────────────────
    # "Cornwall" es un condado. Exeter tiene Streatham y St Luke's en la ciudad
    # de Exeter, Penryn y Truro en Cornwall; el sitio dice que la mayoría de los
    # estudiantes están en Streatham (Exeter). El campus de cada programa se
    # leyó en su página; lo que no lo dice va a la sede principal.
    Correccion(INVESTIGADOS, "University of Exeter", "Cornwall", "Reino Unido",
               "Exeter", "Reino Unido",
               "Cornwall es un condado; sede principal de la universidad: Exeter"),
    Correccion(FICHAS, "University of Exeter", "Cornwall", "UK", "Exeter", "UK",
               "Cornwall es un condado; sede principal de la universidad: Exeter"),

    # ── University of South Wales · gb:south wales ───────────────────────
    # "South Wales" es la región. southwales.ac.uk: campus en Pontypridd
    # (Treforest, Glyntaff, sede principal), Cardiff y Newport.
    Correccion(INVESTIGADOS, "University of South Wales", "South Wales", "Reino Unido",
               "Pontypridd", "Reino Unido",
               "South Wales es una región; sede principal de USW: Pontypridd"),
    Correccion(FICHAS, "University of South Wales", "South Wales", "UK", "Pontypridd", "UK",
               "South Wales es una región; sede principal de USW: Pontypridd"),

    # ── Bexhill College · gb:penland road ────────────────────────────────
    # Penland Road es la calle. bexhillcollege.ac.uk/contact-us: "Bexhill
    # College, Penland Road, Bexhill-on-Sea, East Sussex, TN40 2JG". Un solo
    # campus. Las dos grafías del nombre son la misma institución (mismo dominio).
    Correccion(INVESTIGADOS, "Bexhill College", "Penland Road", "Reino Unido",
               "Bexhill-on-Sea", "Reino Unido", "Penland Road es la calle del college"),
    Correccion(INVESTIGADOS, "Bexhill 6th Form College", "Penland Road", "Reino Unido",
               "Bexhill-on-Sea", "Reino Unido", "Penland Road es la calle del college"),
    Correccion(FICHAS, "Bexhill College", "Penland Road", "UK", "Bexhill-on-Sea", "UK",
               "Penland Road es la calle del college"),

    # ── University College Dublin · gb:dublin ────────────────────────────
    # UCD está en Dublín, Irlanda (Belfield). No hay ninguna Dublin en el Reino
    # Unido; la otra ficha de la misma universidad ya dice Ireland.
    Correccion(FICHAS, "University College Dublin", "Dublin", "UK", "Dublin", "Ireland",
               "UCD está en Dublín, Irlanda"),

    # ── Encontradas al barrer el catálogo (ciudad en el país equivocado) ──
    # whitecliffe.de: "Whitecliffe University of Applied Sciences Berlin" ·
    # campus en Berlín, admisiones "from within Germany". El país Reino Unido
    # era un error; la ciudad traía el país pegado ("Berlin, Alemania").
    Correccion(INVESTIGADOS, "Whitecliffe University of Applied Sciences Berlin",
               "Berlin, Alemania", "Reino Unido", "Berlin", "Alemania",
               "el campus está en Berlín (whitecliffe.de), no en el Reino Unido"),
    # francais.newdealinstitut.com: "École de Français à Bordeaux". "Budeos" es
    # una errata de "Burdeos", que es como lo escribe su ficha.
    Correccion(INVESTIGADOS, "Newdeal Institut", "Budeos", "Francia", "Burdeos", "Francia",
               "errata de Burdeos (Bordeaux), como dice su ficha"),
    Correccion(INVESTIGADOS, "Newdeal Institut (KLF Bordeaux)", "Budeos", "Francia",
               "Burdeos", "Francia", "errata de Burdeos (Bordeaux)"),

    # ── Los cuatro que quedaron sin confirmar el 29-11 (JP, 30-11: "ajústalo tú")
    # St. George's University · sgu.edu: el campus está en Grenada, West Indies
    # (True Blue, St. George's); en Nueva York (Great River, NY) sólo está la
    # oficina de admisiones. Granada entró a la tabla de países (lugares.py).
    Correccion(INVESTIGADOS, "Saint George´s University", "Nueva York", "Estados Unidos",
               "St. George's", "Granada",
               "el campus está en Granada; en Nueva York sólo hay oficina de admisiones"),
    # ACBT · acbt.net: "442, Galle Road, Colombo 3, Sri Lanka"; sedes Colombo 3,
    # Colombo 5 y Kandy. Ningún programa dice en cuál: van a Colombo, la sede
    # principal. Sri Lanka entró a la tabla de países.
    Correccion(INVESTIGADOS, "Australian College of Technology and Business-ACBT", None,
               "Estados Unidos", "Colombo", "Sri Lanka",
               "ACBT está en Sri Lanka (Colombo y Kandy), no en EE. UU."),
    Correccion(FICHAS, "Australian College of Technology and Business-ACBT", None, "USA",
               "Colombo", "Sri Lanka",
               "ACBT está en Sri Lanka (Colombo y Kandy), no en EE. UU."),
    # Heriot-Watt · el país de cada programa ya salió de su URL
    # (normalizar_paises_investigados.py: hw.ac.uk/dubai/, /malaysia/); sólo la
    # ciudad traía los tres campus juntos. Cada uno recibe la ciudad de su país:
    # Edimburgo (sede principal en el Reino Unido), Dubái y Putrajaya.
    Correccion(INVESTIGADOS, "Heriot-Watt University", "Malaysia, Dubai, Edinburgh",
               "Reino Unido", "Edimburgo", "Reino Unido",
               "campus del Reino Unido: Edimburgo (sede principal)"),
    Correccion(INVESTIGADOS, "Heriot-Watt University", "Malaysia, Dubai, Edinburgh",
               "Emiratos Árabes Unidos", "Dubai", "Emiratos Árabes Unidos",
               "campus de Emiratos: Dubái"),
    Correccion(INVESTIGADOS, "Heriot-Watt University", "Malaysia, Dubai, Edinburgh",
               "Malasia", "Putrajaya", "Malasia", "campus de Malasia: Putrajaya"),
    # Whitecliffe · la ficha decía Belfast/UK. La página del socio que ella misma
    # cita (oxfordinternational.com/partner/whitecliffe-...) dice "a
    # state-recognized German university located in the center of Berlin ·
    # Salzufer 6, 10587 Berlin". No hay campus en el Reino Unido.
    Correccion(FICHAS, "Whitecliffe University of Applied Sciences", "Belfast", "UK",
               "Berlin", "Germany",
               "Whitecliffe está en Berlín (Salzufer 6); no tiene campus en el Reino Unido"),
]

#: Lo que se miró y NO se corrige porque no se pudo confirmar. Para JP.
SIN_CONFIRMAR: Dict[str, str] = {
    "Kings College (35 · 'varias', Reino Unido)": "red con varias sedes",
}


# ---------------------------------------------------------------------------


def _modelo(tabla: str):
    return ProgramaInvestigado if tabla == INVESTIGADOS else Program


def _columnas(tabla: str):
    m = _modelo(tabla)
    if tabla == INVESTIGADOS:
        return m.institucion, m.ciudad, m.pais, m.url_fuente
    return m.institution, m.city, m.country, None


def correcciones_por_programa(ruta: str = CAMPUS_POR_PROGRAMA) -> List[Correccion]:
    """Las correcciones de campus leídas en la página de cada programa."""
    if not ruta or not os.path.exists(ruta):
        return []
    with open(ruta, encoding="utf-8") as f:
        filas = json.load(f)["programas"]
    return [
        Correccion(
            INVESTIGADOS, r["institucion"], r["ciudad_de"], r["pais_de"],
            r["ciudad_a"], r["pais_a"],
            f"campus en la página oficial: {r['campus_leido']}",
            url_fuente=r["url_fuente"],
        )
        for r in filas
    ]


def _filas(db: Session, c: Correccion):
    inst, ciudad, pais, url = _columnas(c.tabla)
    q = db.query(_modelo(c.tabla)).filter(inst == c.institucion)
    q = q.filter(ciudad.is_(None) if c.ciudad_de is None else ciudad == c.ciudad_de)
    q = q.filter(pais.is_(None) if c.pais_de is None else pais == c.pais_de)
    if c.url_fuente is not None:
        q = q.filter(url == c.url_fuente)
    return q.all()


def _ciudad_pais(tabla: str, fila):
    if tabla == INVESTIGADOS:
        return fila.ciudad, fila.pais
    return fila.city, fila.country


def correr(
    db: Session,
    aplicar: bool = False,
    ruta_campus: str = CAMPUS_POR_PROGRAMA,
    dir_respaldo: str = DIR_REVISION,
    correcciones: Optional[List[Correccion]] = None,
) -> dict:
    """Simula (o aplica) todas las correcciones · devuelve el resumen.

    Primero las de campus por programa (más específicas), después las de la
    institución, que sólo encuentran lo que las primeras dejaron.
    """
    todas = correcciones_por_programa(ruta_campus) + list(
        CORRECCIONES if correcciones is None else correcciones
    )

    # Se arma el plan completo ANTES de escribir: una fila la toca una sola
    # corrección (la primera que casa), y el respaldo lleva todas las filas.
    plan = []
    vistas = set()
    for c in todas:
        for fila in _filas(db, c):
            if (c.tabla, fila.id) in vistas:
                continue
            vistas.add((c.tabla, fila.id))
            plan.append((c, fila))

    resumen: Dict[tuple, dict] = {}
    for c, fila in plan:
        # El campus leído y la sede de la institución se cuentan aparte aunque
        # lleven al mismo lugar: son dos evidencias distintas.
        por_campus = c.url_fuente is not None
        clave = (c.tabla, c.institucion, c.ciudad_de, c.pais_de, c.ciudad_a, c.pais_a, por_campus)
        r = resumen.setdefault(clave, {
            "tabla": c.tabla, "institucion": c.institucion,
            "de": f"{c.ciudad_de} / {c.pais_de}", "a": f"{c.ciudad_a} / {c.pais_a}",
            "filas": 0, "activas": 0,
            "porque": "campus en la página del programa" if por_campus else c.porque,
        })
        r["filas"] += 1
        activa = fila.activo if c.tabla == INVESTIGADOS else fila.active
        r["activas"] += 1 if activa else 0

    resultado = {"filas": len(plan), "grupos": list(resumen.values()), "respaldo": None}
    if not aplicar or not plan:
        return resultado

    os.makedirs(dir_respaldo, exist_ok=True)
    ruta = os.path.join(dir_respaldo, f"respaldo_ubicaciones_{date.today().isoformat()}.json")
    previo = []
    if os.path.exists(ruta):
        # Dos corridas el mismo día no se pisan el respaldo: se acumula.
        with open(ruta, encoding="utf-8") as f:
            previo = json.load(f)
    nuevas = [
        {
            "tabla": c.tabla, "id": str(fila.id), "institucion": c.institucion,
            "ciudad": _ciudad_pais(c.tabla, fila)[0], "pais": _ciudad_pais(c.tabla, fila)[1],
            "ciudad_nueva": c.ciudad_a, "pais_nuevo": c.pais_a,
        }
        for c, fila in plan
    ]
    with open(ruta, "w", encoding="utf-8") as f:
        json.dump(previo + nuevas, f, ensure_ascii=False, indent=1)
    resultado["respaldo"] = ruta
    # En Heroku el disco del dyno de `heroku run` se borra al salir: el
    # respaldo se devuelve también para imprimirlo y guardarlo desde fuera.
    resultado["respaldo_filas"] = nuevas

    for c, fila in plan:
        if c.tabla == INVESTIGADOS:
            fila.ciudad, fila.pais = c.ciudad_a, c.pais_a
        else:
            fila.city, fila.country = c.ciudad_a, c.pais_a
    db.commit()
    return resultado


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--aplicar", action="store_true", help="sin esto sólo simula")
    args = ap.parse_args()

    from app.db.database import SessionLocal

    db = SessionLocal()
    try:
        r = correr(db, aplicar=args.aplicar)
    finally:
        db.close()

    print("=" * 72)
    print("UBICACIONES DEL CATÁLOGO ·", "APLICA" if args.aplicar else "SIMULACIÓN")
    print("=" * 72)
    if not r["filas"]:
        print("nada que corregir")
    for g in sorted(r["grupos"], key=lambda g: (-g["filas"], g["institucion"])):
        tabla = "ficha" if g["tabla"] == FICHAS else "programa"
        print(f"{g['filas']:>5} ({g['activas']:>4} activas) · {tabla:<8} · "
              f"{g['institucion'][:40]:<40} {g['de']}  ->  {g['a']}  [{g['porque']}]")
    print(f"\ntotal: {r['filas']} filas")
    if r["respaldo"]:
        print(f"respaldo: {r['respaldo']}")
        # Una sola línea, para recortarla de la salida de `heroku run`.
        print("RESPALDO_JSON " + json.dumps(r["respaldo_filas"], ensure_ascii=False))
    print("\nsin confirmar (no se tocan):")
    for k, v in SIN_CONFIRMAR.items():
        print(f"  · {k}: {v}")
    if not args.aplicar and r["filas"]:
        print("\nSIMULACIÓN · no se escribió nada. Repetir con --aplicar.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
