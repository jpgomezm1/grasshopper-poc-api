"""Equipo · a quién pertenece una invitación y a qué grado va un mensaje.

Revision ID: 091_equipo
Revises: 090_pagos_plan_a_mano

Rediseño de los roles de equipo (2026-12-15):

- `invitations.student_user_id` y `relationship`: al invitar a un acudiente sin
  cuenta se perdía de qué estudiante era, así que al aceptar entraba a un panel
  vacío. `cohort_id`: la invitación masiva recibía el grupo y lo botaba.
- `school_mass_messages.grade`: el colegio les escribe a las familias de un grado.

Aditiva, nullable e idempotente: las columnas que ya existan no se tocan.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect
from sqlalchemy.dialects import postgresql

revision = "091_equipo"
down_revision = "090_pagos_plan_a_mano"
branch_labels = None
depends_on = None

# (tabla, columna, tipo, tabla a la que apunta)
_COLUMNAS = [
    ("invitations", "student_user_id", "uuid", "users"),
    ("invitations", "relationship", "texto", None),
    ("invitations", "cohort_id", "uuid", "cohorts"),
    ("school_mass_messages", "grade", "entero", None),
]


def _columnas(bind, tabla) -> set:
    try:
        return {c["name"] for c in inspect(bind).get_columns(tabla)}
    except Exception:
        return set()


def _tipo(bind, clave):
    if clave == "uuid":
        return postgresql.UUID(as_uuid=True) if bind.dialect.name == "postgresql" else sa.String(36)
    return sa.String(40) if clave == "texto" else sa.Integer()


def upgrade() -> None:
    bind = op.get_bind()
    for tabla, columna, clave, destino in _COLUMNAS:
        existentes = _columnas(bind, tabla)
        if not existentes or columna in existentes:
            continue
        op.add_column(tabla, sa.Column(columna, _tipo(bind, clave), nullable=True))
        # SQLite no sabe agregar una llave foránea a una tabla que ya existe.
        if destino and bind.dialect.name != "sqlite":
            op.create_foreign_key(
                f"fk_{tabla}_{columna}", tabla, destino, [columna], ["id"], ondelete="SET NULL"
            )


def downgrade() -> None:
    bind = op.get_bind()
    for tabla, columna, _clave, _destino in reversed(_COLUMNAS):
        if columna in _columnas(bind, tabla):
            op.drop_column(tabla, columna)
