"""La revisión diaria de los enlaces del catálogo · `programas_investigados`.

Revision ID: 086_revision_de_enlaces
Revises: 085_pdf_en_la_base

S5-31 · Sprint 5 (2026-11-28). En la reunión del 26-11 se le dijo a Verónica que
el catálogo se actualiza de forma escalonada; en producción no existía: las
48.768 filas se cargaron una vez (15-09) y nadie volvía a mirarlas. Decisión de
JP: una revisión diaria de los enlaces oficiales (`scripts/revisar_enlaces_catalogo.py`).

Cuatro columnas nullable: lo no revisado queda en NULL. Aditiva e idempotente.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = "086_revision_de_enlaces"
down_revision = "085_pdf_en_la_base"
branch_labels = None
depends_on = None

TABLA = "programas_investigados"

COLUMNAS = (
    ("enlace_revisado_en", sa.DateTime()),
    ("enlace_estado", sa.String(20)),
    ("enlace_codigo_http", sa.Integer()),
    ("enlace_caidas_seguidas", sa.Integer()),
)


def _columnas(bind) -> set:
    try:
        return {c["name"] for c in inspect(bind).get_columns(TABLA)}
    except Exception:
        return set()


def upgrade() -> None:
    existentes = _columnas(op.get_bind())
    for nombre, tipo in COLUMNAS:
        if nombre not in existentes:
            op.add_column(TABLA, sa.Column(nombre, tipo, nullable=True))
    # Lo que la revisión diaria toma primero: lo nunca revisado y lo más viejo.
    indices = {i["name"] for i in inspect(op.get_bind()).get_indexes(TABLA)}
    if "ix_programas_investigados_enlace_revisado_en" not in indices:
        op.create_index(
            "ix_programas_investigados_enlace_revisado_en", TABLA, ["enlace_revisado_en"]
        )


def downgrade() -> None:
    indices = {i["name"] for i in inspect(op.get_bind()).get_indexes(TABLA)}
    if "ix_programas_investigados_enlace_revisado_en" in indices:
        op.drop_index("ix_programas_investigados_enlace_revisado_en", table_name=TABLA)
    existentes = _columnas(op.get_bind())
    for nombre, _ in COLUMNAS:
        if nombre in existentes:
            op.drop_column(TABLA, nombre)
