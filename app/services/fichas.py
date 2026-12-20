"""Fichas verificadas · lo que se sabe de un programa y de una visa, con fuente y fecha.

Lo escribe el agente de investigación de la app de leads (`PUT /v1/asesoria/fichas/...`)
y lo leen el MCP de las asesoras y la propia app (`GET /v1/asesoria/programas/{id}` y
`/v1/asesoria/visas`). Ver los modelos `FichaPrograma` y `FichaVisa`.

Lo que se cuida aquí y no en el router:

- **Cada dato con su fuente.** Una ficha sin fuentes no se guarda: lo que no se puede
  rastrear hasta una página oficial no se le repite a una familia.
- **La vigencia la pone el servidor, con tope.** El que escribe puede pedir menos días,
  nunca más de `_TOPE_DIAS`: un requisito de visa de hace un año es peor que no tener
  ninguno, porque se lee como cierto.
- **El país se compara sin tildes.** El catálogo trae "Canadá" y "Canada", "España" y
  "Spain" no (ese caso lo resuelve `_ALIAS`).
"""
from __future__ import annotations

import unicodedata
from datetime import datetime, timedelta, timezone
from typing import Optional

#: Días que vale una ficha si quien la escribe no dice otra cosa.
DIAS_PROGRAMA = 120
#: Las visas cambian más seguido y por decreto: se refrescan antes.
DIAS_VISA = 45
#: El costo de vida se mueve con la inflación y el arriendo: medio año.
DIAS_CIUDAD = 180

#: De dónde se aceptan fotos. Solo bancos con licencia y crédito verificable: una foto
#: de cualquier web en una propuesta que se manda a una familia es un riesgo de derechos.
DOMINIOS_FOTOS = ("upload.wikimedia.org", "thumb.wikimedia.org", "images.unsplash.com")
_TOPE_DIAS = 365

#: Nombres en inglés que llegan del catálogo investigado o del agente.
_ALIAS = {
    "spain": "espana", "ireland": "irlanda", "united kingdom": "reino unido", "uk": "reino unido",
    "germany": "alemania", "france": "francia", "italy": "italia", "new zealand": "nueva zelanda",
    "united states": "estados unidos", "usa": "estados unidos", "eeuu": "estados unidos",
    "netherlands": "paises bajos", "switzerland": "suiza", "malta": "malta",
}


def clave_pais(pais: Optional[str]) -> str:
    base = unicodedata.normalize("NFKD", (pais or "").strip().lower())
    sin_tildes = "".join(c for c in base if not unicodedata.combining(c))
    return _ALIAS.get(sin_tildes, sin_tildes)


def sin_zona(v: datetime) -> datetime:
    """La base guarda UTC sin zona (como el resto del modelo) · una fecha con zona se pasa a UTC.

    Si no, comparar contra `utcnow()` lanza TypeError y la ficha tumba el detalle.
    """
    return v.astimezone(timezone.utc).replace(tzinfo=None) if v.tzinfo else v


def vigencia(desde: datetime, dias_pedidos: Optional[int], por_defecto: int) -> datetime:
    dias = por_defecto if not dias_pedidos or dias_pedidos <= 0 else min(dias_pedidos, _TOPE_DIAS)
    return desde + timedelta(days=dias)


def vigente(hasta: Optional[datetime], ahora: Optional[datetime] = None) -> bool:
    return hasta is not None and sin_zona(hasta) > (ahora or datetime.utcnow())
