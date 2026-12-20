"""Fichas verificadas · requisitos de cada programa y visa por país.

Revision ID: 092_fichas
Revises: 091_equipo

El catálogo para asesoras (MCP, 2026-12-07) decía en cada respuesta que no
tenía requisitos, fechas ni visas. El agente de investigación de la app de
leads (2026-12-19) los trae de las páginas oficiales con fuente y fecha; estas
tablas los guardan para que el MCP y la app los reusen en vez de volver a
buscarlos. Ver los modelos `FichaPrograma` y `FichaVisa`.

Aditiva e idempotente: si una tabla ya existe no se toca.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect
from sqlalchemy.dialects.postgresql import UUID

revision = "092_fichas"
down_revision = "091_equipo"
branch_labels = None
depends_on = None


def _has_table(bind, name: str) -> bool:
    try:
        return name in inspect(bind).get_table_names()
    except Exception:
        return False


def _comunes():
    return [
        sa.Column("advertencias", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("fuentes", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("verificado_en", sa.DateTime(), nullable=False),
        sa.Column("vigente_hasta", sa.DateTime(), nullable=False, index=True),
        sa.Column("origen", sa.String(20), nullable=False, server_default="agente"),
        sa.Column("verificado_por", sa.String(120), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
    ]


def upgrade() -> None:
    bind = op.get_bind()
    if not _has_table(bind, "fichas_programa"):
        op.create_table(
            "fichas_programa",
            sa.Column("id", UUID(as_uuid=True), primary_key=True),
            sa.Column(
                "programa_id", UUID(as_uuid=True),
                sa.ForeignKey("programas_investigados.id", ondelete="CASCADE"),
                nullable=False, unique=True, index=True,
            ),
            sa.Column("resumen", sa.Text(), nullable=True),
            sa.Column("idioma", sa.Text(), nullable=True),
            sa.Column("requisitos", sa.JSON(), nullable=False, server_default="[]"),
            sa.Column("fechas", sa.JSON(), nullable=False, server_default="[]"),
            sa.Column("costos", sa.JSON(), nullable=False, server_default="[]"),
            *_comunes(),
        )
    if not _has_table(bind, "fichas_visa"):
        op.create_table(
            "fichas_visa",
            sa.Column("id", UUID(as_uuid=True), primary_key=True),
            sa.Column("pais", sa.String(80), nullable=False),
            sa.Column("pais_clave", sa.String(80), nullable=False, index=True),
            sa.Column("nacionalidad", sa.String(2), nullable=False, server_default="CO"),
            sa.Column("tipo", sa.String(200), nullable=True),
            sa.Column("resumen", sa.Text(), nullable=True),
            sa.Column("tiempo_tramite", sa.Text(), nullable=True),
            sa.Column("puede_trabajar", sa.Text(), nullable=True),
            sa.Column("fondos", sa.Text(), nullable=True),
            sa.Column("requisitos", sa.JSON(), nullable=False, server_default="[]"),
            *_comunes(),
            sa.UniqueConstraint("pais_clave", "nacionalidad", name="uq_fichas_visa_pais_nacionalidad"),
        )


def downgrade() -> None:
    bind = op.get_bind()
    for t in ("fichas_visa", "fichas_programa"):
        if _has_table(bind, t):
            op.drop_table(t)
