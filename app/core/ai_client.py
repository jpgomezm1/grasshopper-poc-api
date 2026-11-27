"""Anthropic Claude AI client wrapper."""

import time
import logging
from typing import Optional
from pathlib import Path

import anthropic
from anthropic import Anthropic

from app.config import get_settings

logger = logging.getLogger(__name__)

settings = get_settings()

# Initialize client
_client: Optional[Anthropic] = None


def get_client() -> Anthropic:
    """Get or create Anthropic client."""
    global _client
    if _client is None:
        _client = Anthropic(api_key=settings.anthropic_api_key)
    return _client


def classify_anthropic_error(e: Exception) -> str:
    """Clasifica una excepción del SDK de Anthropic en un `kind` estable.

    Fase C/B (B-050): permite que los servicios elijan un mensaje público
    por causa en lugar del genérico "no respondió". Devuelve uno de:

    - 'timeout'     · anthropic.APITimeoutError (se chequea antes que
                      connection porque es su subclase)
    - 'rate_limit'  · anthropic.RateLimitError (429)
    - 'connection'  · anthropic.APIConnectionError
    - 'server'      · APIStatusError con status_code >= 500
    - 'auth'        · APIStatusError 401/403
    - 'bad_request' · resto de 4xx
    - 'unknown'     · cualquier otra excepción
    """
    if isinstance(e, anthropic.APITimeoutError):
        return "timeout"
    if isinstance(e, anthropic.RateLimitError):
        return "rate_limit"
    if isinstance(e, anthropic.APIConnectionError):
        return "connection"
    if isinstance(e, anthropic.APIStatusError):
        status = getattr(e, "status_code", None)
        if status is None:
            return "unknown"
        if status >= 500:
            return "server"
        if status in (401, 403):
            return "auth"
        if 400 <= status < 500:
            return "bad_request"
        return "unknown"
    return "unknown"


def load_prompt(prompt_name: str) -> str:
    """Load a prompt template from the prompts directory."""
    prompt_path = Path(__file__).parent.parent / "prompts" / f"{prompt_name}.txt"
    if not prompt_path.exists():
        raise FileNotFoundError(f"Prompt template not found: {prompt_name}")
    return prompt_path.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# Costos · 2026-11-27
# ---------------------------------------------------------------------------
# Ninguna llamada usaba caché de prompt y todo iba al modelo de redacción
# (Sonnet), incluida la extracción de datos, que es clasificar. En un día de
# pruebas del onboarding se fueron ~7,7 millones de tokens de entrada, casi
# todos repitiendo las mismas instrucciones en cada turno.
#
# Dos herramientas, ambas opcionales para no tocar las llamadas que no las piden:
#  - `fijo` (system o prompt): la parte que NO cambia entre llamadas va primero
#    y se marca para caché. Leerla de caché cuesta ~10% del precio normal. El
#    mínimo para cachear es 1024 tokens en Sonnet 4.6 y 512 en Haiku 5.5: si la
#    parte fija es más corta, simplemente no se cachea (sin error).
#  - `model`: tareas mecánicas (extraer, reescribir) van al modelo de
#    extracción (Haiku 5.5, ~30 veces más barato que Sonnet 4.6).

CACHE = {"type": "ephemeral"}

# Los prompts que se cachean se parten con esta línea: lo de arriba no cambia
# entre llamadas (se cachea), lo de abajo sí. Todo lo que tenga {placeholders}
# que cambien por turno tiene que ir abajo, o la caché nunca acierta.
MARCA_VARIABLE = "<<<PARTE_VARIABLE>>>"


def partir_prompt(texto: str) -> tuple[str, str]:
    """(parte fija, parte variable) · sin marca, todo es variable (sin caché)."""
    if MARCA_VARIABLE not in texto:
        return "", texto
    fijo, variable = texto.split(MARCA_VARIABLE, 1)
    return fijo.rstrip() + "\n", variable.lstrip("\n")


