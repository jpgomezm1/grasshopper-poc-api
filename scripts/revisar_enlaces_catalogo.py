"""Revisa cada día una tanda de enlaces oficiales del catálogo · S5-31.

Uso (Heroku Scheduler, una vez al día):
    python scripts/revisar_enlaces_catalogo.py --aplicar
    python scripts/revisar_enlaces_catalogo.py --cuantos 20     # prueba: no escribe

Toma primero lo nunca revisado y después lo más viejo, así la ronda completa
avanza sola (~33.500 programas activos a 400 por día ≈ 3 meses). La regla de qué
cuenta como caída vive en `app/services/revision_de_enlaces.py`.

Cortesía con los sitios: una petición a la vez y una pausa entre las del mismo
dominio. Sin IA: no gasta la clave de Anthropic ni la de OpenAI.
"""
from __future__ import annotations

import argparse
import sys
import time
from collections import Counter
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))

from app.services import revision_de_enlaces as rev  # noqa: E402

POR_DIA = 400
PAUSA_MISMO_DOMINIO_S = 1.0


def tanda(db, cuantos: int):
    from app.db.models import ProgramaInvestigado as PI

    return (
        db.query(PI)
        .filter(PI.activo.is_(True), PI.url_fuente.isnot(None))
        # Postgres pone los NULL al final en ASC; se fuerzan primero: lo nunca
        # revisado va antes que lo revisado hace mucho.
        .order_by(PI.enlace_revisado_en.is_(None).desc(), PI.enlace_revisado_en.asc())
        .limit(cuantos)
        .all()
    )


def correr(db, cliente, cuantos: int, aplicar: bool, dormir=time.sleep) -> Counter:
    filas = tanda(db, cuantos)
    ultimo_por_dominio: dict = {}
    conteo: Counter = Counter()
    for i, f in enumerate(filas, 1):
        dominio = f.dominio or ""
        espera = PAUSA_MISMO_DOMINIO_S - (time.monotonic() - ultimo_por_dominio.get(dominio, -99))
        if espera > 0:
            dormir(espera)
        estado, codigo = rev.revisar(f.url_fuente, cliente)
        ultimo_por_dominio[dominio] = time.monotonic()
        conteo[estado] += 1
        if aplicar:
            rev.registrar(f, estado, codigo)
            if rev.posiblemente_cerrado(f.enlace_caidas_seguidas):
                conteo["posiblemente_cerrado"] += 1
            if i % 50 == 0:
                db.commit()  # que una caída del proceso no pierda la tanda entera
        else:
            print(f"  {estado:<14} {codigo or '-':<4} {f.url_fuente}")
    if aplicar:
        db.commit()
    return conteo


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--aplicar", action="store_true")
    ap.add_argument("--cuantos", type=int, default=POR_DIA)
    args = ap.parse_args()

    import httpx

    from app.db.database import SessionLocal

    db = SessionLocal()
    with httpx.Client(timeout=rev.TIMEOUT_S, headers={"User-Agent": rev.USER_AGENT}) as cliente:
        conteo = correr(db, cliente, args.cuantos, args.aplicar)
    print("revision_enlaces", dict(conteo), "aplicado" if args.aplicar else "simulacion")


if __name__ == "__main__":
    main()
