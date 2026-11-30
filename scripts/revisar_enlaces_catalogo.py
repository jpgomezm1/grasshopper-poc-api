"""Revisa los enlaces oficiales del catálogo · cada programa, cada 6 meses · S5-31.

Uso (Heroku Scheduler, una vez al día):
    python scripts/revisar_enlaces_catalogo.py --aplicar
    python scripts/revisar_enlaces_catalogo.py --cuantos 20     # prueba: no escribe

**Cada 6 meses** (JP, 30-11: *"no es como que de un día para otro vayan a bajar
un programa"*). Heroku Scheduler no programa nada más espaciado que "cada día",
así que la regla vive aquí: la tarea corre a diario pero solo toma lo que toca.
Un programa entra a la tanda si:

  1. falló en su última revisión y ya pasó una semana · el aviso de "posible
     cerrado" pide dos caídas seguidas, y sin esta re-revisión tardaría un año
     en salir (dos rondas de 6 meses);
  2. nunca se ha revisado;
  3. su última revisión tiene más de 6 meses.

Con ~33.500 programas activos, 200 por día dan la vuelta en ~170 días: la carga
queda repartida (unos minutos al día) en vez de un golpe cada semestre, y si un
día no corre, el siguiente lo recoge. La regla de qué
cuenta como caída vive en `app/services/revision_de_enlaces.py`.

Cortesía con los sitios: una petición a la vez y una pausa entre las del mismo
dominio. Sin IA: no gasta la clave de Anthropic ni la de OpenAI.
"""
from __future__ import annotations

import argparse
import sys
import time
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))

from app.services import revision_de_enlaces as rev  # noqa: E402

POR_DIA = 200
PAUSA_MISMO_DOMINIO_S = 1.0
#: Cada cuánto se vuelve a revisar un enlace que estaba bien.
CADA_DIAS = 182
#: Cuándo se re-revisa uno que falló (para confirmar o descartar la caída).
REVISAR_CAIDA_A_LOS_DIAS = 7


def tanda(db, cuantos: int, ahora: datetime | None = None):
    from sqlalchemy import and_, case, or_

    from app.db.models import ProgramaInvestigado as PI

    ahora = ahora or datetime.utcnow()
    caida_pendiente = and_(
        PI.enlace_caidas_seguidas >= 1,
        PI.enlace_revisado_en <= ahora - timedelta(days=REVISAR_CAIDA_A_LOS_DIAS),
    )
    return (
        db.query(PI)
        .filter(
            PI.activo.is_(True),
            PI.url_fuente.isnot(None),
            or_(
                caida_pendiente,
                PI.enlace_revisado_en.is_(None),
                PI.enlace_revisado_en <= ahora - timedelta(days=CADA_DIAS),
            ),
        )
        # Primero confirmar caídas, luego lo nunca revisado, luego lo más viejo.
        .order_by(
            case((caida_pendiente, 0), (PI.enlace_revisado_en.is_(None), 1), else_=2),
            PI.enlace_revisado_en.asc(),
        )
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
