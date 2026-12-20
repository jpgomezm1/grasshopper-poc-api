"""Fichas de ciudad · costo de vida, vida estudiantil y fotos con licencia.

Revision ID: 093_fichas_ciudad
Revises: 092_fichas

Para la propuesta que la asesora le manda a la familia (M4, 2026-12-20). Ver el
modelo `FichaCiudad`. Aditiva e idempotente: si la tabla existe no se toca.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect
from sqlalchemy.dialects.postgresql import UUID

revision = "093_fichas_ciudad"
down_revision = "092_fichas"
branch_labels = None
depends_on = None

_TABLA = "fichas_ciudad"


def _has_table(bind, name: str) -> bool:
    try:
        return name in inspect(bind).get_table_names()
    except Exception:
        return False


def upgrade() -> None:
    bind = op.get_bind()
    if _has_table(bind, _TABLA):
        return
    lista = lambda n: sa.Column(n, sa.JSON(), nullable=False, server_default="[]")  # noqa: E731
    op.create_table(
        _TABLA,
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("ciudad", sa.String(120), nullable=False),
        sa.Column("ciudad_clave", sa.String(120), nullable=False, index=True),
        sa.Column("pais", sa.String(80), nullable=False),
        sa.Column("pais_clave", sa.String(80), nullable=False, index=True),
        sa.Column("lat", sa.Float(), nullable=True),
        sa.Column("lon", sa.Float(), nullable=True),
        sa.Column("resumen", sa.Text(), nullable=True),
        sa.Column("moneda", sa.String(3), nullable=True),
        lista("costo_vida"),
        sa.Column("costo_total", sa.Text(), nullable=True),
        sa.Column("clima", sa.Text(), nullable=True),
        sa.Column("transporte", sa.Text(), nullable=True),
        sa.Column("comunidad", sa.Text(), nullable=True),
        sa.Column("seguridad", sa.Text(), nullable=True),
        lista("barrios"),
        lista("planes"),
        lista("fotos"),
        lista("advertencias"),
        lista("fuentes"),
        sa.Column("verificado_en", sa.DateTime(), nullable=False),
        sa.Column("vigente_hasta", sa.DateTime(), nullable=False, index=True),
        sa.Column("origen", sa.String(20), nullable=False, server_default="agente"),
        sa.Column("verificado_por", sa.String(120), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("ciudad_clave", "pais_clave", name="uq_fichas_ciudad"),
    )


def downgrade() -> None:
    if _has_table(op.get_bind(), _TABLA):
        op.drop_table(_TABLA)
