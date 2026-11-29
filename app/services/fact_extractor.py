"""Extractor de hechos del perfilador · lo que dijo la persona → campos validados.

El bot conversa en texto libre (decisión de producto de JP: nada de chips ni
botones). Eso deja un punto único de fallo entre lo que la persona escribe y los
campos que alimentan el journey, el CRM y el dossier — si aquí se cuela un valor
inventado, `seed_answers_from_onboarding` lo siembra sin saberlo.

Cuatro cosas contienen ese riesgo, y ninguna es buena fe:

1. **Tool use forzado** (`ai_client.call_claude_tool`) · el modelo no puede
   responder prosa, y el `input` llega parseado por el SDK.
2. **Validación contra el vocabulario de la plataforma** · un valor que no esté
   en las opciones canónicas de `perfilador_typeform` NO se escribe. Se descarta
   y el hecho vuelve a la lista de faltantes.
3. **Umbral de confianza** · `baja` no se persiste, aunque el modelo la proponga.
4. **Confirmación conversacional** · el motor refleja lo entendido antes de
   cerrar, y lo que la persona corrija pisa lo extraído.

La regla de fondo: **ante la duda no se escribe nada**. Que se vuelva a preguntar
es barato; que el perfil afirme algo que la persona nunca dijo, no.
"""
from __future__ import annotations

import logging
import re
import unicodedata
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.orm import Session as DBSession

from app.config import get_settings
from app.core.ai_client import call_claude_tool, load_prompt, partir_prompt
from app.data import perfilador_typeform
from app.data.perfilador_typeform import HECHOS, Hecho, get_hecho

# El extractor sirve a DOS conversaciones con catálogos distintos: el perfilador
# comercial (`perfilador_typeform`) y el onboarding de la plataforma
# (`onboarding_hechos`). Se parametriza en vez de duplicarse porque aquí vive el
# riesgo real —escribir en el perfil un valor que la persona nunca dijo— y ese
# blindaje (tool use forzado, validación contra el vocabulario canónico, umbral
# de confianza) tiene que ser el mismo para las dos. Duplicarlo garantizaría que
# una de las copias se quede atrás.
#
# Por defecto es el catálogo comercial, así que el bot que ya funciona no cambia.
from app.services.ai_usage_service import record_ai_usage

logger = logging.getLogger(__name__)

PROMPT_NAME = "bot_extractor"
PROMPT_VERSION = "bot_extractor_v1"
FEATURE = "bot_extraccion"

# `baja` nunca se persiste · ver punto 3 del docstring.
CONFIANZA_ACEPTADA = {"alta", "media"}

# Tope por campo de texto libre. Mismo criterio que la auditoría R5 aplicó a las
# respuestas de voz: sin tope, un mensaje larguísimo infla todos los prompts que
# después reciben este contexto.
MAX_TEXTO = 600

# Sí/no en las formas en que la gente realmente responde. Se comparan plegados
# (`plegar`), así que "Sí" y "si" son lo mismo. S5-08 · con las formas del
# inglés, para el estudiante de intercambio que contesta "yeah" o "nope".
_VERDADERO = {"true", "si", "yes", "y", "1", "claro", "correcto",
              "yeah", "yep", "yup", "sure", "of course", "correct"}
_FALSO = {"false", "no", "n", "0", "nunca", "negativo",
          "nope", "nah", "never", "not really"}

# S5-08 · un entero con su sufijo ordinal: "11th", "11°", "2009". Solo el
# número; "11th grade" no es un entero, eso lo resuelve el sinónimo del grado.
_ENTERO = re.compile(r"(\d{1,4})\s*(st|nd|rd|th|o|a)?")


