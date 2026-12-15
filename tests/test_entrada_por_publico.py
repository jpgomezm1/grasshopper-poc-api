"""La entrada por público del perfil gratis (2026-12-15).

Lo que protegen estos tests:
 1. Que cada público mande solo lo que se le preguntó, y que a un estudiante de
    colegio la falta de presupuesto no lo rechace ni le baje el puntaje.
 2. Que papá o mamá reciba un enlace para su hijo, que sirva una sola vez y que
    **ni el presupuesto ni lo que le preocupa** lleguen a la cuenta del hijo.
 3. Que el chat abra con lo que ya se sabe, y que lo que dijo la familia se
    presente como opinión de la familia.
 4. Que a quien ya había hecho sus tests, Motivadores no le baje el avance.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.data import permisos as matriz
from app.services import avance_service, invitacion_familia, prospectos_service
from app.services.bot_gratuito_scoring import puntuar
from app.services.bot_gratuito_traspaso import hechos_desde_respuestas, perfil_de
from app.services.onboarding_conversacional import _bloque_perfil_gratis
from tests.test_bot_gratuito_b4 import URL, _leads, _pedido, app_db  # noqa: F401
from tests.test_bot_gratuito_traspaso_b7 import IMPORTAR, INICIO, _cuenta, _entrar, _usuario

CARRERA = {"who": "colegio", "stage": "11", "meta": "carrera", "spark": "I", "motor": "LOG",
           "dest": "ext", "extra": "ib"}
INTERCAMBIO = {"who": "colegio", "stage": "10", "meta": "intercambio", "spark": "A", "motor": "IMP",
               "busca": "idioma", "extra": "eu"}
POSGRADO = {"who": "uni", "stage": "u4", "meta": "posgrado", "spark": "E", "motor": "EST",
            "busca": "ascender", "dest": "both", "budget": "b2"}
SEMESTRE = {"who": "uni", "stage": "u2", "meta": "semestre", "spark": "S", "motor": "IMP",
            "busca": "cultura", "extra": "eu", "budget": "b1"}
CLARIDAD = {"who": "uni", "stage": "pw", "meta": "claridad", "spark": "C", "motor": "SEG",
            "busca": "muchas", "dest": "local", "budget": "nose"}
PADRE = {"who": "padre", "stage": "10", "spark": "S", "motor": "SEG", "dest": "nose",
         "budget": "b1", "extra": "costo", "materias": "Biología"}


# --- 1 · qué se acepta y cómo se puntúa -------------------------------------


@pytest.mark.parametrize("respuestas", [CARRERA, INTERCAMBIO, POSGRADO, SEMESTRE, CLARIDAD, PADRE])
def test_cada_publico_manda_solo_lo_suyo(app_db, respuestas):
    app, Sesion = app_db
    with TestClient(app) as c:
        r = c.post(URL, json=_pedido(respuestas=respuestas))
    assert r.status_code == 200, r.text
    assert _leads(Sesion)[0].hechos["respuestas"] == respuestas


@pytest.mark.parametrize("respuestas, falta", [
    ({**POSGRADO, "budget": ""}, "budget"),   # quien paga sí lo contesta
    ({**PADRE, "budget": ""}, "budget"),
    ({**INTERCAMBIO, "busca": ""}, "busca"),
    ({**CARRERA, "dest": ""}, "dest"),
])
def test_lo_que_si_se_le_pregunta_es_obligatorio(app_db, respuestas, falta):
    app, _ = app_db
    with TestClient(app) as c:
        r = c.post(URL, json=_pedido(respuestas=respuestas))
    assert r.status_code == 422
    assert falta in r.json()["detail"]


def test_la_meta_tiene_que_ser_de_su_publico(app_db):
    app, _ = app_db
    with TestClient(app) as c:
        assert c.post(URL, json=_pedido(respuestas={**CARRERA, "meta": "posgrado"})).status_code == 422


def test_sin_presupuesto_el_de_colegio_puntua_sobre_lo_que_se_le_pregunto():
    v = puntuar(CARRERA, "now")                          # 2+2+2 de 6
    assert (v.puntos, v.score, v.banda) == (6, 100, "hot")
    assert not any("presupuesto:" in m for m in v.motivos if m.startswith("+"))
    assert "total 6 de 6 (reglas del demo de Verónica)" in v.motivos
    noveno = {**CARRERA, "stage": "9"}
    assert puntuar(noveno, "now").banda == "warm"        # 4 de 6
    assert puntuar(noveno, "later").banda == "cold"      # 2 de 6 = 33 %


def test_quien_busca_intercambio_ya_dijo_que_es_en_el_exterior():
    assert "+2 destino: en el exterior" in puntuar(INTERCAMBIO, "soon").motivos


def test_la_bandeja_dice_que_busca(app_db):
    app, Sesion = app_db
    with TestClient(app) as c:
        c.post(URL, json=_pedido(respuestas=INTERCAMBIO))
        c.post(URL, json=_pedido(respuestas=PADRE))
    busca = {prospectos_service._desde_bot(l).resumen for l in _leads(Sesion)}
    assert busca == {"Hacer un intercambio · busca mejorar un idioma · le atrae Europa",
                     "Le preocupa el costo"}


# --- 2 · papá o mamá invita a su hijo ----------------------------------------


def test_solo_papa_o_mama_recibe_enlace(app_db):
    app, _ = app_db
    with TestClient(app) as c:
        assert c.post(URL, json=_pedido(respuestas=CARRERA)).json()["invitacion"] is None
        token = c.post(URL, json=_pedido(respuestas=PADRE)).json()["invitacion"]
        r = c.get(f"/api/v1/bot-gratuito/invitacion/{token}")
    assert r.status_code == 200
    # Solo el nombre de quien invita.
    assert r.json() == {"invita": "Sara"}


def test_el_hijo_entra_con_el_grado_y_sin_lo_privado_de_la_familia(app_db):
    app, Sesion = app_db
    uid = _cuenta(Sesion, "hijo@grasshopper.dev")
    with TestClient(app) as c:
        token = c.post(URL, json=_pedido(respuestas=PADRE)).json()["invitacion"]
        # Días después: el id a secas ya no serviría (2 horas), el enlace sí.
        db = Sesion()
        from app.db.models import BotConversation
        db.query(BotConversation).update({"created_at": datetime.utcnow() - timedelta(days=5)})
        db.commit()
        db.close()
        h = _entrar(c, "hijo@grasshopper.dev")
        assert c.post(IMPORTAR, json={"invitacion": token}, headers=h).json()["importado"] is True
        inicio = c.get(INICIO, headers=h).json()

    u = _usuario(Sesion, uid)
    assert u.grade == 10
    assert u.onboarding_answers["_perfil_gratis"] == {
        "de": "familia", "stage": "10", "spark": "S", "motor": "SEG", "materias": "Biología",
    }
    guardado = json.dumps(u.onboarding_answers, ensure_ascii=False) + json.dumps(inicio, ensure_ascii=False)
    for privado in ("b1", "budget", "presupuesto", "costo", "hasta_10k"):
        assert privado not in guardado
    # Se presenta como lo que es, y la bienvenida no se salta.
    assert inicio["bienvenida"] is True
    assert "Tu familia hizo la primera parte" in inicio["respuesta"]


def test_el_enlace_sirve_para_una_sola_cuenta(app_db):
    app, Sesion = app_db
    _cuenta(Sesion, "uno@grasshopper.dev")
    dos = _cuenta(Sesion, "dos@grasshopper.dev")
    with TestClient(app) as c:
        token = c.post(URL, json=_pedido(respuestas=PADRE)).json()["invitacion"]
        c.post(IMPORTAR, json={"invitacion": token}, headers=_entrar(c, "uno@grasshopper.dev"))
        r = c.post(IMPORTAR, json={"invitacion": token}, headers=_entrar(c, "dos@grasshopper.dev"))
        assert r.json()["importado"] is False
        assert c.get(f"/api/v1/bot-gratuito/invitacion/{token}").status_code == 404
    assert _usuario(Sesion, dos).onboarding_answers == {}


def test_un_enlace_alterado_vencido_o_de_otro_publico_no_sirve(app_db):
    app, Sesion = app_db
    with TestClient(app) as c:
        token = c.post(URL, json=_pedido(respuestas=PADRE)).json()["invitacion"]
        c.post(URL, json=_pedido(respuestas=CARRERA))
    db = Sesion()
    from app.db.models import BotConversation

    try:
        assert invitacion_familia.prospecto_de(db, token) is not None
        otra_letra = "0" if token[-1] != "0" else "1"
        for malo in (token[:-1] + otra_letra, token[:32], "", None, "ñ" * len(token), "z" * len(token)):
            assert invitacion_familia.prospecto_de(db, malo) is None
        for lead in db.query(BotConversation).all():
            if lead.hechos["respuestas"]["who"] != "padre":
                assert invitacion_familia.prospecto_de(db, invitacion_familia.crear(lead.id)) is None
        db.query(BotConversation).update({"created_at": datetime.utcnow() - timedelta(days=61)})
        db.commit()
        assert invitacion_familia.prospecto_de(db, token) is None
    finally:
        db.close()


# --- 3 · el chat abre con el perfil gratis ------------------------------------


def test_a_que_vino_no_se_le_vuelve_a_preguntar():
    assert hechos_desde_respuestas(CARRERA)["main_goal"] == ["discover"]
    assert hechos_desde_respuestas(INTERCAMBIO)["main_goal"] == ["learn_language"]
    assert hechos_desde_respuestas(INTERCAMBIO)["international_interest"] == "intl_yes"
    assert "international_interest" not in hechos_desde_respuestas({**INTERCAMBIO, "meta": "ambos"})
    assert hechos_desde_respuestas(CLARIDAD)["life_stage"] == "working"


def test_el_presupuesto_nunca_queda_en_el_perfil():
    for r in (POSGRADO, SEMESTRE, CLARIDAD, PADRE):
        assert "budget" not in perfil_de(r)


def test_el_chat_abre_con_lo_que_ya_sabe_y_algo_suyo(app_db):
    app, Sesion = app_db
    _cuenta(Sesion, "nuevo@grasshopper.dev")
    with TestClient(app) as c:
        lead = c.post(URL, json=_pedido(respuestas={**CARRERA, "flow": "Programar"})).json()["lead_id"]
        h = _entrar(c, "nuevo@grasshopper.dev")
        c.post(IMPORTAR, json={"lead_id": lead}, headers=h)
        inicio = c.get(INICIO, headers=h).json()
        tablero = c.get("/api/v1/me/dashboard", headers=h).json()
    texto = inicio["respuesta"]
    assert "te llama la atención investigar" in texto
    assert "viniste a elegir qué carrera estudiar" in texto
    assert "año naciste" not in texto            # antes era lo primero que leía
    assert inicio["perfil_gratis"]["spark"] == "I"
    assert tablero["perfil_gratis"]["motor"] == "LOG"


def test_al_modelo_se_le_dice_que_es_opinion_de_la_familia():
    assert "opinión de su familia" in _bloque_perfil_gratis(perfil_de(PADRE))
    assert "costo" not in _bloque_perfil_gratis(perfil_de(PADRE))
    assert "no se lo repitas" in _bloque_perfil_gratis(perfil_de(CARRERA))
    assert _bloque_perfil_gratis(None) == ""


# --- 4 · Motivadores no le baja el avance a quien ya iba adelante ---------------


@pytest.mark.parametrize("tramo", ["grado_11", "profesional"])
def test_quien_ya_termino_sus_tests_sigue_en_cien(tramo):
    viejos = {t for t in matriz.TESTS_POR_TRAMO[tramo] if t != "motivadores"}

    def avance(hechos):
        return avance_service.calcular(
            tramo=tramo, onboarding_completo=True, tests_hechos=hechos,
            tests_hechos_n=len(hechos), ingles_hecho=True, rutas_activas=1,
        ).porcentaje

    assert avance(viejos) == 100
    assert avance(viejos | {"motivadores"}) == 100
    # A quien empieza sí se le pide, y de primero.
    assert matriz.tests_de_su_ruta(tramo, set())[0] == "motivadores"
    # En 10° siempre fue de su ruta: no se le quita a nadie.
    assert "motivadores" in matriz.tests_de_su_ruta("grado_10", {"bigfive"})


def test_el_saludo_no_vuelve_a_preguntar_las_materias_que_ya_escribio():
    from app.services.onboarding_conversacional import primer_mensaje

    perfil = {"de": "propio", "spark": "I", "motor": "LOG", "meta": "carrera", "materias": "biología  y química"}
    texto = primer_mensaje({"life_stage": "high_school_11_12"}, desde_bot=True, perfil=perfil)
    assert "También me dijiste que te gusta: biología y química." in texto
    assert "Además de lo que ya me contaste, ¿qué te gusta hacer o qué te interesa?" in texto
