"""Marca Mentoring · fuente única para lo que se imprime desde el backend.

Los PDF y los correos no pueden leer los tokens CSS del frontend, así que
cada superficie tenía su propia paleta a mano. Terminaron siendo tres
paletas distintas y ninguna era la de la marca vigente: el reporte y los
correos corrían un morado del POC, la hoja de vida el lima/azul viejo y el
informe clínico un verde esmeralda propio.

Este módulo existe para que eso no vuelva a pasar: los valores salen del
manual (`docs/Marca/2026-12 Key Visual/`) y cualquier plantilla del backend
los importa de aquí. Si cambia la marca, se cambia en este archivo y en
`journey-compass/src/index.css`, que son los dos únicos sitios.

Nota sobre las fuentes: WeasyPrint no descarga nada de internet, así que los
archivos viven en `app/templates/static/fonts/` y se referencian relativos al
`base_url` (= `app/templates`) que le pasan los servicios de PDF.
"""

# --- Paleta (Key Visual 2026 · lámina 2) -------------------------------------
#
# El reparto es el del logo: letras índigo, brújula magenta. Magenta para lo que
# se toca, índigo para titulares, rótulos y enlaces. El naranja, el crema y
# Satoshi eran del manual de agosto y ya no son de la marca. Nada de lima
# (#C8D400): es de Grasshopper, la marca madre.

MAGENTA = "#BB388B"        # acciones (botones) · blanco encima 5,18:1
MAGENTA_TENUE = "#FBEFF6"  # fondo de chips y cajas de acento
MAGENTA_CLARO = "#F4C3E0"  # bordes sobre MAGENTA_TENUE

INDIGO = "#47368C"         # titulares, rótulos y enlaces · 9,66:1 sobre blanco
INDIGO_TENUE = "#EEECF8"
INDIGO_CLARO = "#CFC7E6"

FONDO = "#F8FAFC"          # gris frío de las láminas
TINTA = "#1D1736"          # texto
GRIS = "#545167"           # texto secundario
BORDE = "#D7DFEA"
BLANCO = "#FFFFFF"

# --- Logo en los correos -----------------------------------------------------
#
# En texto y no en imagen: los correos van sin imágenes remotas a propósito (ver
# `outreach_sender._html`). El endoso "by grasshopper" va siempre.
MARCA_CORREO = (
    f'<p style="margin:0 0 20px 0;font-size:22px;line-height:1.1;font-weight:700;'
    f'letter-spacing:0.02em;color:{INDIGO};">MENT<span style="color:{MAGENTA};">O</span>RING'
    f'<br><span style="font-size:12px;font-weight:400;letter-spacing:0;color:#606060;">'
    f'by grasshopper</span></p>'
)

# --- Tipografía --------------------------------------------------------------

TITULARES = "'Outfit', 'Lato', Arial, sans-serif"
CUERPO = "'Lato', 'Helvetica Neue', Arial, sans-serif"

FONT_FACE_CSS = """
@font-face {
  font-family: 'Outfit';
  src: url('static/fonts/Outfit-500.ttf') format('truetype');
  font-weight: 500;
  font-style: normal;
}
@font-face {
  font-family: 'Outfit';
  src: url('static/fonts/Outfit-700.ttf') format('truetype');
  font-weight: 700;
  font-style: normal;
}
@font-face {
  font-family: 'Lato';
  src: url('static/fonts/Lato-Regular.ttf') format('truetype');
  font-weight: 400;
  font-style: normal;
}
@font-face {
  font-family: 'Lato';
  src: url('static/fonts/LATO-HEAVY.TTF') format('truetype');
  font-weight: 700;
  font-style: normal;
}
"""