def _tool_schema(catalogo=perfilador_typeform) -> Dict[str, Any]:
    """Schema del tool call · **estable entre turnos, a propósito**.

    El enum de `id` lista TODOS los hechos, no solo los que faltan. Es tentador
    acotarlo a los pendientes para guiar al modelo, pero las definiciones de
    tools se renderizan en la posición 0 del prompt: si cambian entre turnos,
    invalidan la caché de todo lo que va después. Cuáles faltan se dice en el
    prompt, que va después y puede cambiar barato.
    """
    return {
        "type": "object",
        "properties": {
            "hechos": {
                "type": "array",
                "description": "Un elemento por hecho que la persona dijo en este mensaje.",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {
                            "type": "string",
                            "enum": [h.id for h in catalogo.HECHOS],
                            "description": "Cuál de los hechos del catálogo se está registrando.",
                        },
                        "valor": {
                            "type": "string",
                            "description": (
                                "El valor, como código de las opciones cuando el hecho "
                                "tiene opciones. Vacío si el hecho admite varios."
                            ),
                        },
                        "valores": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Solo para hechos que admiten varios valores.",
                        },
                        "confianza": {
                            "type": "string",
                            "enum": ["alta", "media", "baja"],
                            "description": "Qué tan explícito fue lo que dijo la persona.",
                        },
                    },
                    "required": ["id", "confianza"],
                },
            }
        },
        "required": ["hechos"],
    }


def _catalogo_para_prompt(catalogo=perfilador_typeform) -> str:
    """Los hechos y sus opciones, en el formato que lee el extractor."""
    lineas: List[str] = []
    for hecho in catalogo.HECHOS:
        partes = [f"- `{hecho.id}` · {hecho.pregunta_typeform}"]
        if hecho.opciones:
            codigos = " · ".join(
                f"`{codigo}` ({etiqueta})" for codigo, etiqueta in hecho.opciones.items()
            )
            partes.append(f"  opciones: {codigos}")
        elif hecho.tipo == "booleano":
            partes.append("  responde `true` o `false`")
        elif hecho.tipo == "entero":
            partes.append("  un número entero")
        if hecho.tipo == "multi":
            partes.append("  admite varios · usa `valores`")
        lineas.append("\n".join(partes))
    return "\n".join(lineas)


def _recolectado_para_prompt(recolectados: Dict[str, Any]) -> str:
    con_valor = {k: v for k, v in recolectados.items() if v is not None}
    if not con_valor:
        return "(nada todavía · es el primer mensaje)"
    return "\n".join(f"- `{k}`: {v}" for k, v in con_valor.items())


def normalizar_opcion(hecho: Hecho, crudo: str) -> Optional[str]:
    """Devuelve el código canónico, o None si no mapea limpiamente.

    Acepta el código exacto y también la etiqueta visible, porque el modelo a
    veces devuelve la que leyó en el catálogo. Lo que NO hace es adivinar por
    parecido: un valor que no está en las opciones se descarta, que es lo que
    impide que `budget` termine con un texto que `seed_answers_from_onboarding`
    no sabe traducir.

    Es pública porque la usa un tercer camino de entrada además de las dos
    conversaciones de este módulo: el texto libre del Journey
    (`journey_interprete`). Ahí el vocabulario canónico son las opciones de la
    pregunta —copy de la clienta— y el riesgo es el mismo: escribir en la
    sesión un valor que la persona nunca eligió. Reusar esta función es lo que
    garantiza que las tres puertas descarten igual.
    """
    if not hecho.opciones:
        return None
    valor = (crudo or "").strip()
    if not valor:
        return None
    if valor in hecho.opciones:
        return valor
    # S5-08 · se compara plegado (sin tildes, sin "°", sin puntos) para que
    # "Canada" sea "Canadá", "11°" sea "11" y "EE.UU." sea "EEUU". Y se miran
    # los `sinonimos` del hecho: las formas en inglés ("11th grade", "United
    # States") que devuelve el modelo cuando el estudiante le escribe en inglés.
    plegado = plegar(valor)
    for codigo, etiqueta in hecho.opciones.items():
        if plegado == plegar(codigo) or plegado == plegar(etiqueta):
            return codigo
    for alias, codigo in (hecho.sinonimos or {}).items():
        if plegado == plegar(alias) and codigo in hecho.opciones:
            return codigo
    # SB-05 · un presupuesto dicho como monto ("80 millones de pesos", "unos
    # 20 mil dólares") se ubica en su rango con la tasa de referencia. Sólo
    # para los hechos cuyas opciones son los rangos en dólares.
    if _ES_RANGO_DE_PRESUPUESTO <= set(hecho.opciones):
        return rango_de_presupuesto(valor)
    return None


