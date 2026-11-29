"""La revisión diaria de los enlaces oficiales del catálogo · S5-31.

## Por qué existe

Verónica preguntó (26-11 [01:08:54]) si el catálogo se va a desactualizar cuando
una universidad cierre un programa, y se le respondió que el sistema lo va
revisando de forma escalonada. No existía: las 48.768 filas de
`programas_investigados` se cargaron una vez (15-09) y nadie volvía a mirarlas.

## Qué hace y qué NO hace

Cada día `scripts/revisar_enlaces_catalogo.py` toma unas cientos de filas (las
nunca revisadas primero, después las más viejas) y pide su `url_fuente`. Sin IA:
cero costo de API.

- **Una página que responde no prueba que el programa exista**: hay sitios que
  sirven la portada para cualquier ruta (ver `ProgramaInvestigado.confianza`).
  Lo que sí dice algo es la CAÍDA: un 404/410, o una redirección a la portada.
- **Nunca se desactiva nada solo.** Con 2 caídas seguidas el programa queda
  "posiblemente cerrado": se avisa en el panel y deja de llegarle al
  recomendador. Desactivarlo es una decisión de la agencia.
- **Un 403, un 500 o un timeout no cuentan como caída**: muchos sitios
  bloquean a quien no es un navegador, y un servidor caído un día no es un
  programa cerrado. Se registra como `sin_respuesta` y no mueve el contador.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional, Tuple
from urllib.parse import urlparse

VIVO = "vivo"
CAIDO = "caido"
PORTADA = "portada"
SIN_RESPUESTA = "sin_respuesta"

# Dos seguidas: una sola puede ser un despliegue a medias del sitio.
CAIDAS_PARA_CERRADO = 2

CAIDAS = {CAIDO, PORTADA}

# Lo que cuenta como "el programa ya no está ahí".
CODIGOS_DE_CAIDA = {404, 410}

TIMEOUT_S = 10.0
# Sin datos de la agencia ni de nadie: un nombre genérico, como pide la regla de
# privacidad del proyecto para clientes automáticos.
USER_AGENT = "Mozilla/5.0 (compatible; MentoringCatalogo/1.0; revision de enlaces)"


def _es_portada(url_pedida: str, url_final: str) -> bool:
    """¿Una ruta concreta terminó redirigiendo a la raíz del sitio?

    Es la forma en que muchos sitios dicen "eso ya no existe" sin devolver 404.
    """
    pedida, final = urlparse(url_pedida), urlparse(url_final)
    ruta_pedida = pedida.path.strip("/")
    ruta_final = final.path.strip("/")
    return bool(ruta_pedida) and ruta_final in ("", "index.html", "index.php", "home", "en")


def clasificar(codigo: Optional[int], url_pedida: str, url_final: Optional[str]) -> str:
    if codigo is None:
        return SIN_RESPUESTA
    if codigo in CODIGOS_DE_CAIDA:
        return CAIDO
    if 200 <= codigo < 400:
        if url_final and _es_portada(url_pedida, url_final):
            return PORTADA
        return VIVO
    return SIN_RESPUESTA


def revisar(url: str, cliente) -> Tuple[str, Optional[int]]:
    """(estado, código HTTP) · `cliente` es un `httpx.Client`.

    HEAD primero (no baja la página); si el sitio no lo acepta, GET.
    """
    try:
        r = cliente.head(url, follow_redirects=True)
        if r.status_code in (403, 405, 501):
            r = cliente.get(url, follow_redirects=True)
        return clasificar(r.status_code, url, str(r.url)), r.status_code
    except Exception:
        return SIN_RESPUESTA, None


def registrar(fila, estado: str, codigo: Optional[int], ahora: Optional[datetime] = None) -> None:
    """Escribe el resultado en la fila y lleva el contador de caídas seguidas."""
    fila.enlace_revisado_en = ahora or datetime.utcnow()
    fila.enlace_estado = estado
    fila.enlace_codigo_http = codigo
    previas = fila.enlace_caidas_seguidas or 0
    if estado in CAIDAS:
        fila.enlace_caidas_seguidas = previas + 1
    elif estado == VIVO:
        fila.enlace_caidas_seguidas = 0
    # SIN_RESPUESTA: no se sabe nada nuevo, el contador se queda como estaba.


def posiblemente_cerrado(caidas_seguidas: Optional[int]) -> bool:
    return (caidas_seguidas or 0) >= CAIDAS_PARA_CERRADO
