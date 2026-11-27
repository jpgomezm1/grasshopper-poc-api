"""S5-03 · Sprint 5 (2026-11-26) · Hopper no supone dónde vive ni dónde quiere estudiar.

A Sandra le preguntó *"¿estás buscando estudiar en Bogotá, o tienes otras
ciudades en mente?"* sin que ella hubiera nombrado ninguna ciudad. No estaba en
ningún prompt: el modelo rellenó "fuera del país o prefiere quedarse" con la
capital. Y como respondió "estoy abierta", su perfil quedó como `intl_no`
("En Colombia"), un dato que leen ocho servicios (preparación de exámenes,
estilo de vida, plan de preparación…) y que además apaga la pregunta de países.

Probado con el extractor real: con la regla 8, "estoy abierta" ante la pregunta
de Bogotá queda como `intl_maybe` (12/12 casos bien); sin ella, no se guardaba.
"""
from __future__ import annotations

from app.core.ai_client import load_prompt
from app.data import onboarding_hechos as cat
from app.services import fact_extractor as fe
from app.services import onboarding_conversacional as oc


def test_que_averiguar_pide_preguntar_abierto_sin_nombrar_lugares():
    texto = cat.que_averiguar("international_interest")
    assert "sin nombrar ninguna ciudad ni país" in texto
    # La redacción vieja ("fuera del país o prefiere quedarse") es la que el
    # modelo completaba con "Bogotá".
    assert "prefiere quedarse" not in texto


def test_hopper_tiene_prohibido_nombrar_lugares_que_no_le_dijeron():
    assert "No supones dónde vive ni dónde quiere estudiar" in load_prompt(oc.PROMPT_NAME)


def test_el_extractor_no_convierte_abierto_en_colombia():
    texto = load_prompt(fe.PROMPT_NAME)
    assert '"abierto" no es elegir' in texto
    assert "estoy abierta" in texto.lower()


def test_las_etiquetas_que_ve_el_estudiante_no_cambiaron():
    # Estilo de vida muestra estas etiquetas como botones: la guía para el
    # extractor va en su prompt, no aquí.
    h = cat.get_hecho("international_interest")
    assert h.opciones == {
        "intl_yes": "En el exterior",
        "intl_maybe": "Todavía no sé",
        "intl_no": "En Colombia",
    }
