"""Lo que encontró la revisión de colegio, programa y familia (T1) · 2026-12."""
from __future__ import annotations

import csv
import io
from datetime import datetime, timedelta

import pytest

from tests.test_bot_gratuito_b4 import app_db  # noqa: F401
from tests.test_equipo_roles import _avisos, buzon, mundo  # noqa: F401

PRIORITARIA = "Señales que necesitan atención"


@pytest.fixture(autouse=True)
def _limpio():
    from app.core.rate_limiter import limiter
    from app.services import school_panel_service as sps

    limiter.reset()
    sps._DASHBOARD_CACHE.clear()
    sps._REPORTS_CACHE.clear()


def _invitar(m, alumno, correo):
    return m.pedir("rectora", "POST", f"/school/me/students/{m.ids[alumno]}/invite-parents",
                   json={"emails": [{"email": correo, "relationship": "mother"}]})


def _hijos(m, quien):
    return {h["student_name"] for h in m.pedir(quien, "GET", "/parent/me").json()["children"]}


def _aceptar(m, quien, token):
    ruta = f"/invitations/{token}/accept"
    if quien is None:
        return m.cliente.post("/api/v1" + ruta, json={"password": "clave-larga-1", "acepta_tratamiento_datos": True})
    return m.pedir(quien, "POST", ruta, json={"password": "no-se-usa-1"})


# --- 2 · nadie queda vinculado sin aceptar ----------------------------------------


def test_un_acudiente_con_cuenta_no_queda_vinculado_hasta_aceptar(mundo, buzon):  # noqa: F811
    m = mundo
    r = _invitar(m, "beto", "Mama@eq.dev")
    d = r.json()
    assert r.status_code == 200 and (d["invited"], d["emails_sent"]) == (1, 1), r.text
    assert d["links"][0]["email_sent"] is True and buzon[0]["to"] == "mama@eq.dev"
    assert _hijos(m, "mama") == {"Ana"}
    assert m.pedir("mama", "GET", f"/parent/children/{m.ids['beto']}/profile").status_code in (403, 404)
    ficha = m.pedir("rectora", "GET", f"/school/me/students/{m.ids['beto']}/parents").json()
    assert [x["email"] for x in ficha["pending"]] == ["mama@eq.dev"]
    assert "mama@eq.dev" not in [x["email"] for x in ficha["items"]]

    token = d["links"][0]["accept_url"].rsplit("/", 1)[1]
    (aviso,) = _avisos(m, "mama", "parent.invitation")
    assert aviso.data["navigate_to"] == f"/invite/{token}" and "Beto" in aviso.body

    # Sin sesión, o con la de otra cuenta, no.
    assert _aceptar(m, None, token).status_code == 401
    r = _aceptar(m, "papa", token)
    assert r.status_code == 403 and "otro correo" in r.json()["detail"]
    assert _hijos(m, "mama") == {"Ana"}

    assert _aceptar(m, "mama", token).status_code == 200
    assert _hijos(m, "mama") == {"Ana", "Beto"}
    assert _avisos(m, "mama", "parent.invitation")[0].read_at is not None
    assert _aceptar(m, "mama", token).status_code == 410
    # Ya vinculada: no se repite la invitación.
    d = _invitar(m, "beto", "mama@eq.dev").json()
    assert (d["invited"], d["already_linked"], d["links"]) == (0, ["mama@eq.dev"], [])


def test_aceptar_una_no_acepta_la_de_otro_estudiante(mundo, buzon):  # noqa: F811
    from app.db import models as M

    m = mundo
    s = m.Sesion()
    otro = M.User(email="otro-est@eq.dev", name="Otro", hashed_password="x", role=M.UserRole.STUDENT, school_id=m.ids["norte"])
    s.add(otro)
    s.commit()
    m.ids["otro"] = otro.id
    s.close()
    token = _invitar(m, "beto", "mama@eq.dev").json()["links"][0]["accept_url"].rsplit("/", 1)[1]
    _invitar(m, "otro", "mama@eq.dev")
    assert _aceptar(m, "mama", token).status_code == 200
    assert _hijos(m, "mama") == {"Ana", "Beto"}


