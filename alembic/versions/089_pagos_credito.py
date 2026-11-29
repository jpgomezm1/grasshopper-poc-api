"""Pagos · el crédito al subir de plan.

Revision ID: 089_pagos_credito
Revises: 088_pagos

Auditoría de pagos del 29-11 (#1): quien pagaba el plan Pago y subía a VIP
pagaba el VIP entero. Ahora se descuenta lo NO usado del Pago
(`pagos_service.credito_al_subir`) y el pago guarda:

- `precio_lista`: el precio del plan (el `monto` pasa a ser lo cobrado);
- `credito`: lo que se descontó;
- `credito_detalle`: de qué pagos salió y con qué días (también evita
  descontar dos veces el mismo pago).

Aditiva, nullable e idempotente: si las columnas ya existen no hace nada.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = "089_pagos_credito"
down_revision = "088_pagos"
branch_labels = None
depends_on = None

_TABLA = "pagos"
_COLUMNAS = (
    ("precio_lista", sa.Integer()),
    ("credito", sa.Integer()),
    ("credito_detalle", sa.JSON()),
)


def _columnas(bind) -> set:
    try:
        return {c["name"] for c in inspect(bind).get_columns(_TABLA)}
    except Exception:
        return set()


def upgrade() -> None:
    existentes = _columnas(op.get_bind())
    for nombre, tipo in _COLUMNAS:
        if nombre not in existentes:
            op.add_column(_TABLA, sa.Column(nombre, tipo, nullable=True))


def downgrade() -> None:
    existentes = _columnas(op.get_bind())
    for nombre, _ in reversed(_COLUMNAS):
        if nombre in existentes:
            op.drop_column(_TABLA, nombre)