def parametros_del_modelo(modelo: str, *, temperature: float, herramienta_forzada: bool = False) -> dict:
    """Lo que cambia según la generación del modelo · mismo criterio que `document_ai`.

    Claude Haiku 5.5 devuelve 400 si se le manda `temperature` distinta de la
    por defecto, y razona por defecto. Para extraer se baja el esfuerzo; con
    una herramienta forzada se apaga el razonamiento (permitido en Haiku 5.5 con
    esfuerzo `high` o menor), porque forzar la herramienta y razonar no van
    juntos.
    """
    if modelo.startswith("claude-haiku-5"):
        if herramienta_forzada:
            return {"thinking": {"type": "disabled"}, "output_config": {"effort": "low"}}
        return {"thinking": {"type": "adaptive"}, "output_config": {"effort": "low"}}
    return {"temperature": temperature}


def _con_fijo(fijo: Optional[str], variable: Optional[str]):
    """Arma un `system` (o un `content`) con la parte fija cacheada primero.

    Sin `fijo` devuelve `variable` tal cual (un str), que es exactamente lo que
    se mandaba antes: las llamadas que no usan caché no cambian.
    """
    if not fijo:
        return variable
    bloques = [{"type": "text", "text": fijo, "cache_control": CACHE}]
    if variable:
        bloques.append({"type": "text", "text": variable})
    return bloques


def _anotar_uso(metadata: dict, response) -> None:
    """Tokens y caché en la metadata · `tokens_input` sigue siendo lo NO cacheado."""
    usage = getattr(response, "usage", None)
    metadata["tokens_input"] = getattr(usage, "input_tokens", None)
    metadata["tokens_output"] = getattr(usage, "output_tokens", None)
    # Para verificar que la caché funciona: si `cache_read` queda en 0 turno tras
    # turno, algo en la parte fija está cambiando entre llamadas.
    metadata["cache_read_tokens"] = getattr(usage, "cache_read_input_tokens", None)
    metadata["cache_write_tokens"] = getattr(usage, "cache_creation_input_tokens", None)
    metadata["stop_reason"] = getattr(response, "stop_reason", None)


def call_claude_chat(
    messages: list[dict],
    system: str,
    session_id: str,
    feature: str,
    max_tokens: int = 1000,
    temperature: float = 0.6,
    system_fijo: Optional[str] = None,
    model: Optional[str] = None,
) -> tuple[Optional[str], dict]:
    """Llamada conversacional a Claude (historial multi-turno + system prompt).

    `system_fijo` (opcional) es la parte del system que no cambia entre turnos:
    va primero y se cachea; `system` queda como la parte que cambia. `model`
    (opcional) reemplaza al modelo por defecto · ver "Costos" arriba.

    Fase C pieza C (B-049) · chat real de Hop. A diferencia de
    :func:`call_claude` (un solo prompt user), acepta el historial completo
    como ``messages`` y un ``system`` separado, y devuelve también metadata
    (tokens/latencia) para el tracking M-001.

    Args:
        messages: lista de dicts {"role": "user"|"assistant", "content": str}.
        system: system prompt ya renderizado (va como ``system=`` del API).
        session_id: identificador para logging (usamos el user_id).
        feature: etiqueta de la feature para logging/tracking (ej. "hop_chat").
        max_tokens: tope de salida.
        temperature: temperatura de muestreo.

    Returns:
        (texto, metadata). ``texto`` es None si la llamada falló; metadata
        siempre incluye ``latency_ms`` y, en éxito, ``tokens_input``,
        ``tokens_output`` y ``stop_reason``. En error incluye ``error_kind``
        (vía :func:`classify_anthropic_error`). El detalle del error va SOLO
        a logs, nunca en metadata ni al usuario.
    """
    # max_retries=2 + timeout 45s: el SDK reintenta 429/5xx/conexión solo.
    client = get_client().with_options(max_retries=2, timeout=45.0)
    start_time = time.time()
    modelo = model or settings.ai_model
    metadata: dict = {"model": modelo, "feature": feature}

    try:
        response = client.messages.create(
            model=modelo,
            system=_con_fijo(system_fijo, system),
            messages=messages,
            max_tokens=max_tokens,
            **parametros_del_modelo(modelo, temperature=temperature),
        )
    except Exception as e:
        metadata["latency_ms"] = int((time.time() - start_time) * 1000)
        metadata["error_kind"] = classify_anthropic_error(e)
        logger.warning(
            "AI chat call failed",
            extra={
                "session_id": session_id,
                "feature": feature,
                "error_kind": metadata["error_kind"],
                "error": str(e),  # SOLO a logs
                "latency_ms": metadata["latency_ms"],
            },
        )
        return None, metadata

    metadata["latency_ms"] = int((time.time() - start_time) * 1000)
    _anotar_uso(metadata, response)

    if metadata["stop_reason"] == "max_tokens":
        logger.warning(
            "AI chat response truncated at max_tokens",
            extra={"session_id": session_id, "feature": feature, "max_tokens": max_tokens},
        )

    # Primer bloque con atributo .text (NO asumir content[0] · puede haber
    # bloques no-texto al inicio según el modelo/configuración).
    output_text: Optional[str] = None
    for block in getattr(response, "content", []) or []:
        text = getattr(block, "text", None)
        if text is not None:
            output_text = text
            break

    if output_text is None:
        metadata["error_kind"] = "empty_response"
        logger.warning(
            "AI chat call returned no text block",
            extra={"session_id": session_id, "feature": feature},
        )
        return None, metadata

    logger.info(
        "AI chat call successful",
        extra={
            "session_id": session_id,
            "feature": feature,
            "tokens_input": metadata["tokens_input"],
            "tokens_output": metadata["tokens_output"],
            "latency_ms": metadata["latency_ms"],
        },
    )
    return output_text, metadata