def test_sin_proveedor_la_respuesta_no_promete_el_correo_y_reenviar_cambia_el_aviso(mundo):  # noqa: F811
    m = mundo
    d = _invitar(m, "beto", "mama@eq.dev").json()
    assert d["emails_sent"] == 0 and d["links"][0]["email_sent"] is False
    iid = m.pedir("rectora", "GET", "/school/me/invitations?role=parent").json()["items"][0]["id"]
    r = m.pedir("rectora", "POST", f"/school/me/invitations/{iid}/resend").json()
    assert r["email_sent"] is False
    (aviso,) = _avisos(m, "mama", "parent.invitation")
    assert aviso.data["navigate_to"] == "/invite/" + r["accept_url"].rsplit("/", 1)[1]


def test_una_cuenta_de_acudiente_suspendida_no_se_abre_con_el_enlace(mundo, buzon):  # noqa: F811
    from app.db import models as M

    m = mundo
    s = m.Sesion()
    s.get(M.User, m.ids["mama"]).is_active = False
    s.commit()
    token = _invitar(m, "beto", "mama@eq.dev").json()["links"][0]["accept_url"].rsplit("/", 1)[1]
    assert _aceptar(m, None, token).status_code == 403
    s.expire_all()
    assert s.get(M.User, m.ids["mama"]).is_active is False
    # Y si el estudiante cambió de colegio, tampoco hay a quién vincular.
    s.get(M.User, m.ids["mama"]).is_active = True
    s.get(M.User, m.ids["beto"]).school_id = m.ids["sur"]
    s.commit()
    s.close()
    assert _aceptar(m, "mama", token).status_code == 410


# --- 15 · la invitación dice a qué tipo de organización -----------------------------


def test_la_invitacion_publica_dice_el_tipo_y_nada_sin_token(mundo, buzon):  # noqa: F811
    m = mundo
    for quien, tipo in (("rectora", "colegio"), ("coord", "programa")):
        r = m.pedir(quien, "POST", "/school/me/invitations", json={"email": f"{tipo}@eq.dev", "role": "student"})
        d = m.cliente.get("/api/v1/invitations/" + r.json()["accept_url"].rsplit("/", 1)[1]).json()
        assert d["school_tipo"] == tipo and d["requires_auth"] is False
    token = _invitar(m, "beto", "mama@eq.dev").json()["links"][0]["accept_url"].rsplit("/", 1)[1]
    assert m.cliente.get("/api/v1/invitations/" + token).json()["requires_auth"] is True
    r = m.cliente.get("/api/v1/invitations/mama@eq.dev")
    assert r.status_code == 404 and "requires_auth" not in r.text


# --- 3 · la alerta, sin lo clínico para la administración ------------------------------


