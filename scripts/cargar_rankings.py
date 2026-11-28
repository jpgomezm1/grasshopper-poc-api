"""Cruza los rankings mundiales con el catálogo y los guarda en `programs.ranking` · S5-27.

Uso:
    python scripts/cargar_rankings.py              # simula: dice qué escribiría
    python scripts/cargar_rankings.py --aplicar    # escribe

La regla de cruce vive en `app/services/rankings.py` (exacto o por sede, nunca por
parecido). Este script solo lee los archivos de `data/rankings/` y escribe la
columna. Es idempotente: cada corrida reescribe el dato de cada ficha y le quita
el ranking a la que ya no coincide.

No toca ninguna otra columna. Los importadores del Excel de la agencia no escriben
`ranking`, así que una reimportación no lo borra.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path
from typing import Any, Dict, Iterable, Optional, Tuple

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))

from app.services import rankings as rk  # noqa: E402

ARCHIVOS = {"the": RAIZ / "data/rankings/the_2027.json", "arwu": RAIZ / "data/rankings/arwu_2025.json"}


def cargar_indices() -> Dict[str, Dict[str, Tuple[str, str, str]]]:
    """{fuente: {nombre_normalizado: (posicion, pais_en_minuscula, nombre_original)}}."""
    indices: Dict[str, Dict[str, Tuple[str, str, str]]] = {}
    for fuente, ruta in ARCHIVOS.items():
        datos = json.loads(ruta.read_text(encoding="utf-8"))
        indices[fuente] = {
            rk._sin_guion(rk.normalizar(f["nombre"])): (f["posicion"], (f["pais"] or "").lower(), f["nombre"])
            for f in datos["filas"]
        }
    return indices


def ranking_de_ficha(nombre: str, pais_catalogo: Optional[str], indices) -> Optional[Dict[str, Any]]:
    pais = rk.PAISES.get(pais_catalogo or "")
    if not pais:
        return None
    fuentes: Dict[str, Any] = {}
    for fuente, idx in indices.items():
        for clave, como in rk.claves_de_ficha(nombre):
            v = idx.get(clave)
            if v and pais in v[1]:
                fuentes[fuente] = {
                    "posicion": v[0],
                    "edicion": rk.EDICIONES[fuente],
                    "nombre_en_ranking": v[2],
                    "coincidencia": como,
                }
                break
    if not fuentes:
        return None
    return {"fuentes": fuentes, "cruzado": date.today().isoformat()}


def calcular(filas: Iterable, indices) -> Dict[str, Optional[Dict[str, Any]]]:
    """{id: ranking o None} para cada ficha · puro, para poder probarlo."""
    return {str(f.id): ranking_de_ficha(f.name, f.country, indices) for f in filas}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--aplicar", action="store_true")
    args = ap.parse_args()

    from app.db.database import SessionLocal
    from app.db.models import Program

    db = SessionLocal()
    indices = cargar_indices()
    filas = db.query(Program).filter(Program.active.is_(True)).all()
    nuevos = calcular(filas, indices)

    # Se compara solo `fuentes`: la fecha de cruce cambia en cada corrida y no es
    # motivo para reescribir 300 filas.
    def fuentes(r):
        return (r or {}).get("fuentes") if isinstance(r, dict) else None

    cambian = [f for f in filas if fuentes(f.ranking) != fuentes(nuevos[str(f.id)])]
    con = [f for f in filas if nuevos[str(f.id)]]
    print(f"{len(con)} de {len(filas)} fichas activas con ranking · {len(cambian)} cambian")
    for n in (rk.TOP_100, rk.TOP_200, rk.TOP_500, rk.RANKEADA):
        print(f"  {rk.ETIQUETAS[n]}: {sum(1 for f in con if rk.nivel(nuevos[str(f.id)]) == n)}")

    if not args.aplicar:
        print("Simulación: no se escribió nada. Corre con --aplicar para guardar.")
        return
    for f in cambian:
        f.ranking = nuevos[str(f.id)]
    db.commit()
    print(f"Escritas {len(cambian)} fichas.")


if __name__ == "__main__":
    main()
