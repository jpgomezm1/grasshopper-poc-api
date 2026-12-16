"""Lo que encontró la revisión de psicología y asesoría (T2) · 2026-12."""
from __future__ import annotations

import csv
import io
from datetime import datetime, timedelta

import pytest

from tests.test_bot_gratuito_b4 import app_db  # noqa: F401
from tests.test_equipo_fallos_t1 import _limpio  # noqa: F401
from tests.test_equipo_roles import _agendar, buzon, mundo  # noqa: F401


def _cuenta(m, clave, rol, escuela=None, **k):
    from app.db import models as M

    s = m.Sesion()
    u = M.User(email=f"{clave}@eq.dev", name=clave.capitalize(), hashed_password="x", role=M.UserRole(rol),
               school_id=m.ids.get(escuela), **k)
    s.add(u)
    s.commit()
    m.ids[clave] = u.id
    s.close()


_RIESGO = {
    "clinical_analysis_cache": {"behavioral_patterns": [{"pattern": "riesgo_critico", "severity": "high"}]},
    "clinical_analysis_cached_at": datetime(2026, 1, 1),
}


# --- 1 · el enlace de una invitación es una credencial ------------------------------


def test_la_psicologa_no_recibe_enlaces_que_no_puede_gestionar(mundo, buzon):  # noqa: F811
    m = mundo
    m.pedir("rectora", "POST", f"/school/me/students/{m.ids['ana']}/invite-parents",
            json={"emails": [{"email": "abuela@eq.dev", "relationship": "guardian"}]})
    for quien, correo, rol in (("rectora", "colega@eq.dev", "psychologist"), ("rectora", "ajena@eq.dev", "student"),
                               ("psico", "propia@eq.dev", "student")):
        assert m.pedir(quien, "POST", "/school/me/invitations", json={"email": correo, "role": rol}).status_code == 201

    r = m.pedir("psico", "GET", "/school/me/invitations")
    d = {i["email"]: i for i in r.json()["items"]}
    assert set(d) == {"ajena@eq.dev", "propia@eq.dev"} and r.json()["total"] == 2
    assert d["propia@eq.dev"]["accept_url"] and d["propia@eq.dev"]["can_manage"] is True
    assert d["ajena@eq.dev"]["accept_url"] is None and d["ajena@eq.dev"]["can_manage"] is False
    for rol in ("parent", "psychologist"):
        assert m.pedir("psico", "GET", f"/school/me/invitations?role={rol}").json()["items"] == []

    todas = {i["email"]: i for i in m.pedir("rectora", "GET", "/school/me/invitations").json()["items"]}
    assert len(todas) == 4 and all(i["accept_url"] and i["can_manage"] for i in todas.values())

    # Ningún token ajeno por las demás pantallas que sí abre.
    tokens = [i["accept_url"].rsplit("/", 1)[1] for c, i in todas.items() if c != "propia@eq.dev"]
    for ruta in ("/school/me/invitations", f"/school/me/students/{m.ids['ana']}", f"/school/me/students/{m.ids['ana']}/parents",
                 "/school/me/resumen", "/school/me/psychologists-performance", "/school/me/audit-log", "/notifications/me",
                 "/school/me/team", "/school/me/psychologists"):
        texto = m.pedir("psico", "GET", ruta).text
        assert not any(t in texto for t in tokens), ruta


# --- 3 y 5 · el orden, antes de paginar ------------------------------------------------


def test_los_de_riesgo_critico_van_primero_para_psicologia_y_el_orden_no_lo_delata(mundo):  # noqa: F811
    m = mundo
    viejo = datetime.utcnow() - timedelta(days=200)
    _cuenta(m, "parada", "student", "norte", updated_at=viejo)
    _cuenta(m, "camila", "student", "norte", **_RIESGO)

    def orden(quien, pagina=1):
        r = m.pedir(quien, "GET", f"/school/me/students?sort=stalled_first&page_size=1&page={pagina}").json()
        return r["items"][0]["name"], r["items"][0]["critical_risk"]

    assert orden("psico") == ("Camila", True)
    assert orden("psico", 2)[0] == "Parada"
    assert orden("rectora") == ("Parada", None)


def test_asesoria_ve_primero_riesgo_y_luego_a_quienes_esperan_respuesta(mundo):  # noqa: F811
    m = mundo
    ahora = datetime.utcnow()
    _cuenta(m, "atendida", "student", "norte", gh_contact_requested_at=ahora, gh_contact_status="converted")
    _cuenta(m, "espera1", "student", "norte", gh_contact_requested_at=ahora - timedelta(days=3), gh_contact_status="pending")
    _cuenta(m, "espera2", "student", "norte", gh_contact_requested_at=ahora - timedelta(days=9), gh_contact_status="in_progress")
    _cuenta(m, "emilio", "student", None, created_at=ahora - timedelta(days=400), **_RIESGO)
    nombres = [
        i["name"] for p in (1, 2, 3) for i in m.pedir("asesor", "GET", f"/gh/students?page_size=2&page={p}").json()["items"]
    ]
    assert nombres[:4] == ["Emilio", "Espera1", "Espera2", "Atendida"] and len(nombres) == len(set(nombres)) == 5


# --- 4 · las recomendaciones de la ficha --------------------------------------------------


