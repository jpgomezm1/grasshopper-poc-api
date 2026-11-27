"""S5-02 · Sprint 5 (2026-11-26) · Hopper no le devuelve al estudiante sus propias palabras.

Nota de JP tras la validación del 26-11: *"Está siendo redundante en las
respuestas"*. Midiéndolo con el modelo real, casi todos los mensajes empezaban
repitiendo lo que la persona acababa de decir ("Entendido, estás en once",
"Me gusta esa combinación — matemáticas, cocinar y coser", "Perfecto, tienes 16
años") y cada turno arrancaba con "Perfecto" o "Ahora cuéntame".

Parte venía del propio prompt: "reacciona antes de preguntar" y "reconoce lo
NUEVO con una frase" el modelo los cumplía repitiendo.

Dos ajustes que salieron de probarlo y que estos tests cuidan:
- Quitarle el eco lo volvió frío: a *"ya me están presionando en la casa"*
  respondió sólo *"¿En qué año naciste?"*. Por eso lo duro se acompaña SIEMPRE.
- Con ejemplos literales en el prompt, el modelo copiaba la frase tal cual
  ("es normal no tenerlo claro en once"), que a un chico de 9° le diría mal su
  grado. Los ejemplos describen el TIPO de respuesta, no la frase.

La calidad de la conversación se mide con el modelo real (`simular_sandra.py`);
esto protege que nadie quite las reglas sin darse cuenta.
"""
from __future__ import annotations

from app.core.ai_client import load_prompt
from app.services import onboarding_conversacional as oc


def _prompt() -> str:
    return load_prompt(oc.PROMPT_NAME)


def test_prohibe_devolverle_sus_palabras():
    texto = _prompt()
    assert "Nunca empieces tu mensaje devolviéndole sus propias palabras" in texto
    assert "no comentes nada" in texto  # los datos (grado, año) van sin comentario


def test_prohibe_las_muletillas_que_se_volvieron_tic():
    texto = _prompt()
    for tic in ('"Perfecto"', '"Entendido"', '"Eso dice mucho de ti"', '"Ahora cuéntame"'):
        assert tic in texto


def test_lo_duro_nunca_se_pasa_de_largo():
    assert "nunca lo pases de largo" in _prompt()


def test_los_ejemplos_no_traen_frases_para_copiar():
    texto = _prompt()
    assert "No copies sus frases" in texto
    # La frase que el modelo copió tal cual en la prueba · no debe volver.
    assert "no tenerlo claro en once" not in texto


def test_lo_nuevo_se_tiene_en_cuenta_sin_repetirlo():
    texto = _prompt()
    assert "reconócelo con una frase" not in texto
    assert "no se lo repitas" in texto