def test_el_colegio_no_recibe_el_contenido_de_la_alerta(mundo):  # noqa: F811
    from app.db import models as M

    m = mundo
    s = m.Sesion()
    a, vieja = (
        M.ClinicalAlert(student_user_id=m.ids["ana"], school_id=m.ids["norte"], severity="high",
                        pattern_type="riesgo_critico", summary="frase reservada")
        for _ in range(2)
    )
    caso = M.StudentCaseFollowup(student_user_id=m.ids["ana"], school_id=m.ids["norte"], case_type="emocional",
                                 title="Riesgo crítico", description="Auto-creado desde alerta clínica · riesgo_critico")
    manual = M.StudentCaseFollowup(student_user_id=m.ids["ana"], school_id=m.ids["norte"], case_type="otro",
                                   title="Cambio de ciudad", description="Se muda en enero.")
    s.add_all([a, vieja, caso, manual])
    s.flush()
    vieja.case_id = caso.id
    aid, cid = str(a.id), str(caso.id)
    s.commit()
    s.close()

    def limpio(texto):
        return not any(x in texto.lower() for x in ("riesgo", "crítico", "critico", "frase reservada"))

    r = m.pedir("rectora", "GET", "/school/me/clinical-alerts")
    assert limpio(r.text) and {x["pattern_type"] for x in r.json()} == {PRIORITARIA}
    assert {x["severity"] for x in r.json()} == {"high"} and r.json()[0]["summary"] is None
    r = m.pedir("psico", "GET", "/school/me/clinical-alerts").json()
    assert r[0]["pattern_type"] == "riesgo_critico" and r[0]["summary"] == "frase reservada"

    # Aunque la pantalla mande el nombre de la señal como título.
    r = m.pedir("rectora", "POST", f"/school/me/clinical-alerts/{aid}/ack",
                json={"create_case": True, "case_title": "Riesgo crítico", "case_type": "emocional"})
    assert r.status_code == 200, r.text
    nuevo = r.json()["case_id"]
    r = m.pedir("rectora", "GET", "/school/me/cases")
    casos = {c["id"]: c for c in r.json()}
    assert limpio(r.text) and casos[nuevo]["title"] == casos[cid]["title"] == PRIORITARIA
    assert "Cambio de ciudad" in r.text and "Se muda en enero." in r.text
    r = m.pedir("rectora", "PATCH", f"/school/me/cases/{cid}", json={"status": "in_progress"})
    assert r.status_code == 200 and limpio(r.text)
    # Psicología ve el viejo tal como se escribió; el nuevo nació neutro.
    casos = {c["id"]: c for c in m.pedir("psico", "GET", "/school/me/cases").json()}
    assert casos[cid]["title"] == "Riesgo crítico" and casos[nuevo]["title"] == PRIORITARIA


# --- 5 y 6 · familia -------------------------------------------------------------------


def test_el_aviso_abre_su_mensaje(mundo):  # noqa: F811
    m = mundo
    ids = [m.pedir("rectora", "POST", "/school/me/mass-messages",
                   json={"subject": f"M{i}", "body": "b", "audience": "parents"}).json()["id"] for i in range(2)]
    rutas = {a.data["navigate_to"] for a in _avisos(m, "mama", "mass_message_received")}
    assert rutas == {f"/parent/messages?mensaje={i}" for i in ids}


def test_solo_la_ultima_version_queda_por_firmar(mundo):  # noqa: F811
    from app.db import models as M

    m = mundo
    s = m.Sesion()
    docs = [M.SchoolLegalDocument(school_id=m.ids["norte"], type=t, version=v, content="x",
                                  created_at=datetime.utcnow() - timedelta(days=d))
            for t, v, d in (("privacy", "1", 9), ("privacy", "2", 5), ("privacy", "3", 1), ("terms", "1", 7), ("other", "a", 6), ("other", "b", 4))]
    s.add_all(docs)
    s.flush()
    s.add(M.SchoolLegalSignature(document_id=docs[0].id, signer_user_id=m.ids["mama"]))
    ultima = str(docs[2].id)
    s.commit()
    s.close()

    def ver():
        d = m.pedir("mama", "GET", "/parent/legal-documents/history").json()
        return ({(x["type"], x["version"]) for x in d["pending"]}, {(x["type"], x["version"]) for x in d["signed"]}, d)

    pendientes, firmados, d = ver()
    otros = {("other", "a"), ("other", "b")}  # documentos distintos: no se reemplazan
    assert pendientes == {("privacy", "3"), ("terms", "1")} | otros and firmados == {("privacy", "1")}
    nueva = next(x for x in d["pending"] if x["type"] == "privacy")
    assert nueva["requires_resign"] is True and nueva["signed_version"] == "1"
    assert m.pedir("mama", "POST", "/parent/legal-documents/sign", json={"document_id": ultima}).status_code == 201
    pendientes, firmados, _ = ver()
    assert pendientes == {("terms", "1")} | otros and firmados == {("privacy", "1"), ("privacy", "3")}


# --- 10, 11 y 12 · textos ------------------------------------------------------------------


