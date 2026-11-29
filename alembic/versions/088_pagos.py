"""Pagos de planes por la pasarela (simulada por ahora).

Revision ID: 088_pagos
Revises: 087_consentimiento_datos_sensibles

Pantalla de pago (JP, 2026-11-29): "hacer de una vez el screen de pago, todavía
con una pasarela simulada ya que todavía no la hemos escogido". Crea `pagos`
(ver el modelo `Pago`): un intento de cobro por fila, con quién paga, el
método, el estado y `simulado` para poder listar y revertir los simulados.

No guarda números de tarjeta: solo `ultimos4`.

Aditiva e idempotente: si la tabla ya existe no hace nada. No toca
`user_plans`; un pago aprobado le agrega filas desde el código.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect
from sqlalchemy.dialects.postgresql import UUID

revision = "088_pagos"
down_revision = "087_consentimiento_datos_sensibles"
branch_labels = None
depends_on = None

_TABLA = "pagos"


def _has_table(bind, name: str) -> bool:
    try:
        return name in inspect(bind).get_table_names()
    except Exception:
        return False


def upgrade() -> None:
    bind = op.get_bind()
    if _has_table(bind, _TABLA):
        return
    op.create_table(
        _TABLA,
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("user_id", UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("plan", sa.String(10), nullable=False),
        sa.Column("monto", sa.Integer(), nullable=False),
        sa.Column("moneda", sa.String(3), nullable=False, server_default="COP"),
        sa.Column("precio_provisional", sa.Boolean(), nullable=True),
        sa.Column("estado", sa.String(12), nullable=False, server_default="pendiente"),
        sa.Column("motivo", sa.String(255), nullable=True),
        sa.Column("proveedor", sa.String(30), nullable=False),
        sa.Column("referencia", sa.String(40), nullable=False, unique=True),
        sa.Column("referencia_proveedor", sa.String(120), nullable=True),
        sa.Column("metodo", sa.String(20), nullable=False),
        sa.Column("ultimos4", sa.String(4), nullable=True),
        sa.Column("pagador_tipo", sa.String(12), nullable=False),
        sa.Column("pagador_nombre", sa.String(200), nullable=True),
        sa.Column("pagador_correo", sa.String(255), nullable=True),
        sa.Column("simulado", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column(
            "user_plan_id", UUID(as_uuid=True), sa.ForeignKey("user_plans.id", ondelete="SET NULL"), nullable=True,
        ),
        sa.Column("creado_en", sa.DateTime(), nullable=False),
        sa.Column("actualizado_en", sa.DateTime(), nullable=True),
        sa.Column("aprobado_en", sa.DateTime(), nullable=True),
        sa.Column("revertido_en", sa.DateTime(), nullable=True),
    )
    op.create_index(f"ix_{_TABLA}_user_id", _TABLA, ["user_id"])


def downgrade() -> None:
    bind = op.get_bind()
    if _has_table(bind, _TABLA):
        op.drop_table(_TABLA)
