"""S5-01 · Sprint 5 (2026-11-26) · el onboarding no vuelve a preguntar lo que ya le dijeron.

En la validación del 26-11, a Sandra (11°, nacida en 2009) el bot le preguntó el
grado cuatro veces, el año de nacimiento dos y la etapa tres. Verónica lo había
reportado en los dos sprints anteriores. Eran tres causas encadenadas:

 1. "Colegio" no se guardaba: el catálogo distingue 9°-10° de 11° y la respuesta
    no alcanza para elegir, así que el extractor se abstenía (bien hecho).
 2. Sin etapa, el filtro C-4 descartaba el grado y el año de nacimiento como
    "datos que no le aplican" — aunque el extractor los hubiera leído bien.
 3. El extractor recibía "11" o "2009" sin la pregunta al lado, y el bot sólo
    veía los últimos 16 mensajes.

Se mockea la FRONTERA (`call_claude_tool`, `call_claude_chat`), no `extraer`:
así el test pasa por el extractor real, su prompt y su validación. Para probar
que el test sirve: revertir cualquiera de los tres arreglos lo hace fallar.
"""
from __future__ import annotations

from app.services import fact_extractor as fe
from app.services import onboarding_conversacional as oc

PREGUNTA_GRADO = "¿En qué grado estás?"
PREGUNTA_ANIO = "Once, entonces las decisiones están cerca. ¿En qué año naciste?"


def _modelo_falso(monkeypatch, hechos_que_devuelve):
    """Reemplaza las dos llamadas al modelo · guarda lo que se les mandó."""
    visto = {}

    def falso_tool(prompt, **kw):
        visto["prompt_extractor"] = prompt
        return {"hechos": hechos_que_devuelve}, {"model": "x"}

    def falso_chat(mensajes, system, **kw):
        visto["mensajes"] = mensajes
        visto["system"] = system
        return "Cuéntame más.", {"model": "x"}

    monkeypatch.setattr(fe, "call_claude_tool", falso_tool)
    monkeypatch.setattr(oc, "call_claude_chat", falso_chat)
    return visto


def _historial(*preguntas_y_respuestas):
    turnos = []
    for i, texto in enumerate(preguntas_y_respuestas):
        turnos.append({"role": "assistant" if i % 2 == 0 else "user", "content": texto})
    return turnos


# --- 1 · el extractor ve la pregunta ---------------------------------------


def test_el_extractor_recibe_la_ultima_pregunta_del_bot(monkeypatch):
    # Una frase que no está en el catálogo: "¿En qué grado estás?" sí lo está, y
    # con ella el test pasaba aunque la pregunta nunca llegara al extractor.
    pregunta = "Genial que estés en el colegio. ¿Y en qué grado vas ahora mismo?"
    visto = _modelo_falso(monkeypatch, [])
    historial = _historial(oc.SALUDO, "Colegio", pregunta)
    oc.responder("11", historial, {}, session_id="t")
    assert pregunta in visto["prompt_extractor"]


def test_el_prompt_del_extractor_explica_las_respuestas_cortas():
    from app.core.ai_client import load_prompt

    texto = load_prompt(fe.PROMPT_NAME)
    assert "{pregunta_previa}" in texto
    assert "respuesta corta se lee contra la pregunta" in texto


def test_sin_pregunta_previa_el_extractor_no_rompe(monkeypatch):
    # El bot comercial llama a `extraer` sin el parámetro nuevo.
    visto = _modelo_falso(monkeypatch, [])
    fe.extraer("hola", {}, session_id="t")
    assert "{pregunta_previa}" not in visto["prompt_extractor"]


# --- 2 · el grado dice la etapa --------------------------------------------


def test_responder_11_al_grado_guarda_grado_y_etapa(monkeypatch):
    _modelo_falso(monkeypatch, [{"id": "grade", "valor": "11", "confianza": "alta"}])
    historial = _historial(oc.SALUDO, "Colegio", PREGUNTA_GRADO)
    _, actualizados, _ = oc.responder("11", historial, {}, session_id="t")
    assert actualizados["grade"] == "11"
    assert actualizados["life_stage"] == "high_school"