def test_los_requisitos_se_leen():
    from app.api.v1.programas_colegio import _requisitos_legibles

    assert _requisitos_legibles({"gpa": 3.5, "exam": "Portafolio corto", "interview": True, "courses": ["Arte", "Física"],
                                 "carta_de_motivo": "una", "sat": None}) == [
        "Promedio: 3,5", "Examen: Portafolio corto", "Entrevista: sí", "Materias previas: Arte, Física", "Carta de motivo: una"]


def test_un_grupo_repetido_se_explica(mundo):  # noqa: F811
    m = mundo
    r = m.pedir("rectora", "POST", "/school/me/cohorts", json={"key": "11a", "label": "11A"})
    assert r.status_code == 409 and r.json()["detail"] == "Ya hay un grupo con ese nombre este año."
    m.pedir("rectora", "DELETE", f"/school/me/cohorts/{m.ids['g11a']}")
    r = m.pedir("rectora", "POST", "/school/me/cohorts", json={"key": "11a", "label": "11A"})
    assert r.json()["detail"].endswith("Está archivado.")


def test_la_lista_descargada_esta_en_espanol(mundo):  # noqa: F811
    from app.db import models as M

    m = mundo
    s = m.Sesion()
    s.get(M.User, m.ids["beto"]).name = "=HYPERLINK(1)"
    s.commit()
    s.close()
    r = m.pedir("rectora", "GET", "/school/me/students/export.csv")
    filas = {f["Correo"]: f for f in csv.DictReader(io.StringIO(r.content.decode("utf-8-sig")))}
    ana = filas["ana@eq.dev"]
    assert (ana["Estudiante"], ana["Grado"], ana["Grupo"], ana["Armó su perfil"]) == ("Ana", "11", "11A", "No")
    assert ana["Estado"] in ("Sin empezar", "En proceso", "Completo", "Detenido")
    assert datetime.strptime(ana["Creó su cuenta"], "%d/%m/%Y")
    assert filas["beto@eq.dev"]["Estudiante"].startswith("'=") and filas["beto@eq.dev"]["Grupo"] == ""
    assert str(m.ids["ana"]) not in r.text


# --- 13 · la etapa del recorrido ---------------------------------------------------------------


def test_la_etapa_sale_de_lo_que_hizo():
    from app.services.avance_service import calcular
    from app.services.tablero_anonimo_service import etapa_de

    def etapa(tests=(), onboarding=True, rutas=0, aplica=False, empezo=True, tramo="grado_9"):
        a = calcular(tramo=tramo, onboarding_completo=onboarding, tests_hechos=set(tests), tests_hechos_n=len(tests),
                     ingles_hecho=False, rutas_activas=rutas)
        return etapa_de(a, empezo=empezo, aplica=aplica)

    from app.data.permisos import tests_de_su_ruta

    todos = tests_de_su_ruta("grado_9", set())
    assert todos
    assert etapa(onboarding=False, empezo=False) == "sin_empezar"
    assert etapa(onboarding=False) == etapa() == "conociendose"
    assert etapa(tests=todos) == "explorando"
    assert etapa(tests=todos, rutas=1) == "decidiendo"
    assert etapa(rutas=1, aplica=True) == "preparandose"


def test_el_tablero_muestra_etapas_y_esconde_los_grupos_pequenos(mundo):  # noqa: F811
    from datetime import date

    from app.db import models as M

    m = mundo
    s = m.Sesion()
    gente = [M.User(email=f"p{i}@eq.dev", hashed_password="x", role=M.UserRole.STUDENT, school_id=m.ids["prog"],
                    onboarding_status=M.OnboardingStatus.NOT_STARTED if i < 6 else M.OnboardingStatus.COMPLETED)
             for i in range(15)]
    s.add_all(gente)
    s.flush()
    for u in gente[12:]:  # 3 preparándose: menos de 5, no salen
        s.add(M.AplicacionUniversidad(user_id=u.id, universidad="U", pais="colombia", fecha_limite=date(2027, 1, 1)))
    s.commit()
    s.close()
    t = m.pedir("coord", "GET", "/school/me/tablero").json()
    assert t["por_etapa"] == [{"categoria": "Sin empezar", "personas": 6}, {"categoria": "Conociéndose", "personas": 6}]


