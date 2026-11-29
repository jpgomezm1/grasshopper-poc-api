"""S5-08 · Sprint 5 · el estudiante extranjero que le escribe a Hopper en inglés.

JP, 26-11: el bot *"arranca a decir no sé hablar inglés o arranca responder
bobadas"*. Se rompía en dos capas:

 1. **Lo determinista.** El extractor entiende el inglés, pero a veces devuelve
    el valor como lo dijo la persona ("11th grade", "United States", "yeah") y
    no como código. `normalizar_opcion` solo aceptaba el código o la etiqueta en
    español: el dato se descartaba y Hopper volvía a preguntarlo. Y la regla que
    guarda "colegio" provisional solo reconocía palabras en español.
 2. **El prompt.** "Español neutro, de tú" era la única regla de idioma; el
    modelo la leía como "solo hablo español".

Se mockea la FRONTERA (`call_claude_tool`, `call_claude_chat`), no `extraer`: el
test pasa por el extractor real, su validación y el armado del prompt. Ningún
test llama al modelo de verdad (el conftest bloquea `get_client`).
"""
from __future__ import annotations

from app.core.ai_client import load_prompt
from app.data import onboarding_hechos as cat
from app.services import fact_extractor as fe
from app.services import onboarding_conversacional as oc


def _modelo_falso(monkeypatch, respuestas_extractor):
    """Cada llamada al extractor devuelve la siguiente lista de hechos."""
    cola = list(respuestas_extractor)
    visto = {"systems": [], "prompts_extractor": []}

    def falso_tool(prompt, **kw):
        visto["prompts_extractor"].append(kw.get("prompt_fijo", "") + prompt)
        return {"hechos": cola.pop(0) if cola else []}, {"model": "x"}

    def falso_chat(mensajes, system, **kw):
        visto["systems"].append(system)
        return "Tell me more.", {"model": "x"}

    monkeypatch.setattr(fe, "call_claude_tool", falso_tool)
    monkeypatch.setattr(oc, "call_claude_chat", falso_chat)
    return visto


def _h(id_, valor=None, valores=None):
    item = {"id": id_, "confianza": "alta"}
    if valor is not None:
        item["valor"] = valor
    if valores is not None:
        item["valores"] = valores
    return item


# --- 1 · un estudiante que contesta todo en inglés llega al cierre ----------


def test_estudiante_que_contesta_todo_en_ingles_completa_los_obligatorios(monkeypatch):
    # Lo que devolvería el extractor con valores "en inglés", como los dice la
    # persona y no como código: es justo lo que antes se descartaba.
    turnos = [
        ("I'm in high school, 11th grade", [_h("grade", "11th grade")]),
        ("I was born in 2009", [_h("birthdate", "2009")]),
        ("I really like math and robotics", [_h("voice_passion", "math and robotics")]),
        ("My friends ask me to explain homework", [_h("voice_strengths", "explaining homework")]),
        ("I want to figure out what to study, maybe in the United States",
         [_h("main_goal", valores=["Discover what to study"]),
          _h("international_interest", "abroad"),
          _h("countries", valores=["United States", "Canada"])]),
    ]
    visto = _modelo_falso(monkeypatch, [h for _, h in turnos])

    historial = [{"role": "assistant", "content": oc.SALUDO}]
    recolectados: dict = {}
    listo = False
    for mensaje, _ in turnos:
        respuesta, recolectados, listo = oc.responder(
            mensaje, historial, recolectados, session_id="t",
        )
        historial += [{"role": "user", "content": mensaje},
                      {"role": "assistant", "content": respuesta}]

    assert recolectados["grade"] == "11"
    assert recolectados["life_stage"] == "high_school"
    assert recolectados["birthdate"] == 2009
    assert recolectados["main_goal"] == ["discover"]
    assert recolectados["countries"] == ["usa", "canada"]
    assert recolectados["international_interest"] == "intl_yes"
    assert listo is True
    assert cat.listo_para_cerrar(recolectados)
    # Y desde que lo sostiene, a Hopper se le dice que conteste en inglés.
    assert "Te está escribiendo en inglés" in visto["systems"][-1]


# --- 2 · el normalizador central acepta el inglés ---------------------------


def test_11th_grade_es_grado_11():
    grado = cat.get_hecho("grade")
    for valor in ("11th grade", "11th", "grade 11", "Eleventh", "eleventh grade",
                  "junior", "11°", "Once"):
        assert fe.normalizar_opcion(grado, valor) == "11", valor
    assert fe.normalizar_opcion(grado, "ninth grade") == "9"
    assert fe.normalizar_opcion(grado, "12th grade") == "12"


def test_lo_ambiguo_se_sigue_descartando():
    # "High school" no dice si es 9° o 11°; "recent graduate" no dice de qué.
    etapa = cat.get_hecho("life_stage")
    assert fe.normalizar_opcion(etapa, "high school") is None
    assert fe.normalizar_opcion(etapa, "recent graduate") is None
    assert fe.normalizar_opcion(cat.get_hecho("grade"), "13th grade") is None


def test_yes_y_no_se_entienden():
    pasaporte = cat.get_hecho("passport")
    assert fe.normalizar_opcion(pasaporte, "yes") == "yes"
    assert fe.normalizar_opcion(pasaporte, "Yeah") == "yes"
    assert fe.normalizar_opcion(pasaporte, "nope") == "no"
    assert fe.normalizar_opcion(pasaporte, "in progress") == "in_progress"

    booleano = next(h for h in fe.HECHOS if h.tipo == "booleano")
    for si in ("yes", "Yeah", "Sí", "sure"):
        assert fe._coercionar(booleano, {"valor": si}) is True, si
    for no in ("no", "nope", "never"):
        assert fe._coercionar(booleano, {"valor": no}) is False, no


