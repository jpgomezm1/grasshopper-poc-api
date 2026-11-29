"""Listar y revertir los pagos simulados · pantalla de pago (2026-11-29).

JP decidió que el pago simulado active el plan de una vez, en producción y para
cualquiera. Este script es la otra mitad de esa decisión: ver quién se activó
un plan "pagando" con la pasarela de prueba y, si hace falta, devolverlo.

Revertir NO borra ni edita nada (la regla de `user_plans`): agrega una fila
nueva con el plan al que vuelve (`gratis` por defecto) y marca el pago
`revertido`. El plan vigente lo sigue decidiendo `plan_service.plan_vigente`.

## Uso

    .venv/Scripts/python scripts/pagos_simulados.py                    # lista los aprobados
    .venv/Scripts/python scripts/pagos_simulados.py --todos            # todos los estados
    .venv/Scripts/python scripts/pagos_simulados.py --revertir SIM-20261129-ABCD1234
        # muestra qué haría
    .venv/Scripts/python scripts/pagos_simulados.py --revertir SIM-... --a pago --aplicar

En producción: `heroku run -a grasshopper-api "python scripts/pagos_simulados.py ..."`.
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--todos", action="store_true", help="incluye pendientes, rechazados y revertidos")
    parser.add_argument("--revertir", metavar="REFERENCIA")
    parser.add_argument("--a", dest="a_plan", default="gratis", choices=("gratis", "pago", "vip"))
    parser.add_argument("--aplicar", action="store_true")
    args = parser.parse_args()

    from app.db.database import SessionLocal
    from app.db.models import Pago, User, UserPlan
    from app.services import plan_service
    from app.services.audit_service import log_action

    db = SessionLocal()
    try:
        if not args.revertir:
            q = db.query(Pago, User.email).join(User, User.id == Pago.user_id).filter(Pago.simulado.is_(True))
            if not args.todos:
                q = q.filter(Pago.estado == "aprobado")
            filas = q.order_by(Pago.creado_en.desc()).all()
            for p, email in filas:
                print(f"{p.referencia}  {p.estado:<10} {p.plan:<4} ${p.monto:>10,}  {email}  {p.creado_en:%Y-%m-%d %H:%M}")
            print(f"\n{len(filas)} pago(s) simulado(s).")
            return 0

        pago = db.query(Pago).filter(Pago.referencia == args.revertir).first()
        if pago is None:
            print("No existe ese pago.")
            return 1
        if not pago.simulado:
            print("Ese pago NO es simulado: no se revierte con este script.")
            return 1
        if pago.estado != "aprobado":
            print(f"El pago está '{pago.estado}': solo se revierte uno aprobado.")
            return 1
        u = db.query(User).filter(User.id == pago.user_id).first()
        antes = plan_service.plan_vigente(db, u)
        print(f"{u.email}: hoy {antes.plan} ({antes.origen}). Quedaría en '{args.a_plan}' sin vencimiento.")
        if not args.aplicar:
            print("Sin --aplicar no se escribe nada.")
            return 0
        ahora = datetime.utcnow()
        db.add(UserPlan(
            user_id=u.id, plan=args.a_plan, desde=ahora, hasta=None, activado_por_id=None,
            metodo=f"reversión de pago simulado · {pago.referencia}"[:120], creado_en=ahora,
        ))
        pago.estado = "revertido"
        pago.revertido_en = ahora
        pago.actualizado_en = ahora
        log_action(
            db, user=None, action="plan.pago_revertido", resource_type="user", resource_id=str(u.id),
            payload={"referencia": pago.referencia, "a_plan": args.a_plan}, commit=False,
        )
        db.commit()
        print(f"Listo: {u.email} quedó en {plan_service.plan_vigente(db, u).plan}.")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