# Los cuatro rangos en dólares que comparten `budget` (onboarding) e `inversion`
# (perfilador). Si un catálogo tiene estas cuatro claves, sus opciones son de
# presupuesto y un monto se puede ubicar.
_ES_RANGO_DE_PRESUPUESTO = {"under_5k", "5k_15k", "15k_30k", "over_30k"}

_MONEDAS_EN_TEXTO = (
    # El orden importa: "millones de dolares" es USD aunque diga "millones".
    ("USD", re.compile(r"\b(usd|us|dolar|dolares|dollars?|u\$s)\b")),
    ("EUR", re.compile(r"\b(eur|euros?)\b|€")),
    ("COP", re.compile(r"\b(cop|pesos?|millon(?:es)?|palos?|melones?)\b")),
)
_NUMERO = re.compile(r"\d+(?:[.,]\d+)*")
_MULTIPLICADOR = re.compile(r"^\s*(millon(?:es)?|palos?|melones?|mil|k|m)\b")


def _a_numero(crudo: str) -> Optional[float]:
    """'80.000.000' → 80e6 · '2,5' → 2.5 · '1.5' → 1.5 · '20,000' → 20000.

    En Colombia el punto separa miles y la coma decimales, pero la gente copia
    cifras en formato gringo. Regla que no adivina de más: un grupo de tres
    dígitos tras el separador es de miles; cualquier otro largo es decimal.
    """
    partes = re.split(r"[.,]", crudo)
    if len(partes) == 1:
        return float(partes[0])
    if all(len(p) == 3 for p in partes[1:]):
        return float("".join(partes))
    if len(partes) == 2:
        return float(f"{partes[0]}.{partes[1]}")
    return None


def monto_en_usd(texto: str) -> Optional[float]:
    """El monto más alto que dijo la persona, en dólares · o `None`.

    Se toma el más alto porque lo que se guarda es un techo: "entre 50 y 80
    millones" es un techo de 80. Sin moneda explícita sólo se interpreta una
    cifra de un millón o más (eso son pesos: nadie presupuesta un millón de
    dólares para estudiar); "5.000" a secas puede ser cualquier cosa y no se
    adivina.
    """
    # No se usa `plegar`: borra puntos y comas, y "2,5 millones" pasaría a
    # ser 25 millones. Aquí sólo se quitan tildes y mayúsculas.
    plano = "".join(
        c for c in unicodedata.normalize("NFKD", texto or "")
        if not unicodedata.combining(c)
    ).casefold()
    moneda = None
    for codigo, patron in _MONEDAS_EN_TEXTO:
        if patron.search(plano):
            moneda = codigo
            break

    montos: List[float] = []
    for m in _NUMERO.finditer(plano):
        numero = _a_numero(m.group(0))
        if numero is None:
            continue
        mult = _MULTIPLICADOR.match(plano[m.end():])
        if mult:
            palabra = mult.group(1)
            numero *= 1_000 if palabra in ("mil", "k") else 1_000_000
        montos.append(numero)
    if not montos:
        return None
    techo = max(montos)
    if moneda is None:
        if techo < 1_000_000:
            return None
        moneda = "COP"

    from app.data.costos_referencia import convertir

    return convertir(techo, moneda, "USD")


def rango_de_presupuesto(texto: str) -> Optional[str]:
    """El código del rango (`under_5k`…`over_30k`) para un monto dicho en texto."""
    usd = monto_en_usd(texto)
    if usd is None or usd <= 0:
        return None
    if usd < 5_000:
        return "under_5k"
    if usd <= 15_000:
        return "5k_15k"
    if usd <= 30_000:
        return "15k_30k"
    return "over_30k"


