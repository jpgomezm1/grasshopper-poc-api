"""El PDF del informe se guarda en la base · `reports.pdf_bytes`.

Revision ID: 085_pdf_en_la_base
Revises: 084_tipo_de_organizacion

S5-12 · Sprint 5 (2026-11-27). En producción `STORAGE_BACKEND=stub`: el PDF
vivía solo en la memoria del servidor y el enlace de descarga era
`https://stub.local/…`, que no existe. "Descargar PDF" y "Enviar por correo"
fallaban (validación del 26-11). Decisión de JP: guardar el PDF en la base y
servirlo desde el backend; solo se conserva el del último informe de cada
estudiante.

Una columna nullable: las filas viejas quedan en NULL. Aditiva e idempotente.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = "085_pdf_en_la_base"
down_revision = "084_tipo_de_organizacion"
branch_labels = None
depends_on = None


def _columnas(bind) -> set:
    try:
        return {c["name"] for c in inspect(bind).get_columns("reports")}
    except Exception:
        return set()


def upgrade() -> None:
    if "pdf_bytes" not in _columnas(op.get_bind()):
        op.add_column("reports", sa.Column("pdf_bytes", sa.LargeBinary(), nullable=True))


def downgrade() -> None:
    if "pdf_bytes" in _columnas(op.get_bind()):
        op.drop_column("reports", "pdf_bytes")
