"""Costos de IA (2026-11-27) · caché de prompt y modelo de extracción.

Un día de pruebas del onboarding consumió ~7,7 M tokens de entrada sin nada de
caché: cada turno reenviaba completas las instrucciones de Hopper y el catálogo
del extractor, y la extracción (clasificar) corría en Sonnet.

Lo que protegen estos tests:
 1. La parte fija va marcada para caché y es IDÉNTICA entre turnos. Si un dato
    del turno se cuela arriba de la marca, la caché no acierta nunca y no hay
    error que lo avise: solo la factura.
 2. El extractor y la reescritura anti-voseo usan el modelo de extracción.
 3. Haiku 5.5 no recibe `temperature` (le da 400) y, con la herramienta forzada,
    va sin razonamiento.

Se reemplaza el cliente del SDK (la frontera), no las funciones que se prueban.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.config import get_settings
from app.core import ai_client
from app.core.ai_client import MARCA_VARIABLE, load_prompt, partir_prompt
from app.services import fact_extractor as fe
from app.services import onboarding_conversacional as oc

HAIKU = "claude-haiku-5-5"


class _ClienteFalso:
    """Guarda cada `messages.create(**kwargs)` y responde algo mínimo válido."""

    def __init__(self, respuesta):
        self.llamadas = []
        self._respuesta = respuesta
        self.messages = self

    def with_options(self, **kw):
        return self

    def create(self, **kwargs):
        self.llamadas.append(kwargs)
        return self._respuesta


def _uso():
    return SimpleNamespace(input_tokens=10, output_tokens=5,
                           cache_read_input_tokens=900, cache_creation_input_tokens=0)


@pytest.fixture
def cliente_texto(monkeypatch):
    c = _ClienteFalso(SimpleNamespace(
        content=[SimpleNamespace(type="text", text="¿Qué materia disfrutas más?")],
        usage=_uso(), stop_reason="end_turn"))
    monkeypatch.setattr(ai_client, "get_client", lambda: c)
    return c


@pytest.fixture
def cliente_tool(monkeypatch):
    c = _ClienteFalso(SimpleNamespace(
        content=[SimpleNamespace(type="tool_use", input={"hechos": []})],
        usage=_uso(), stop_reason="tool_use"))
    monkeypatch.setattr(ai_client, "get_client", lambda: c)
    return c


# --- piezas del cliente ----------------------------------------------------


def test_haiku_no_recibe_temperature_y_sin_razonar_si_la_herramienta_es_forzada():
    p = ai_client.parametros_del_modelo(HAIKU, temperature=0.0, herramienta_forzada=True)
    assert "temperature" not in p
    assert p["thinking"] == {"type": "disabled"}
    assert ai_client.parametros_del_modelo("claude-sonnet-4-6", temperature=0.6) == {"temperature": 0.6}


def test_sin_marca_todo_es_variable():
    assert partir_prompt("hola {x}") == ("", "hola {x}")


def test_el_chat_manda_la_parte_fija_cacheada_primero(cliente_texto):
    texto, meta = ai_client.call_claude_chat(
        [{"role": "user", "content": "hola"}], system="VARIABLE",
        system_fijo="FIJO", session_id="t", feature="f")
    system = cliente_texto.llamadas[0]["system"]
    assert system[0] == {"type": "text", "text": "FIJO", "cache_control": {"type": "ephemeral"}}
    assert system[1] == {"type": "text", "text": "VARIABLE"}
    assert meta["cache_read_tokens"] == 900


def test_el_chat_sin_parte_fija_manda_lo_mismo_que_antes(cliente_texto):
    ai_client.call_claude_chat([{"role": "user", "content": "hola"}], system="S",
                               session_id="t", feature="f")
    assert cliente_texto.llamadas[0]["system"] == "S"


# --- extractor -------------------------------------------------------------


def test_el_extractor_usa_sonnet_y_cachea_catalogo_y_reglas(cliente_tool):
    # Sonnet y NO Haiku: probado en un recorrido real, Haiku dejó sin guardar
    # una fortaleza 2 de cada 10 veces y Hopper la volvió a preguntar (S5-01).
    fe.extraer("me gustan las matemáticas", {}, session_id="t", catalogo=oc.catalogo)
    k = cliente_tool.llamadas[0]
    assert k["model"] == get_settings().ai_model
    assert k["model"] != get_settings().ai_model_extraccion
    fijo, variable = k["messages"][0]["content"]
    assert fijo["cache_control"] == {"type": "ephemeral"}
    assert "## Reglas" in fijo["text"] and "voice_passion" in fijo["text"]
    assert "me gustan las matemáticas" in variable["text"]
    assert "me gustan las matemáticas" not in fijo["text"]


def test_la_parte_cacheada_del_extractor_no_cambia_entre_llamadas(cliente_tool):
    fe.extraer("11", {}, session_id="t", catalogo=oc.catalogo, pregunta_previa="¿En qué grado?")
    fe.extraer("2009", {"grade": "11", "life_stage": "high_school"}, session_id="t",
               catalogo=oc.catalogo, pregunta_previa="¿En qué año naciste?")
    a = cliente_tool.llamadas[0]["messages"][0]["content"][0]["text"]
    b = cliente_tool.llamadas[1]["messages"][0]["content"][0]["text"]
    assert a == b


def test_un_texto_libre_que_llega_como_lista_se_guarda(monkeypatch):
    # Haiku 5.5 manda "soy organizada y explico bien" como lista en `valores`
    # con `valor` vacío. Se descartaba y Hopper le volvía a preguntar.
    def falso_tool(prompt, **kw):
        return {"hechos": [{"id": "voice_strengths", "confianza": "alta", "valor": "",
                            "valores": ["Soy organizada", "Explico bien las cosas"]}]}, {"model": "x"}

    monkeypatch.setattr(fe, "call_claude_tool", falso_tool)
    hechos, descartados = fe.extraer("soy organizada y explico bien", {}, session_id="t",
                                     catalogo=oc.catalogo)
    assert hechos["voice_strengths"] == "Soy organizada, Explico bien las cosas"
    assert descartados == []


def test_una_opcion_que_llega_como_lista_sigue_sin_adivinarse(monkeypatch):
    # Para hechos con opciones, elegir entre dos valores sería adivinar.
    def falso_tool(prompt, **kw):
        return {"hechos": [{"id": "international_interest", "confianza": "alta",
                            "valores": ["intl_yes", "intl_no"]}]}, {"model": "x"}

    monkeypatch.setattr(fe, "call_claude_tool", falso_tool)
    hechos, _ = fe.extraer("no sé", {}, session_id="t", catalogo=oc.catalogo)
    assert "international_interest" not in hechos


def test_los_placeholders_del_extractor_van_abajo_de_la_marca():
    fijo, _ = partir_prompt(load_prompt(fe.PROMPT_NAME))
    for ph in ("{ya_recolectado}", "{pregunta_previa}", "{mensaje}"):
        assert ph not in fijo


# --- Hopper ----------------------------------------------------------------


def test_la_parte_cacheada_de_hopper_no_cambia_entre_turnos(cliente_tool, monkeypatch):
    sistemas = []

    def falso_chat(mensajes, system, system_fijo=None, **kw):
        sistemas.append(system_fijo)
        return "¿Qué materia disfrutas más?", {"model": "x"}

    monkeypatch.setattr(oc, "call_claude_chat", falso_chat)
    oc.responder("Colegio", [{"role": "assistant", "content": oc.SALUDO}], {}, session_id="t")
    estado = {"life_stage": "high_school", "grade": "11", "birthdate": 2009,
              "voice_passion": "números"}
    oc.responder("organizo eventos", [{"role": "assistant", "content": "x"},
                                      {"role": "user", "content": "y"}], estado, session_id="t")
    assert sistemas[0] and sistemas[0] == sistemas[1]


def test_lo_de_cada_turno_va_abajo_de_la_marca_en_el_prompt_de_hopper():
    texto = load_prompt(oc.PROMPT_NAME)
    assert MARCA_VARIABLE in texto
    fijo, variable = partir_prompt(texto)
    for ph in ("{perfil}", "{momento}", "{recolectado}", "{faltantes}", "{sugerencia}", "{cierre}"):
        assert ph not in fijo, ph
        assert ph in variable, ph


def test_la_reescritura_del_voseo_usa_el_modelo_de_extraccion(monkeypatch):
    modelos = []

    def falso_chat(mensajes, system, model=None, **kw):
        modelos.append(model)
        return "¿Qué haces?", {"model": model}

    monkeypatch.setattr(oc, "call_claude_chat", falso_chat)
    assert oc._sin_voseo("¿Qué hacés?", session_id="t", db=None) == "¿Qué haces?"
    assert modelos == [get_settings().ai_model_extraccion]