def plegar(texto: str) -> str:
    """Forma comparable de un valor · minúsculas, sin tildes ni signos sueltos.

    S5-08 · es lo que permite tratar como iguales "Canadá"/"Canada" o
    "11°"/"11" sin adivinar nada: sólo quita lo que no cambia el significado.
    El guion bajo NO se toca a propósito: "high school" en inglés es colegio en
    general, y volverlo `high_school` (11°) sería inventar el grado.
    """
    sin_tildes = "".join(
        c for c in unicodedata.normalize("NFKD", texto or "")
        if not unicodedata.combining(c)
    )
    limpio = re.sub(r"[°º.,;:!¡?¿\"]", "", sin_tildes.casefold())
    return re.sub(r"\s+", " ", limpio).strip()


def _coercionar(hecho: Hecho, item: Dict[str, Any]) -> Optional[Any]:
    """Convierte lo que devolvió el modelo al tipo del hecho · None = descartar."""
    crudo = item.get("valor")
    crudos_lista = item.get("valores")

    if hecho.tipo == "multi":
        candidatos = crudos_lista if isinstance(crudos_lista, list) else []
        if not candidatos and isinstance(crudo, str) and crudo.strip():
            candidatos = [crudo]
        validos: List[str] = []
        for candidato in candidatos:
            if not isinstance(candidato, str):
                continue
            codigo = normalizar_opcion(hecho, candidato)
            # De-dup conservando el orden en que los mencionó.
            if codigo and codigo not in validos:
                validos.append(codigo)
        return validos or None

    # Un hecho de TEXTO que llega como lista en `valores`. Lo hace Haiku 5.5 (el
    # extractor desde 2026-11-27) cuando la persona cuenta dos cosas: "soy
    # organizada y explico bien" llegaba como ["Soy organizada", "Explico bien
    # las cosas"] con `valor` vacío, se descartaba, y Hopper le volvía a
    # preguntar en qué era buena. En texto libre no hay vocabulario que validar:
    # se unen. (Para `opcion` NO se hace: ahí elegir entre dos valores es adivinar.)
    if (hecho.tipo == "texto" and (not isinstance(crudo, str) or not crudo.strip())
            and isinstance(crudos_lista, list)):
        crudo = ", ".join(str(x).strip() for x in crudos_lista if str(x).strip())

    if not isinstance(crudo, str) or not crudo.strip():
        return None
    valor = crudo.strip()

    if hecho.tipo == "opcion":
        return normalizar_opcion(hecho, valor)

    if hecho.tipo == "booleano":
        plegado = plegar(valor)
        if plegado in _VERDADERO:
            return True
        if plegado in _FALSO:
            return False
        return None

    if hecho.tipo == "entero":
        m = _ENTERO.fullmatch(plegar(valor))
        return int(m.group(1)) if m else None

    return valor[:MAX_TEXTO]


