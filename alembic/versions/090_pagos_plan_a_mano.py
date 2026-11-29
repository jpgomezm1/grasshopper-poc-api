"""Pagos · la marca de "compró pagando teniendo un plan activado a mano".

Revision ID: 090_pagos_plan_a_mano
Revises: 089_pagos_credito

Decisión de JP (29-11): si la agencia le activó a mano el plan Pago a un
estudiante (lo pagó por transferencia, por ejemplo) y después él compra el VIP
en la app, el VIP cierra ese Pago sin crédito (no hay precio pagado que
prorratear). La agencia tiene que enterarse para decidir si le devuelve algo:
`plan_a_mano` guarda quién lo activó, cuándo y el texto que se lee en el panel.

Aditiva, nullable e idempotente: si la columna ya existe no hace nada.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = "090_pagos_plan_a_mano"
down_revision = "089_pagos_credito"
branch_labels = None
depends_on = None

_TABLA = "pagos"
_COLUMNA = "plan_a_mano"


def _columnas(bind) -> set:
    try:
        return {c["name"] for c in inspect(bind).get_columns(_TABLA)}
    except Exception:
        return set()


def upgrade() -> None:
    if _COLUMNA not in _columnas(op.get_bind()):
        op.add_column(_TABLA, sa.Column(_COLUMNA, sa.JSON(), nullable=True))


def downgrade() -> None:
    if _COLUMNA in _columnas(op.get_bind()):
        op.drop_column(_TABLA, _COLUMNA)