def call_claude_with_meta(
    prompt: str,
    *,
    session_id: str,
    feature: str,
    max_tokens: int = 2000,
    temperature: float = 0.3,
    prompt_version: Optional[str] = None,
    timeout: float = 120.0,
) -> tuple[Optional[str], dict]:
    """Llamada single-prompt robusta CON metadata (Fase C2).

    Es el reemplazo central de los clientes privados que recomendación y
    consolidación duplicaban (``_call_claude_for_*``): mismos knobs
    (max_tokens/temperature propios de cada tarea) + metadata para el
    tracking M-001, pero con la robustez de :func:`call_claude`:

    - ``with_options(timeout=..., max_retries=2)`` — los privados llamaban
      al SDK pelado (timeout default de 10 min, sin reintentos).
    - ``stop_reason == "max_tokens"`` se trata como fallo (estas funciones
      parsean JSON: un corte produce JSON truncado).
    - El texto sale del primer bloque con ``.text`` (no ``content[0]``).
    - Errores clasificados en ``metadata["error_kind"]`` (el detalle SOLO
      va a logs).

    Returns:
        (texto, metadata). metadata siempre trae ``model``/``feature`` (y
        ``prompt_version`` si se pasó); en éxito suma ``latency_ms``,
        ``tokens_input``, ``tokens_output`` y ``stop_reason``.
    """
    client = get_client().with_options(timeout=timeout, max_retries=2)
    start_time = time.time()
    metadata: dict = {"model": settings.ai_model, "feature": feature}
    if prompt_version is not None:
        metadata["prompt_version"] = prompt_version

    try:
        response = client.messages.create(
            model=settings.ai_model,
            max_tokens=max_tokens,
            temperature=temperature,
            messages=[{"role": "user", "content": prompt}],
        )
    except Exception as e:
        metadata["latency_ms"] = int((time.time() - start_time) * 1000)
        metadata["error_kind"] = classify_anthropic_error(e)
        logger.warning(
            "AI call with meta failed",
            extra={
                "session_id": session_id,
                "feature": feature,
                "error_kind": metadata["error_kind"],
                "error": str(e),  # SOLO a logs
                "latency_ms": metadata["latency_ms"],
            },
        )
        return None, metadata

    metadata["latency_ms"] = int((time.time() - start_time) * 1000)
    usage = getattr(response, "usage", None)
    metadata["tokens_input"] = getattr(usage, "input_tokens", None)
    metadata["tokens_output"] = getattr(usage, "output_tokens", None)
    metadata["stop_reason"] = getattr(response, "stop_reason", None)

    if metadata["stop_reason"] == "max_tokens":
        metadata["error_kind"] = "truncated"
        logger.error(
            "AI response truncated at max_tokens · treated as failure",
            extra={"session_id": session_id, "feature": feature, "max_tokens": max_tokens},
        )
        return None, metadata

    output_text: Optional[str] = None
    for block in getattr(response, "content", []) or []:
        text = getattr(block, "text", None)
        if text is not None:
            output_text = text
            break

    if output_text is None:
        metadata["error_kind"] = "empty_response"
        logger.error(
            "AI call returned no text block",
            extra={"session_id": session_id, "feature": feature},
        )
        return None, metadata

    logger.info(
        "AI call with meta successful",
        extra={
            "session_id": session_id,
            "feature": feature,
            "tokens_input": metadata["tokens_input"],
            "tokens_output": metadata["tokens_output"],
            "latency_ms": metadata["latency_ms"],
        },
    )
    return output_text, metadata