def test_la_ficha_trae_el_nombre_el_motivo_y_el_puntaje(mundo):  # noqa: F811
    from app.db import models as M

    m = mundo
    s = m.Sesion()
    s.add(M.ConsolidatedProfileCache(user_id=m.ids["ana"], profile_hash="x", profile_data={}, recommendations_data=[
        {"program_id": "p1", "program_name": "Diseño en Milán", "why_match": "Te gusta crear.", "match_score": 0},
        {"program_id": "p2", "program_name": "Arte"},
    ]))
    s.commit()
    s.close()
    a, b = m.pedir("psico", "GET", f"/school/me/students/{m.ids['ana']}").json()["recommendations"]
    assert (a["name"], a["rationale"], a["fit_score"]) == ("Diseño en Milán", "Te gusta crear.", 0)
    assert (b["name"], b["rationale"], b["fit_score"]) == ("Arte", None, None)


# --- 6 y 8 · quién lee cada nota, y cuántas cuenta --------------------------------------------


def test_cada_quien_cuenta_las_notas_que_puede_leer(mundo):  # noqa: F811
    m = mundo
    _cuenta(m, "psico2", "psychologist", "norte")
    _cuenta(m, "asesor2", "gh_advisor")
    sid = _agendar(m).json()["id"]
    for p in ("private", "private", "shared_supervisor", "shared_team"):
        assert m.pedir("psico", "POST", f"/gh/sessions/{sid}/notes", json={"content": p, "privacy": p}).status_code == 201

    def ve(quien):
        notas = [n["privacy"] for n in m.pedir(quien, "GET", f"/gh/sessions/{sid}/notes").json()]
        detalle = m.pedir(quien, "GET", f"/gh/sessions/{sid}").json()["notes_count"]
        (fila,) = m.pedir(quien, "GET", "/gh/sessions").json()["items"]
        assert detalle == fila["notes_count"] == len(notas)
        return sorted(notas)

    assert len(ve("psico")) == len(ve("root")) == 4
    assert ve("psico2") == ["shared_team"]
    for quien in ("asesor", "asesor2", "psicosur", "rectora", "mama", "ana", "comercial"):
        assert m.pedir(quien, "GET", f"/gh/sessions/{sid}/notes").status_code == 403, quien


def test_la_nota_de_equipo_de_un_asesor_no_la_lee_otro_asesor(mundo):  # noqa: F811
    from app.db import models as M

    m = mundo
    _cuenta(m, "asesor2", "gh_advisor")
    s = m.Sesion()
    s.get(M.User, m.ids["ana"]).gh_contact_requested_at = datetime.utcnow()
    s.commit()
    s.close()
    sid = _agendar(m, "asesor", "ana").json()["id"]
    m.pedir("asesor", "POST", f"/gh/sessions/{sid}/notes", json={"content": "x", "privacy": "shared_team"})
    m.pedir("asesor", "POST", f"/gh/sessions/{sid}/notes", json={"content": "y", "privacy": "private"})
    assert m.pedir("asesor2", "GET", f"/gh/sessions/{sid}/notes").status_code == 403
    # La psicóloga del colegio de esa estudiante, sí.
    assert [n["content"] for n in m.pedir("psico", "GET", f"/gh/sessions/{sid}/notes").json()] == ["x"]


# --- 10 · una sesión a la que no fue no trae conclusiones -----------------------------------------


def test_no_asistio_borra_el_resumen(mundo):  # noqa: F811
    from app.db import models as M

    m = mundo
    sid = _agendar(m, dias=-1).json()["id"]

    def lee():
        d = m.pedir("ana", "GET", "/me/sessions").json()
        return next(x for x in d["upcoming"] + d["past"] if x["id"] == sid)["summary"]

    m.pedir("psico", "PATCH", f"/gh/sessions/{sid}", json={"status": "completed", "summary": "Quiere diseño"})
    assert lee() == "Quiere diseño"
    r = m.pedir("psico", "PATCH", f"/gh/sessions/{sid}", json={"status": "no_show", "summary": "Quiere diseño"})
    assert r.json()["summary"] is None and lee() is None
    # Una que se corrigió antes de este arreglo.
    s = m.Sesion()
    s.query(M.OrientationSession).update({"summary": "viejo"})
    s.commit()
    s.close()
    assert lee() is None


# --- 14 · el CSV de prospectos --------------------------------------------------------------------------


@pytest.mark.parametrize("quien, codigo", [("asesor", 200), ("rectora", 403)])
def test_el_csv_de_prospectos_dice_lo_de_la_pantalla(mundo, quien, codigo):  # noqa: F811
    from app.db import models as M

    m = mundo
    s = m.Sesion()
    s.add_all([
        M.BotConversation(name="Uno", email="u@x.co", band="hot", route="telemercadeo", score=80, hechos={},
                          created_at=datetime(2026, 12, 2, 3, 0)),
        M.BotConversation(name="Dos", band="warm", route="asesor", score=40, estado="contactado",
                          hechos={"_fuente": "bot_gratuito", "acciones": [{"accion": "asesor"}]}),
    ])
    s.commit()
    s.close()
    r = m.pedir(quien, "GET", "/prospectos/csv")
    assert r.status_code == codigo
    if codigo != 200:
        return
    f = {x["Nombre"]: x for x in csv.DictReader(io.StringIO(r.content.decode("utf-8-sig")))}
    uno, dos = f["Uno"], f["Dos"]
    assert (uno["Fuente"], uno["Interés"], uno["Estado"], uno["Creó cuenta"]) == ("Conversación con Hopper", "Alto", "Nuevo", "No")
    assert uno["Qué pidió"] == "" and uno["Fecha"] == "01/12/2026 22:00"
    assert (dos["Fuente"], dos["Interés"], dos["Estado"]) == ("Entrada gratis", "Medio", "Contactado")
    assert dos["Qué pidió"] == "Pidió que lo contacten"
    assert "telemercadeo" not in r.text and "hot" not in r.text
