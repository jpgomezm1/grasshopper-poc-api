"""S5-04 · Sprint 5 (2026-11-26) · Hopper sugiere carreras temprano, una vez, y cierra con ellas.

JP: *"Empezar a dar recomendaciones de carrera más rápido"*. Antes el onboarding
no sugería nada; lo que vio Sandra en el turno ~20 lo improvisó el modelo.

Tres cosas que salieron de probarlo con el modelo real, y que esto protege:
 1. Con el bloque activo en todos los turnos ("si todavía no le sugeriste…"), el
    modelo lo ignoraba porque "Lo que sigue" le pedía otro dato. El momento lo
    decide el código: el turno en que se cruza el umbral, y ese turno no lleva
    otra pregunta.
 2. Con "Ya puedes cerrar" y "Lo que sigue" juntos, cerraba con una pregunta.
    Con el cierre activo, "Lo que sigue" se vacía.
 3. Aun así a veces seguía de largo: la orden se repite como nota pegada al
    último mensaje, sólo en la copia que va al modelo.
Y una red contra el voseo, que se coló en 2 de 13 conversaciones.

Resultado con el modelo real: carreras en el mensaje 4-5 en 6 de 6
conversaciones (antes ~20), y los 6 cierres las retoman sin preguntar.
"""
from __future__ import annotations

from app.services import fact_extractor as fe
from app.services import onboarding_conversacional as oc

ONCE = {"life_stage": "high_school", "grade": "11", "birthdate": 2009}


def _modelo_falso(monkeypatch, hechos=(), respuestas=("Cuéntame más.",)):
    visto = {"chats": []}
    cola = list(respuestas)

    def falso_tool(prompt, **kw):
        return {"hechos": list(hechos)}, {"model": "x"}

    def falso_chat(mensajes, system, **kw):
        visto["chats"].append({"mensajes": mensajes, "system": system})
        return (cola.pop(0) if cola else "ok"), {"model": "x"}

    monkeypatch.setattr(fe, "call_claude_tool", falso_tool)
    monkeypatch.setattr(oc, "call_claude_chat", falso_chat)
    return visto


def _hist(n_respuestas):
    h = [{"role": "assistant", "content": oc.SALUDO}]
    for i in range(n_respuestas):
        h += [{"role": "user", "content": f"r{i}"}, {"role": "assistant", "content": f"p{i}"}]
    return h


# --- cuándo toca -----------------------------------------------------------


def test_toca_sugerir_solo_al_cruzar_el_umbral():
    uno = {"voice_passion": "organizar"}
    dos = {**uno, "voice_strengths": "números"}
    assert oc.toca_sugerir(uno, dos, 4) is True       # cruza ahora
    assert oc.toca_sugerir(dos, dos, 5) is False      # ya se cruzó antes
    assert oc.toca_sugerir({}, uno, 3) is False       # todavía no alcanza


def test_respaldo_con_un_solo_dato_vocacional_tras_cinco_respuestas():
    uno = {"voice_passion": "organizar"}
    assert oc.toca_sugerir(uno, uno, 5) is True
    assert oc.toca_sugerir(uno, uno, 6) is False


# --- el turno de sugerir ---------------------------------------------------


def test_en_el_turno_de_sugerir_no_se_pide_otro_dato(monkeypatch):
    visto = _modelo_falso(monkeypatch, hechos=[
        {"id": "voice_strengths", "valor": "organizo bien", "confianza": "alta"},
    ])
    previos = {**ONCE, "voice_passion": "números"}
    oc.responder("organizo bien", _hist(3), previos, session_id="t")
    chat = visto["chats"][0]
    assert "En este mensaje le sugieres carreras" in chat["system"]
    assert "**Lo único que quieres averiguar ahora:**" not in chat["system"]
    assert "[Nota del sistema" in chat["mensajes"][-1]["content"]


def test_noveno_recibe_areas_no_nombres_de_carrera(monkeypatch):
    visto = _modelo_falso(monkeypatch, hechos=[
        {"id": "voice_strengths", "valor": "dibujo", "confianza": "alta"},
    ])
    previos = {"life_stage": "high_school_early", "grade": "9", "voice_passion": "arte"}
    oc.responder("dibujo", _hist(3), previos, session_id="t")
    assert "áreas o tipos de carrera" in visto["chats"][0]["system"]


def test_despues_de_sugerir_no_se_vuelve_a_pedir(monkeypatch):
    visto = _modelo_falso(monkeypatch)
    previos = {**ONCE, "voice_passion": "números", "voice_strengths": "organizo"}
    oc.responder("me gusta ingeniería industrial", _hist(5), previos, session_id="t")
    assert "En este mensaje le sugieres carreras" not in visto["chats"][0]["system"]


# --- el cierre -------------------------------------------------------------


def test_al_cerrar_no_queda_nada_por_preguntar_y_se_retoman_las_carreras(monkeypatch):
    visto = _modelo_falso(monkeypatch, hechos=[
        {"id": "main_goal", "valores": ["discover"], "confianza": "alta"},
    ])
    previos = {**ONCE, "voice_passion": "números", "voice_strengths": "organizo"}
    _, _, listo = oc.responder("descubrir qué estudiar", _hist(6), previos, session_id="t")
    chat = visto["chats"][0]
    assert listo is True
    assert "Ya puedes cerrar" in chat["system"]
    assert "**Lo único que quieres averiguar ahora:**" not in chat["system"]
    assert "carreras que le sugeriste" in chat["system"]
    assert "mensaje de cierre" in chat["mensajes"][-1]["content"]


def test_la_nota_no_toca_el_historial_que_ve_la_persona(monkeypatch):
    _modelo_falso(monkeypatch, hechos=[
        {"id": "main_goal", "valores": ["discover"], "confianza": "alta"},
    ])
    historial = _hist(6)
    copia = [dict(t) for t in historial]
    previos = {**ONCE, "voice_passion": "números", "voice_strengths": "organizo"}
    respuesta, _, _ = oc.responder("descubrir qué estudiar", historial, previos, session_id="t")
    assert historial == copia
    assert "Nota del sistema" not in respuesta


# --- voseo -----------------------------------------------------------------


def test_una_respuesta_con_voseo_se_reescribe_al_tu(monkeypatch):
    visto = _modelo_falso(monkeypatch, respuestas=(
        "¿Qué hacés con los números? Contame.",
        "¿Qué haces con los números? Cuéntame.",
    ))
    respuesta, _, _ = oc.responder("me gustan", _hist(1), dict(ONCE), session_id="t")
    assert respuesta == "¿Qué haces con los números? Cuéntame."
    assert len(visto["chats"]) == 2


def test_el_tuteo_correcto_no_se_toca(monkeypatch):
    # "estás", "además", "inglés" terminan como el voseo y son correctas.
    texto = "Además del inglés, ¿estás pensando en otra cosa?"
    visto = _modelo_falso(monkeypatch, respuestas=(texto,))
    respuesta, _, _ = oc.responder("no sé", _hist(1), dict(ONCE), session_id="t")
    assert respuesta == texto
    assert len(visto["chats"]) == 1