def test_paises_en_ingles():
    paises = cat.get_hecho("countries")
    assert fe.normalizar_opcion(paises, "Canada") == "canada"
    assert fe.normalizar_opcion(paises, "United States") == "usa"
    assert fe.normalizar_opcion(paises, "U.S.") == "usa"
    assert fe.normalizar_opcion(paises, "England") == "uk"
    assert fe.normalizar_opcion(paises, "Spain") == "spain"


def test_etapas_y_respuestas_cerradas_en_ingles():
    assert fe.normalizar_opcion(cat.get_hecho("life_stage"), "in college") == "university"
    assert fe.normalizar_opcion(cat.get_hecho("life_stage"), "finished high school") == "school_grad"
    assert fe.normalizar_opcion(cat.get_hecho("timeline"), "in a year") == "1_year"
    assert fe.normalizar_opcion(cat.get_hecho("modality"), "in person") == "in_person"
    assert fe.normalizar_opcion(cat.get_hecho("school_accreditation"), "I don't know") == "unknown"
    assert fe.normalizar_opcion(cat.get_hecho("international_interest"), "not sure") == "intl_maybe"


def test_el_anio_con_sufijo_es_entero(monkeypatch):
    _modelo_falso(monkeypatch, [[_h("birthdate", "2009.")]])
    hechos, _ = fe.extraer("I was born in 2009", {}, session_id="t", catalogo=cat)
    assert hechos["birthdate"] == 2009


def test_high_school_en_ingles_guarda_colegio_provisional(monkeypatch):
    # Como "Colegio" a secas (Costos, 2026-11-27): si el extractor se abstiene,
    # se guarda provisional y el grado lo corrige.
    _modelo_falso(monkeypatch, [[]])
    _, actualizados, _ = oc.responder("I'm in high school", [{"role": "assistant",
                                      "content": oc.SALUDO}], {}, session_id="t")
    assert actualizados.get("life_stage") == "high_school_early"


def test_terminar_high_school_no_es_colegio_provisional(monkeypatch):
    _modelo_falso(monkeypatch, [[]])
    _, actualizados, _ = oc.responder("I finished high school last year", [], {}, session_id="t")
    assert "life_stage" not in actualizados


# --- 3 · el idioma de la respuesta -------------------------------------------


def test_un_mensaje_suelto_en_ingles_no_cambia_el_idioma(monkeypatch):
    visto = _modelo_falso(monkeypatch, [[]])
    oc.responder("yes, I like it", [{"role": "assistant", "content": oc.SALUDO}],
                 {}, session_id="t")
    system = visto["systems"][-1]
    assert "Te está escribiendo en inglés" not in system
    assert "Nunca le digas que no hablas inglés" in system


def test_vuelve_al_espanol_si_vuelve_a_escribir_en_espanol(monkeypatch):
    visto = _modelo_falso(monkeypatch, [[]])
    historial = [
        {"role": "assistant", "content": oc.SALUDO},
        {"role": "user", "content": "I'm in the 11th grade"},
        {"role": "assistant", "content": "x"},
        {"role": "user", "content": "I like math"},
        {"role": "assistant", "content": "x"},
    ]
    oc.responder("Mejor en español: me gusta la química", historial, {}, session_id="t")
    assert "En qué idioma le contestas" not in visto["systems"][-1]


def test_los_mensajes_neutros_no_rompen_el_ingles():
    historial = [{"role": "user", "content": "I'm in 11th grade"}]
    assert oc.idioma_sostenido(historial + [{"role": "user", "content": "2009"}],
                               "I like math") == oc.IDIOMA_INGLES
    assert oc.idioma_del_mensaje("2009") is None
    assert oc.idioma_del_mensaje("Canada") is None
    assert oc.idioma_del_mensaje("Estoy en once") == oc.IDIOMA_ESPANOL


def test_en_espanol_no_se_agrega_nada(monkeypatch):
    visto = _modelo_falso(monkeypatch, [[]])
    oc.responder("Estoy en el colegio, en once", [{"role": "assistant",
                 "content": oc.SALUDO}], {}, session_id="t")
    assert "En qué idioma le contestas" not in visto["systems"][-1]
    assert "{idioma}" not in visto["systems"][-1]


# --- 4 · los prompts tienen la instrucción de idioma -------------------------


def test_el_prompt_de_hopper_dice_que_entiende_cualquier_idioma():
    texto = load_prompt(oc.PROMPT_NAME)
    assert "Entiendes cualquier idioma" in texto
    assert "Nunca digas que no hablas su idioma" in texto
    assert "{idioma}" in texto


def test_el_prompt_del_extractor_dice_que_entiende_cualquier_idioma():
    texto = load_prompt(fe.PROMPT_NAME)
    assert "cualquier idioma" in texto
    assert "11th grade" in texto


def test_la_instruccion_llega_al_extractor(monkeypatch):
    visto = _modelo_falso(monkeypatch, [[]])
    fe.extraer("I'm in 11th grade", {}, session_id="t", catalogo=cat)
    assert "cualquier idioma" in visto["prompts_extractor"][-1]
