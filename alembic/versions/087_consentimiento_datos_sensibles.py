"""Consentimiento expreso para datos sensibles · SB-02.

Revision ID: 087_consentimiento_datos_sensibles
Revises: 086_revision_de_enlaces

SB-02 · diagnóstico de Sebastián (23-11): *"Consentimiento expreso para datos
sensibles (ficha clínica, bienestar, psicometría)… es lo primero que pregunta un
rector o un comité de datos."* La Ley 1581/2012 (art. 6) y el Decreto 1377/2013
piden que la autorización para datos sensibles sea explícita, separada de la
general, e informando que responder es facultativo. Hasta hoy sólo existía la
autorización general del registro.

En `users` (el estado vigente, que es lo que consultan los candados):
  · consent_sensitive_data_at          · cuándo se otorgó (NULL = no otorgado)
  · consent_sensitive_data_version     · qué versión del texto se aceptó
  · consent_sensitive_data_by          · 'titular' | 'representante'
  · consent_sensitive_data_declined_at · dijo "no" de forma expresa (para no
                                         volver a insistirle; NO es una negativa
                                         permanente, la puede cambiar)

En `consent_audit_log`:
  · granted_by · quién dio el paso en esa fila. Antes no hacía falta porque el
    único que firmaba por otro era el acudiente, y eso ya lo decía el evento.

Todo nullable: las filas previas quedan en NULL = sin autorización, que es
justo lo que son. Aditiva e idempotente, como 05x-086.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = "087_consentimiento_datos_sensibles"
down_revision = "086_revision_de_enlaces"
branch_labels = None
depends_on = None

COLUMNAS = {
    "users": (
        ("consent_sensitive_data_at", sa.DateTime()),
        ("consent_sensitive_data_version", sa.String(20)),
        ("consent_sensitive_data_by", sa.String(20)),
        ("consent_sensitive_data_declined_at", sa.DateTime()),
    ),
    "consent_audit_log": (("granted_by", sa.String(20)),),
}


def _columnas(bind, tabla: str) -> set:
    try:
        return {c["name"] for c in inspect(bind).get_columns(tabla)}
    except Exception:
        return set()


def upgrade() -> None:
    bind = op.get_bind()
    for tabla, columnas in COLUMNAS.items():
        existentes = _columnas(bind, tabla)
        for nombre, tipo in columnas:
            if nombre not in existentes:
                op.add_column(tabla, sa.Column(nombre, tipo, nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    for tabla, columnas in COLUMNAS.items():
        existentes = _columnas(bind, tabla)
        for nombre, _ in columnas:
            if nombre in existentes:
                op.drop_column(tabla, nombre)
