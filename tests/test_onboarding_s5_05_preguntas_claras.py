"""S5-05 · Sprint 5 (2026-11-26) · preguntas que un estudiante de 13-17 años entiende a la primera.

A *"¿Qué te piden tus amigos o tu familia que les ayudes a hacer?"* Sandra
respondió *"no entiendo la pregunta"*. Esa frase estaba LITERAL en el prompt
como ejemplo de buena pregunta. Las otras confusas salían del catálogo: "qué le
mueve de verdad" → *"¿Qué te mueve de verdad?"*; "en qué se le va el tiempo
cuando nadie lo obliga" → *"¿qué te quita la noción del tiempo?"*.

Medido con un estudiante simulado literal (contesta "no entiendo" ante lo
abstracto): 8 preguntas confusas en 7 conversaciones → 0 en 7.

Al cambiar cómo se pregunta "lo que le gusta", el extractor dejó de reconocer
"Matemáticas" como ese hecho (su definición seguía siendo "qué te apasiona y
qué te gustaría lograr en tu vida") y la conversación no cerraba: 18 mensajes.
Se alineó la definición y se puso un tope de respuestas.
"""
from __future__ import annotations

from app.core.ai_client import load_prompt
from app.data import onboarding_hechos as cat
from app.services import fact_extractor as fe
from app.services import onboarding_conversacional as oc

ABSTRACTAS = ("mueve de verdad", "noción del tiempo", "nadie lo obliga", "nadie le calificara")


def test_el_catalogo_no_siembra_preguntas_abstractas():
    for hecho in ("voice_passion", "voice_hobbies", "voice_strengths", "voice_experience",
                  "voice_concerns"):
        texto = cat.que_averiguar(hecho)
        for frase in ABSTRACTAS:
            assert frase not in texto, f"{hecho}: '{frase}'"


def test_lo_que_le_gusta_se_pregunta_sobre_hoy_y_con_ejemplos():
    texto = cat.que_averiguar("voice_passion")
    assert "vida de ahora" in texto
    assert "materia" in texto


def test_el_prompt_ya_no_trae_la_pregunta_que_no_entendio_sandra():
    texto = load_prompt(oc.PROMPT_NAME)
    assert "¿qué te piden tus amigos que les ayudes a hacer?" not in texto.lower()
    assert "Preguntas que se entienden a la primera" in texto
    assert "reformúlala mucho más simple y con ejemplos" in texto


def test_noveno_no_recibe_la_pregunta_de_si_nadie_le_calificara():
    assert "nadie le calificara" not in oc._BLOQUE_POR_RUTA[cat.RUTA_GRADO_9]


def test_el_extractor_reconoce_una_materia_como_lo_que_le_gusta():
    # La definición que lee el extractor tiene que coincidir con cómo se pregunta.
    h = cat.get_hecho("voice_passion")
    assert "materia" in h.pregunta_typeform
    assert "voice_passion" in fe._catalogo_para_prompt(cat)


# --- el tope ---------------------------------------------------------------

ONCE = {"life_stage": "high_school", "grade": "11", "birthdate": 2009}


def test_con_los_datos_duros_la_conversacion_cierra_en_el_tope():
    sin_pasion = {**ONCE, "voice_strengths": "organizo", "main_goal": ["discover"]}
    assert oc._listo(sin_pasion, oc.MAX_RESPUESTAS - 1) is False
    assert oc._listo(sin_pasion, oc.MAX_RESPUESTAS) is True


def test_sin_datos_duros_el_tope_no_cierra():
    # Sin año de nacimiento no se puede resolver el permiso de los padres.
    sin_anio = {"life_stage": "high_school", "grade": "11", "voice_strengths": "x"}
    assert oc._listo(sin_anio, oc.MAX_RESPUESTAS + 5) is False


def test_al_profesional_no_se_le_exigen_grado_ni_anio_para_el_tope():
    prof = {"life_stage": "working", "voice_strengths": "x"}
    assert oc._listo(prof, oc.MAX_RESPUESTAS) is True


def test_en_el_tope_el_turno_es_de_cierre(monkeypatch):
    visto = {}

    def falso_tool(prompt, **kw):
        return {"hechos": []}, {"model": "x"}

    def falso_chat(mensajes, system, **kw):
        visto["system"] = system
        return "Cierre.", {"model": "x"}

    monkeypatch.setattr(fe, "call_claude_tool", falso_tool)
    monkeypatch.setattr(oc, "call_claude_chat", falso_chat)
    historial = [{"role": "assistant", "content": "x"}]
    for i in range(oc.MAX_RESPUESTAS - 1):
        historial += [{"role": "user", "content": f"r{i}"}, {"role": "assistant", "content": f"p{i}"}]
    previos = {**ONCE, "voice_strengths": "organizo", "main_goal": ["discover"]}
    _, _, listo = oc.responder("otra cosa", historial, previos, session_id="t")
    assert listo is True
    assert "Ya puedes cerrar" in visto["system"]