# --- 27 · reportes por grupo y la lista exacta ---------------------------------------------------


def test_los_reportes_por_grupo_y_la_lista_que_cuenta_la_frase(mundo):  # noqa: F811
    from app.db import models as M

    m = mundo
    s = m.Sesion()
    for quien, test in (("ana", "mbti"), ("ana", "holland"), ("beto", "holland")):
        s.add(M.VocationalTestResult(user_id=m.ids[quien], test_id=test, answers={},
                                     scores={"_extras": {"type": "INTJ"}} if test == "mbti" else {"R": 5, "I": 1}))
    s.add(M.ConsolidatedProfileCache(user_id=m.ids["beto"], profile_hash="x", profile_data={}, recommendations_data=[]))
    s.commit()
    s.close()
    g = f"cohort_id={m.ids['g11a']}"

    todo = m.pedir("rectora", "GET", "/school/me/reports").json()
    grupo = m.pedir("rectora", "GET", f"/school/me/reports?{g}").json()
    assert todo["tests_sin_perfil"] == grupo["tests_sin_perfil"] == 1
    assert todo["intereses"][0]["estudiantes"] == 2 and grupo["intereses"][0]["estudiantes"] == 1
    assert grupo["distribution_mbti"][0]["code"] == "INTJ"
    # La caché no mezcla el grupo con todo el colegio.
    assert m.pedir("rectora", "GET", "/school/me/reports").json()["intereses"] == todo["intereses"]
    assert m.pedir("rectora", "GET", "/school/me/dashboard").json()["total_students"] == 2
    assert m.pedir("rectora", "GET", f"/school/me/dashboard?{g}").json()["total_students"] == 1

    def embudo(cola=""):
        d = m.pedir("rectora", "GET", "/school/me/dashboard-rich" + cola).json()
        return {f["stage_key"]: f["count"] for f in d["funnel"]}, sum(map(sum, d["activity_heatmap"])), len(d["cohorts_kpis"])

    e, entradas, _ = embudo()
    # QA #17 · el embudo sale del avance: ya no cuenta el perfil de IA en caché.
    assert (e["registered"], e["started"], e["tests_completed"], e["completed"], entradas) == (2, 2, 2, 0, 3)
    e, entradas, n = embudo("?" + g)
    assert (e["registered"], e["started"], e["tests_completed"], e["completed"], entradas, n) == (1, 1, 1, 0, 2, 1)

    lista = m.pedir("rectora", "GET", "/school/me/students?min_tests=1&has_profile=false").json()
    assert [i["name"] for i in lista["items"]] == ["Ana"] and lista["total"] == todo["tests_sin_perfil"]
    assert m.pedir("rectora", "GET", "/school/me/students?has_profile=true").json()["total"] == 1

    for ruta in ("reports", "dashboard", "dashboard-rich"):
        assert m.pedir("rectora", "GET", f"/school/me/{ruta}?cohort_id={m.ids['gsur']}").status_code == 404
        assert m.pedir("mama", "GET", f"/school/me/{ruta}?{g}").status_code == 403


def test_antes_de_aceptar_solo_se_dice_el_primer_nombre():
    from app.services.correos_equipo import solo_primer_nombre

    assert solo_primer_nombre("  Samuel Ospina Ruiz ") == "Samuel"
    assert solo_primer_nombre(None) == solo_primer_nombre(" ") == "un estudiante"


def test_el_aviso_y_el_correo_no_llevan_el_apellido():
    from datetime import datetime
    from types import SimpleNamespace as N

    from app.services import correos_equipo

    inv = N(role="parent", expires_at=datetime(2026, 12, 30), email="x@eq.dev")
    correo = correos_equipo.invitacion(inv, N(name="Colegio"), "https://x/invite/t", estudiante="Samuel Ospina")
    assert "Samuel" in str(vars(correo) if hasattr(correo, "__dict__") else correo)
    assert "Ospina" not in str(vars(correo) if hasattr(correo, "__dict__") else correo)