def call_claude_tool(
    prompt: str,
    *,
    tool_name: str,
    tool_description: str,
    input_schema: dict,
    session_id: str,
    feature: str,
    system: Optional[str] = None,
    max_tokens: int = 2000,
    temperature: float = 0.0,
    prompt_version: Optional[str] = None,
    timeout: float = 120.0,
    prompt_fijo: Optional[str] = None,
    model: Optional[str] = None,
) -> tuple[Optional[dict], dict]:
    """Extracción con forma garantizada · **tool use forzado**.

    `prompt_fijo` (opcional) va antes de `prompt` y se cachea junto con la
    definición de la herramienta (que se renderiza primero). `model` (opcional)
    reemplaza al modelo por defecto · ver "Costos" arriba.

    Devuelve el `input` del tool call como dict ya parseado por el SDK, en vez
    de texto que haya que pasar por :func:`app.core.ai_json.parse_ai_json`. El
    modelo no puede responder con prosa: `tool_choice` lo obliga a llamar la
    herramienta.

    **Por qué tool use y no `output_config.format`** (structured outputs, que
    el SDK 0.112 ya soporta): esa API está disponible en un conjunto acotado de
    modelos que **no incluye `claude-sonnet-4-6`**, que es el modelo por defecto
    de este proyecto (`app/config.py`). El tool use forzado funciona en todos y
    da la misma garantía de forma. Si algún día el default sube a un modelo que
    lo soporte, esto se puede migrar — pero no antes, o el extractor rompe en
    producción y no en los tests.

    ⚠️ El `input` viene **parseado por el SDK**. No hacer string matching sobre
    él: los modelos 4.6+ pueden escapar Unicode y barras distinto.

    Returns:
        (input_del_tool_call, metadata). Misma metadata que
        :func:`call_claude_with_meta`, para que el tracking M-001 sea idéntico.
    """
    client = get_client().with_options(timeout=timeout, max_retries=2)
    start_time = time.time()
    modelo = model or settings.ai_model
    metadata: dict = {"model": modelo, "feature": feature}
    if prompt_version is not None:
        metadata["prompt_version"] = prompt_version

    kwargs: dict = {
        "model": modelo,
        "max_tokens": max_tokens,
        **parametros_del_modelo(modelo, temperature=temperature, herramienta_forzada=True),
        "messages": [{"role": "user", "content": _con_fijo(prompt_fijo, prompt)}],
        "tools": [
            {
                "name": tool_name,
                "description": tool_description,
                "input_schema": input_schema,
            }
        ],
        "tool_choice": {"type": "tool", "name": tool_name},
    }
    if system is not None:
        kwargs["system"] = system

    try:
        response = client.messages.create(**kwargs)
    except Exception as e:
        metadata["latency_ms"] = int((time.time() - start_time) * 1000)
        metadata["error_kind"] = classify_anthropic_error(e)
        logger.warning(
            "AI tool call failed",
            extra={
                "session_id": session_id,
                "feature": feature,
                "error_kind": metadata["error_kind"],
                "error": str(e),  # SOLO a logs
                "latency_ms": metadata["latency_ms"],
            },
        )
        return None, metadata

    metadata["latency_ms"] = int((time.time() - start_time) * 1000)
    _anotar_uso(metadata, response)

    # Un corte por max_tokens deja el JSON del tool call incompleto · mismo
    # criterio que call_claude_with_meta: se trata como fallo, no como dato.
    if metadata["stop_reason"] == "max_tokens":
        metadata["error_kind"] = "truncated"
        logger.error(
            "AI tool call truncated at max_tokens · treated as failure",
            extra={"session_id": session_id, "feature": feature, "max_tokens": max_tokens},
        )
        return None, metadata

    for block in getattr(response, "content", []) or []:
        if getattr(block, "type", None) == "tool_use":
            tool_input = getattr(block, "input", None)
            if isinstance(tool_input, dict):
                logger.info(
                    "AI tool call successful",
                    extra={
                        "session_id": session_id,
                        "feature": feature,
                        "tokens_input": metadata["tokens_input"],
                        "tokens_output": metadata["tokens_output"],
                        "latency_ms": metadata["latency_ms"],
                    },
                )
                return tool_input, metadata

    # tool_choice forzado hace esto improbable, pero si el modelo devuelve solo
    # texto NO se intenta rescatar parseando: un fallback silencioso aquí es
    # cómo se cuelan datos inventados en campos que alimentan el journey.
    metadata["error_kind"] = "empty_response"
    logger.error(
        "AI tool call returned no tool_use block",
        extra={"session_id": session_id, "feature": feature},
    )
    return None, metadata


