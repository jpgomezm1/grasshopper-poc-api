"""S5-21 · Sprint 5 (2026-11-27) · las carreras que sugirió Hopper quedan guardadas.

Antes solo vivían en el texto del chat, cuyo historial está en el navegador: el
inicio no podía mostrarlas y el estudiante gratis perdía lo único de valor que
se llevó del onboarding. Ahora se toman los nombres en negrita del mensaje de
sugerencia (o del cierre) y se guardan en `onboarding_answers.carreras_sugeridas`.
"""
from __future__ import annotations

import uuid
from types import SimpleNamespace

from app.api.v1.auth import _user_response_with_consent
from app.services import fact_extractor as fe
from app.services import onboarding_conversacional as oc

SUGERENCIA = (
    "Organizar y explicar bien no es tan común.\n\n"
    "**Ingeniería Industrial**: combina matemáticas y procesos.\n"
    "**Administración de Empresas**: planear y coordinar.\n"
    "**Estadística**: datos para decidir.\n\n"
    "Es una primera idea. ¿Cuál te llama la atención?"
)
ONCE = {"life_stage": "high_school", "grade": "11", "birthdate": 2009}


def _modelo(monkeypatch, respuesta, hechos=()):
    monkeypatch.setattr(fe, "call_claude_tool", lambda prompt, **kw: ({"hechos": list(hechos)}, {"model": "x"}))
    monkeypatch.setattr(oc, "call_claude_chat", lambda m, system, **kw: (respuesta, {"model": "x"}))


def _hist(n):
    h = [{"role": "assistant", "content": oc.SALUDO}]
    for i in range(n):
        h += [{"role": "user", "content": f"r{i}"}, {"role": "assistant", "content": f"p{i}"}]
    return h


def test_saca_los_nombres_en_negrita_sin_repetir():
    assert oc.carreras_en_negrita(SUGERENCIA) == [
        "Ingeniería Industrial", "Administración de Empresas", "Estadística"]
    # Menos de 3 letras no es un nombre de carrera ("**A**"); repetidas, una vez.
    assert oc.carreras_en_negrita("**A**: x **Economía** y **economía**") == ["Economía"]
    assert oc.carreras_en_negrita("sin negritas") == []


def test_en_el_turno_de_sugerir_se_guardan(monkeypatch):
    _modelo(monkeypatch, SUGERENCIA, hechos=[
        {"id": "voice_strengths", "valor": "organizo", "confianza": "alta"}])
    previos = {**ONCE, "voice_passion": "matemáticas"}
    _, actualizados, _ = oc.responder("organizo", _hist(3), previos, session_id="t")
    assert actualizados[oc.CLAVE_CARRERAS] == [
        "Ingeniería Industrial", "Administración de Empresas", "Estadística"]
    # Y viajan al guardar (no son un hecho del catálogo).
    assert oc.a_onboarding_answers(actualizados)[oc.CLAVE_CARRERAS][0] == "Ingeniería Industrial"


def test_un_turno_normal_no_guarda_nada(monkeypatch):
    _modelo(monkeypatch, "¿Qué materia disfrutas más? **Ojo**")
    _, actualizados, _ = oc.responder("hola", _hist(1), dict(ONCE), session_id="t")
    assert oc.CLAVE_CARRERAS not in actualizados


def test_le_llegan_al_front_en_el_usuario():
    u = SimpleNamespace(
        id=uuid.uuid4(), email="a@b.com", name="Ana", role="student", school=None,
        onboarding_status="completed", english_test_completed=False, english_cefr_level=None,
        created_at=__import__("datetime").datetime.utcnow(), grade=11,
        school_reported_last_grade=None, school_reported_accreditation=None,
        onboarding_answers={"carreras_sugeridas": ["Ingeniería Industrial", "Estadística"]},
        birthdate=None, consent_parental_at=None,
    )
    r = _user_response_with_consent(u)
    assert r.carreras_sugeridas == ["Ingeniería Industrial", "Estadística"]
