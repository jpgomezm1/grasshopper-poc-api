"""El diseño de TODOS los correos de Mentoring · una sola plantilla.

Había cinco plantillas parecidas y seis correos sin ninguna (la autorización del
acudiente, los del plan y los avisos al equipo salían como texto suelto). Un
correo nuevo se arma con `armar()`, nunca con HTML propio:
`tests/test_plantilla_correo.py` lo vigila.

Reglas de los clientes de correo: estilo en línea, tablas para el ancho (Outlook)
y sin imágenes remotas (media bandeja las bloquea). El degradado lleva un índigo
sólido de respaldo, con texto blanco en los dos.

Los textos de `titulo`, `datos`, `lista`, `boton` y `resumen` se escapan aquí.
`parrafos`, `cierre` y `pie` llegan ya escapados, porque pueden traer <b> o enlaces.
"""
from __future__ import annotations

from html import escape
from typing import Any, Iterable, Optional, Tuple

from app.services import brand

TITULARES = "Outfit,Lato,Helvetica,Arial,sans-serif"
CUERPO = "Lato,Helvetica,Arial,sans-serif"

_CABECERA = (
    f'<td bgcolor="{brand.INDIGO}" style="background-color:{brand.INDIGO};'
    f"background-image:linear-gradient(100deg,{brand.INDIGO} 35%,{brand.MAGENTA});"
    f'padding:24px 32px;border-radius:24px 24px 0 0;color:{brand.BLANCO};">'
    f'<p style="margin:0;font-family:{TITULARES};font-size:24px;line-height:1.1;font-weight:700;'
    f'letter-spacing:0.03em;color:{brand.BLANCO};">MENTORING</p>'
    f'<p style="margin:3px 0 0;font-size:13px;line-height:1.2;color:{brand.BLANCO};">by grasshopper</p></td>'
)


def armar(
    *,
    titulo: str,
    parrafos: Iterable[str] = (),
    datos: Iterable[Tuple[str, Any]] = (),
    lista: Iterable[str] = (),
    titulo_lista: Optional[str] = None,
    boton: Optional[str] = None,
    enlace: Optional[str] = None,
    mostrar_enlace: bool = False,
    cierre: Iterable[str] = (),
    pie: Optional[str] = None,
    resumen: Optional[str] = None,
) -> str:
    """El HTML completo. `resumen` es lo que se lee en la bandeja antes de abrir."""

    def parrafo(html: str) -> str:
        return f'<p style="margin:0 0 16px;font-size:16px;line-height:1.6;color:{brand.TINTA};">{html}</p>'

    partes = [
        f'<h1 style="margin:0 0 16px;font-family:{TITULARES};font-size:26px;line-height:1.2;'
        f'font-weight:700;color:{brand.INDIGO};">{escape(titulo)}</h1>'
    ]
    partes += [parrafo(p) for p in parrafos]

    filas = [(k, v) for k, v in datos if v not in (None, "")]
    if filas:
        partes.append(
            f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
            f'style="margin:0 0 20px;background:{brand.INDIGO_TENUE};border-radius:16px;"><tr>'
            f'<td style="padding:16px 20px;">'
            + "".join(
                f'<p style="margin:0 0 8px;font-size:15px;line-height:1.5;color:{brand.TINTA};">'
                f'<strong style="color:{brand.INDIGO};">{escape(k)}:</strong> {escape(str(v))}</p>'
                for k, v in filas
            )
            + "</td></tr></table>"
        )
    items = list(lista)
    if items:
        if titulo_lista:
            partes.append(parrafo(f'<strong style="color:{brand.INDIGO};">{escape(titulo_lista)}</strong>'))
        partes.append(
            f'<ul style="margin:0 0 20px;padding-left:22px;font-size:15px;line-height:1.6;color:{brand.TINTA};">'
            + "".join(f'<li style="margin:0 0 6px;">{escape(i)}</li>' for i in items)
            + "</ul>"
        )
    if boton and enlace:
        url = escape(enlace, quote=True)
        partes.append(
            f'<p style="margin:8px 0 24px;"><a href="{url}" style="display:inline-block;'
            f"background:{brand.MAGENTA};color:{brand.BLANCO};text-decoration:none;font-family:{TITULARES};"
            f'font-weight:700;font-size:16px;line-height:1.2;padding:16px 28px;border-radius:16px;">'
            f"{escape(boton)}</a></p>"
        )
        if mostrar_enlace:
            partes.append(
                f'<p style="margin:0 0 16px;font-size:13px;line-height:1.5;color:{brand.GRIS};">Si el botón no '
                f'abre, copia esta dirección en tu navegador:<br/><span style="word-break:break-all;">{url}</span></p>'
            )
    partes += [parrafo(p) for p in cierre]
    if pie:
        partes.append(
            f'<p style="margin:24px 0 0;padding-top:20px;border-top:1px solid {brand.BORDE};font-size:13px;'
            f'line-height:1.6;color:{brand.GRIS};">{pie}</p>'
        )

    previa = (
        f'<div style="display:none;max-height:0;overflow:hidden;opacity:0;">{escape(resumen)}</div>' if resumen else ""
    )
    return (
        '<!DOCTYPE html><html lang="es"><head><meta charset="utf-8"/>'
        '<meta name="viewport" content="width=device-width,initial-scale=1"/>'
        f"<title>{escape(titulo)}</title></head>"
        f'<body style="margin:0;padding:0;background:{brand.FONDO};">{previa}'
        f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" bgcolor="{brand.FONDO}" '
        f'style="background:{brand.FONDO};"><tr><td align="center" style="padding:32px 12px;">'
        f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
        f'style="max-width:560px;text-align:left;font-family:{CUERPO};color:{brand.TINTA};"><tr>{_CABECERA}</tr>'
        f'<tr><td bgcolor="{brand.BLANCO}" style="background:{brand.BLANCO};border:1px solid {brand.BORDE};'
        f'border-top:0;border-radius:0 0 24px 24px;padding:32px;">{"".join(partes)}</td></tr></table>'
        "</td></tr></table></body></html>"
    )
