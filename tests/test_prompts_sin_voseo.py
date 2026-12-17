"""Lo que lee el estudiante va en "tú", aunque él escriba con "vos" (2026-12-16).

En producción una lectura completa salió en voseo ("lo que contás de vos mismo"):
el prompt pedía "segunda persona", pero no decía qué hacer con las palabras de
quien escribe así, y además le pide citarlas.
"""
import pytest

from app.core.ai_client import load_prompt

DEL_ESTUDIANTE = [
    "consolidate_profile", "recommend_programs", "routes", "synthesis", "reflection",
    "interpret_test", "hop_chat", "journey_chat", "onboarding_conversacional", "year_checkin",
]


@pytest.mark.parametrize("nombre", DEL_ESTUDIANTE)
def test_el_prompt_prohibe_el_voseo(nombre):
    texto = load_prompt(nombre).lower()
    assert "voseo" in texto or 'nunca "vos"' in texto


@pytest.mark.parametrize("nombre", ["consolidate_profile", "recommend_programs", "routes", "synthesis", "reflection"])
def test_dice_que_hacer_si_la_persona_escribe_con_vos(nombre):
    assert 'pásalas a "tú"' in load_prompt(nombre)