def call_claude(
    prompt: str,
    session_id: str,
    prompt_version: str = "v1",
    max_retries: int = 1,
) -> Optional[str]:
    """
    Call Claude API with retry logic and logging.

    Args:
        prompt: The formatted prompt to send
        session_id: Session ID for logging
        prompt_version: Version identifier for logging
        max_retries: Number of retries on failure

    Returns:
        The response text or None if all retries fail
    """
    # Timeout explícito: sin él, el SDK espera hasta 10 min por intento y el
    # loop de reintentos propio multiplica esa espera. 120s cubre las llamadas
    # largas de journey (reflection/synthesis/routes/advisor_brief · una
    # recomendación fresca tarda ~48s) y es coherente con call_claude_chat
    # (45s para chat corto). Los fallbacks deterministas de ai_service.py
    # siguen activándose igual cuando esto devuelve None.
    client = get_client().with_options(timeout=120.0)
    input_size = len(prompt)
    start_time = time.time()

    for attempt in range(max_retries + 1):
        try:
            response = client.messages.create(
                model=settings.ai_model,
                max_tokens=settings.ai_max_tokens,
                temperature=settings.ai_temperature,
                messages=[
                    {"role": "user", "content": prompt}
                ]
            )
        except Exception as e:
            error_kind = classify_anthropic_error(e)
            logger.warning(
                f"AI call failed (attempt {attempt + 1}/{max_retries + 1}): {e}",
                extra={
                    "session_id": session_id,
                    "prompt_version": prompt_version,
                    "error": str(e),
                    "error_kind": error_kind,
                }
            )
            # 4xx (bad_request/auth) son errores deterministas del request:
            # reintentar con el mismo payload nunca va a funcionar y solo
            # suma latencia. Cortamos de una (Fase C2 · robustez transversal).
            if error_kind in ("bad_request", "auth") or attempt == max_retries:
                logger.error(
                    "AI call failed after all retries",
                    extra={
                        "session_id": session_id,
                        "prompt_version": prompt_version,
                        "error_kind": error_kind,
                    }
                )
                return None
            continue

        # Fase C2: chequear stop_reason ANTES de usar el texto. Un corte por
        # max_tokens en funciones que esperan JSON (recomendador, clínico,
        # consolidación) produce JSON truncado → mejor tratarlo como fallo y
        # dejar que el caller use su fallback determinista, que parsear basura.
        stop_reason = getattr(response, "stop_reason", None)
        if stop_reason == "max_tokens":
            logger.error(
                "AI response truncated at max_tokens · treated as failure",
                extra={
                    "session_id": session_id,
                    "prompt_version": prompt_version,
                    "max_tokens": settings.ai_max_tokens,
                },
            )
            return None

        # Primer bloque con .text (NO asumir content[0] · puede haber bloques
        # no-texto al inicio según modelo/configuración). Mismo patrón que
        # call_claude_chat.
        output_text: Optional[str] = None
        for block in getattr(response, "content", []) or []:
            text = getattr(block, "text", None)
            if text is not None:
                output_text = text
                break

        if output_text is None:
            logger.error(
                "AI call returned no text block",
                extra={
                    "session_id": session_id,
                    "prompt_version": prompt_version,
                    "stop_reason": stop_reason,
                },
            )
            return None

        latency_ms = int((time.time() - start_time) * 1000)
        logger.info(
            "AI call successful",
            extra={
                "session_id": session_id,
                "prompt_version": prompt_version,
                "input_size": input_size,
                "output_size": len(output_text),
                "latency_ms": latency_ms,
                "attempt": attempt + 1,
            }
        )
        return output_text

    return None