def extraer(
    mensaje: str,
    recolectados: Dict[str, Any],
    *,
    session_id: str,
    db: Optional[DBSession] = None,
    catalogo=perfilador_typeform,
    pregunta_previa: Optional[str] = None,
) -> Tuple[Dict[str, Any], List[str]]:
    """Extrae los hechos del último mensaje de la persona.

    Args:
        mensaje: lo que acaba de escribir.
        recolectados: lo que ya se tiene · el modelo no lo repite salvo corrección.
        session_id: para el tracking M-001 y los logs.
        db: sesión para `record_ai_usage`. Sin ella no se registra consumo.
        catalogo: módulo con `HECHOS` y `get_hecho` · por defecto el perfilador
            comercial. El onboarding pasa `app.data.onboarding_hechos`.
        pregunta_previa: lo último que le preguntó el bot, si se sabe.

            S5-01 · Sprint 5 (2026-11-26). Sin esto el extractor recibía "11" o
            "2009" a secas y no tenía cómo saber que eran el grado y el año de
            nacimiento: se abstenía —que es lo correcto ante la duda— y el bot
            volvía a preguntarlo. A Sandra le preguntó el grado cuatro veces.
            Con la pregunta al lado, la respuesta corta deja de ser ambigua.

    Returns:
        (hechos_validos, descartados). `hechos_validos` ya viene con las claves
        y los códigos del catálogo, listo para mezclar con lo recolectado.
        `descartados` son ids que el modelo propuso y no pasaron validación —
        se devuelven para poder depurar sin leer logs.
    """
    # Costos (2026-11-27) · el prompt se parte en dos: instrucciones + catálogo +
    # reglas, que son idénticas en cada llamada, van cacheadas; lo de esta
    # persona (lo registrado, la pregunta, su mensaje) va aparte.
    #
    # El MODELO es el de redacción (Sonnet), no el de extracción (Haiku), a
    # propósito. Se probó Haiku el mismo día: en un recorrido real del
    # onboarding, "Que soy organizada y explico bien las cosas" no quedó como
    # fortaleza y Hopper la volvió a preguntar tres veces — la queja #1 de
    # Verónica (S5-01). Medido en ese caso: Haiku 8/10, Sonnet 10/10. Con la
    # caché, Sonnet cuesta ~0,16 centavos de dólar por extracción: no vale el
    # riesgo de que el estudiante sienta que no lo escuchan.
    fijo, variable = partir_prompt(load_prompt(PROMPT_NAME))
    fijo = fijo.replace("{catalogo}", _catalogo_para_prompt(catalogo))
    prompt = (
        variable.replace("{ya_recolectado}", _recolectado_para_prompt(recolectados))
        .replace("{pregunta_previa}", (pregunta_previa or "").strip()[:MAX_TEXTO]
                 or "(no hay · es el primer mensaje o no se sabe)")
        .replace("{mensaje}", mensaje)
    )

    salida, meta = call_claude_tool(
        prompt,
        prompt_fijo=fijo,
        model=get_settings().ai_model,
        tool_name="registrar_hechos",
        tool_description=(
            "Registra los hechos que la persona dijo en su último mensaje. "
            "Solo lo que dijo — nunca lo que probablemente quiso decir."
        ),
        input_schema=_tool_schema(catalogo),
        session_id=session_id,
        feature=FEATURE,
        temperature=0.0,
        prompt_version=PROMPT_VERSION,
    )

    # M-001 · se registra también el intento fallido (tokens None), para que el
    # panel de costos vea los errores y no solo los éxitos.
    if db is not None:
        record_ai_usage(
            db,
            provider="anthropic",
            model=meta.get("model"),
            feature=FEATURE,
            tokens_input=meta.get("tokens_input"),
            tokens_output=meta.get("tokens_output"),
            latency_ms=meta.get("latency_ms"),
        )

    if salida is None:
        # Sin extracción no se inventa nada: el motor repreguntará.
        return {}, []

    validos: Dict[str, Any] = {}
    descartados: List[str] = []

    for item in salida.get("hechos") or []:
        if not isinstance(item, dict):
            continue
        hecho_id = item.get("id")
        # Del catalogo que se este usando · con el global se validaria contra
        # el vocabulario equivocado y se descartaria TODO lo del onboarding.
        hecho = catalogo.get_hecho(hecho_id) if isinstance(hecho_id, str) else None
        if hecho is None:
            descartados.append(str(hecho_id))
            continue
        if item.get("confianza") not in CONFIANZA_ACEPTADA:
            descartados.append(hecho.id)
            continue
        valor = _coercionar(hecho, item)
        if valor is None:
            descartados.append(hecho.id)
            continue
        validos[hecho.id] = valor

    if descartados:
        logger.info(
            "bot_extractor descartó hechos",
            extra={
                "session_id": session_id,
                "descartados": descartados,
                "aceptados": list(validos.keys()),
            },
        )

    return validos, descartados