def test_9_y_10_son_colegio_temprano(monkeypatch):
    for grado in ("9", "10"):
        _modelo_falso(monkeypatch, [{"id": "grade", "valor": grado, "confianza": "alta"}])
        _, actualizados, _ = oc.responder(grado, _historial(PREGUNTA_GRADO), {}, session_id="t")
        assert actualizados["life_stage"] == "high_school_early"


def test_el_grado_corrige_la_etapa_de_colegio_equivocada(monkeypatch):
    # Dijo "estoy en el colegio" y quedó como 9°-10°, luego aclara que está en 11°.
    _modelo_falso(monkeypatch, [{"id": "grade", "valor": "11", "confianza": "alta"}])
    previos = {"life_stage": "high_school_early"}
    _, actualizados, _ = oc.responder("11", _historial(PREGUNTA_GRADO), previos, session_id="t")
    assert actualizados["life_stage"] == "high_school"


def test_el_grado_no_vuelve_colegial_a_un_universitario(monkeypatch):
    _modelo_falso(monkeypatch, [{"id": "grade", "valor": "11", "confianza": "alta"}])
    previos = {"life_stage": "university"}
    _, actualizados, _ = oc.responder("11", _historial("x"), previos, session_id="t")
    assert actualizados["life_stage"] == "university"


def test_con_el_grado_ya_no_se_pregunta_la_etapa_ni_el_grado(monkeypatch):
    _modelo_falso(monkeypatch, [{"id": "grade", "valor": "11", "confianza": "alta"}])
    _, actualizados, _ = oc.responder("11", _historial(PREGUNTA_GRADO), {}, session_id="t")
    pendientes = oc.catalogo.faltantes(actualizados)
    assert "life_stage" not in pendientes
    assert "grade" not in pendientes


# --- 3 · sin etapa, el año de nacimiento no se tira ------------------------


def test_el_anio_de_nacimiento_se_guarda_aunque_falte_la_etapa(monkeypatch):
    # Así le pasaba a Sandra: el año llegaba antes de que la etapa quedara guardada.
    _modelo_falso(monkeypatch, [{"id": "birthdate", "valor": "2009", "confianza": "alta"}])
    _, actualizados, _ = oc.responder("2009", _historial(PREGUNTA_ANIO), {}, session_id="t")
    assert actualizados["birthdate"] == 2009


def test_con_etapa_conocida_lo_que_no_aplica_se_sigue_descartando(monkeypatch):
    # El filtro C-4 sigue vivo: el presupuesto no se le guarda a un colegial.
    _modelo_falso(monkeypatch, [{"id": "budget", "valor": "15k_30k", "confianza": "alta"}])
    previos = {"life_stage": "high_school", "grade": "11"}
    _, actualizados, _ = oc.responder("unos 20 mil", _historial("x"), previos, session_id="t")
    assert "budget" not in actualizados


# --- 4 · el bot ve la conversación entera ----------------------------------


def test_el_bot_ve_una_conversacion_larga_completa(monkeypatch):
    visto = _modelo_falso(monkeypatch, [])
    # 40 mensajes: la de Sandra pasó de 30. Con el tope viejo (16) el primero se perdía.
    historial = _historial(*[f"mensaje {i}" for i in range(40)])
    oc.responder("otra cosa", historial, {}, session_id="t")
    contenidos = [m["content"] for m in visto["mensajes"]]
    assert "mensaje 0" in contenidos
    assert len(contenidos) == 41


def test_el_prompt_prohibe_preguntar_lo_que_ya_respondio():
    from app.core.ai_client import load_prompt

    texto = load_prompt(oc.PROMPT_NAME)
    assert "Nunca preguntes algo que ya te respondió en esta conversación" in texto
