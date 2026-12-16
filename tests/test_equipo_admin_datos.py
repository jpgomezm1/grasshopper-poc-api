"""Exportar mis datos, reiniciar el recorrido, unir cuentas y comparar grupos.

Las cuatro daban 500 con datos reales y ninguna prueba las ejercitaba con filas
de verdad: el reinicio y la unión filtraban por columnas que no existen.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from tests.test_bot_gratuito_b4 import app_db  # noqa: F401
from tests.test_equipo_roles import mundo  # noqa: F401


def _recorrido(m, quien, tests=("holland",), hace=10, version=1, texto="diario"):
    """Un estudiante con el recorrido lleno, colgando de su sesión."""
    from app.db import models as M

    s = m.Sesion()
    uid = m.ids[quien]
    cuando = datetime.utcnow() - timedelta(days=hace)
    ses = M.Session(
        user_id=uid, created_at=cuando, current_step="synthesis", is_completed=True,
        answers={"a": quien}, completed_steps=["a"], selected_routes=["r"], ai_content={"x": 1},
    )
    s.add(ses)
    s.flush()
    s.add_all([
        M.JournalEntry(session_id=ses.id, content=f"{texto} {quien}", entry_type=M.JournalEntryType.REFLECTION),
        M.Route(session_id=ses.id, key="r", name=f"Ruta {quien}", why="w", what_it_looks_like="w", next_step="n", is_primary=True),
        M.ProfileVersion(session_id=ses.id, version=version, answers={"de": quien}),
        M.Snapshot(session_id=ses.id, profile={}, routes=[]),
        M.SessionEvent(session_id=ses.id, event_type="answer", step_id="a"),
        M.AdvisorLead(session_id=ses.id, name=quien, email=f"{quien}@eq.dev"),
        M.ConsolidatedProfileCache(user_id=uid, profile_hash="h", profile_data={"strengths": ["Escucha"]}, generated_at=cuando),
        M.Report(user_id=uid, file_path="x.pdf"),
        M.ClinicalAlert(student_user_id=uid, school_id=m.ids["norte"], severity="high", pattern_type="riesgo_critico"),
        M.OrientationSession(advisor_user_id=m.ids["psico"], student_user_id=uid, scheduled_at=cuando, type="first_contact", status="completed"),
    ])
    for t in tests:
        s.add(M.VocationalTestResult(user_id=uid, test_id=t, answers={"de": quien}, scores={}))
    u = s.get(M.User, uid)
    u.onboarding_answers = {"grade": "11"}
    u.journey_completed_at = cuando
    u.clinical_analysis_cache = {"behavioral_patterns": []}
    s.commit()
    sid = ses.id
    s.close()
    return sid


def test_exportar_mis_datos_con_perfil_consolidado(mundo):  # noqa: F811
    m = mundo
    _recorrido(m, "ana")
    r = m.pedir("ana", "GET", "/me/data")
    assert r.status_code == 200, r.text
    assert "Escucha" in r.text
    fechas = [v for v in r.json().values() if isinstance(v, dict) and v.get("profile_hash") == "h"]
    assert fechas and fechas[0]["created_at"]


def test_reiniciar_borra_lo_que_anuncia_y_nada_mas(mundo):  # noqa: F811
    from app.db import models as M

    m = mundo
    sid = _recorrido(m, "ana")
    otra = _recorrido(m, "beto")
    cuerpo = {"user_ids": [str(m.ids["ana"]), str(m.ids["rectora"])]}
    for rol in ("rectora", "psico", "ana", "comercial"):
        assert m.pedir(rol, "POST", "/admin/users/bulk/reset-journey", json=cuerpo).status_code == 403
    r = m.pedir("root", "POST", "/admin/users/bulk/reset-journey", json=cuerpo)
    assert r.status_code == 200, r.text
    assert (r.json()["affected"], r.json()["skipped"]) == (1, 1)

    s = m.Sesion()
    ana = m.ids["ana"]
    por_sesion = (M.JournalEntry, M.Route, M.ProfileVersion, M.Snapshot, M.SessionEvent)
    for cls in por_sesion:
        assert s.query(cls).filter(cls.session_id == sid).count() == 0, cls.__name__
        assert s.query(cls).filter(cls.session_id == otra).count() == 1, cls.__name__
    for cls in (M.VocationalTestResult, M.ConsolidatedProfileCache):
        assert s.query(cls).filter(cls.user_id == ana).count() == 0, cls.__name__
        assert s.query(cls).filter(cls.user_id == m.ids["beto"]).count() == 1, cls.__name__
    ses = s.get(M.Session, sid)
    assert (ses.current_step, ses.answers, ses.completed_steps, ses.is_completed) == ("welcome", {}, [], False)
    u = s.get(M.User, ana)
    assert u.onboarding_answers == {} and u.onboarding_status == M.OnboardingStatus.NOT_STARTED
    assert u.journey_completed_at is None
    # Lo que NO se toca: ficha de psicología, reportes, contacto y la cuenta.
    assert u.clinical_analysis_cache is not None and u.is_active and u.school_id == m.ids["norte"] and u.grade == 11
    assert s.query(M.ClinicalAlert).filter(M.ClinicalAlert.student_user_id == ana).count() == 1
    assert s.query(M.OrientationSession).filter(M.OrientationSession.student_user_id == ana).count() == 1
    assert s.query(M.Report).filter(M.Report.user_id == ana).count() == 1
    assert s.query(M.AdvisorLead).filter(M.AdvisorLead.session_id == sid).count() == 1
    s.close()


def test_unir_cuentas_conserva_lo_de_la_que_queda(mundo):  # noqa: F811
    """El caso que fallaba: las dos hicieron el mismo test, y la duplicada es más antigua."""
    from app.db import models as M

    m = mundo
    buena = _recorrido(m, "ana", tests=("holland",), hace=5)
    _recorrido(m, "beto", tests=("holland", "bigfive"), hace=50)
    cuerpo = {"keep_user_id": str(m.ids["ana"]), "merge_user_ids": [str(m.ids["beto"])]}
    assert m.pedir("rectora", "POST", "/admin/users/bulk/merge", json=cuerpo).status_code == 403
    r = m.pedir("root", "POST", "/admin/users/bulk/merge", json=cuerpo)
    assert r.status_code == 200 and r.json()["affected"] == 1, r.text

    s = m.Sesion()
    tests = {t.test_id: t.answers["de"] for t in s.query(M.VocationalTestResult).filter(M.VocationalTestResult.user_id == m.ids["ana"])}
    assert tests == {"holland": "ana", "bigfive": "beto"}
    assert [x.id for x in s.query(M.Session).filter(M.Session.user_id == m.ids["ana"])] == [buena]
    assert s.query(M.JournalEntry).filter(M.JournalEntry.session_id == buena).count() == 2
    rutas = {x.name: x.status for x in s.query(M.Route).filter(M.Route.session_id == buena)}
    assert rutas == {"Ruta ana": M.RouteStatus.ACTIVE, "Ruta beto": M.RouteStatus.PAUSED}
    vigente = s.query(M.ProfileVersion).filter(M.ProfileVersion.session_id == buena).order_by(M.ProfileVersion.version.desc()).first()
    assert vigente.answers == {"de": "ana"} and vigente.version == 2
    assert s.get(M.User, m.ids["beto"]).is_active is False
    s.close()


def test_unir_a_una_cuenta_sin_recorrido_le_pasa_todo(mundo):  # noqa: F811
    from app.db import models as M

    m = mundo
    sid = _recorrido(m, "beto")
    r = m.pedir("root", "POST", "/admin/users/bulk/merge", json={"keep_user_id": str(m.ids["ana"]), "merge_user_ids": [str(m.ids["beto"])]})
    assert r.status_code == 200, r.text
    s = m.Sesion()
    assert s.get(M.Session, sid).user_id == m.ids["ana"]
    s.close()


def test_comparar_grupos_sin_elegirlos_lo_dice_en_espanol(mundo):  # noqa: F811
    m = mundo
    g = m.ids["g11a"]
    for cola in ("", f"?cohort_ids={g}", "?" + "&".join([f"cohort_ids={g}"] * 5)):
        r = m.pedir("rectora", "GET", "/school/me/cohorts/compare" + cola)
        assert r.status_code == 422 and r.json()["detail"] == "Elige entre 2 y 4 grupos para comparar.", cola
    # El grupo del otro colegio no se cuela.
    r = m.pedir("rectora", "GET", f"/school/me/cohorts/compare?cohort_ids={g}&cohort_ids={m.ids['gsur']}")
    assert r.status_code == 200 and len(r.json()["items"]) == 1


def test_la_descarga_respeta_grado_y_grupo(mundo):  # noqa: F811
    m = mundo
    ruta = "/school/me/students/export.csv"
    def correos(quien, cola):
        r = m.pedir(quien, "GET", ruta + cola)
        assert r.status_code == 200, r.text
        return sorted(linea.split(",")[1] for linea in r.text.strip().splitlines()[1:])

    assert correos("rectora", "") == ["ana@eq.dev", "beto@eq.dev"]
    assert correos("rectora", "?grade=9") == ["beto@eq.dev"]
    assert correos("rectora", f"?cohort_id={m.ids['g11a']}") == ["ana@eq.dev"]
    assert correos("rectora", f"?cohort_id={m.ids['gsur']}") == []
    assert m.pedir("mama", "GET", ruta).status_code == 403


def test_intereses_cuenta_a_cada_estudiante_una_vez(mundo):  # noqa: F811
    from app.db import models as M
    from app.services import school_panel_service

    m = mundo
    s = m.Sesion()
    def puntua(quien, test, letra, hace):
        s.add(M.VocationalTestResult(
            user_id=m.ids[quien], test_id=test, answers={},
            scores={k: (9 if k == letra else 1) for k in "RIASEC"}, created_at=datetime.utcnow() - timedelta(days=hace)))

    puntua("ana", "istrong", "S", 1)
    puntua("ana", "holland", "A", 9)  # más viejo: no cuenta
    puntua("beto", "holland", "S", 3)
    puntua("caro", "holland", "R", 3)  # otro colegio
    s.commit()
    s.close()
    school_panel_service.invalidate_cache(m.ids["norte"])
    r = m.pedir("rectora", "GET", "/school/me/reports?refresh=true")
    assert r.status_code == 200, r.text
    assert r.json()["intereses"] == [{"letra": "S", "nombre": "Social", "estudiantes": 2}]
    assert m.pedir("coord", "GET", "/school/me/reports").status_code == 403


def test_el_avance_trae_a_quien_abrir_mientras_siga_en_el_colegio(mundo):  # noqa: F811
    from app.db import models as M

    m = mundo
    s = m.Sesion()
    s.add(M.CounselorSyncReport(student_user_id=m.ids["ana"], school_id=m.ids["norte"], content={}))
    s.commit()
    assert m.pedir("psico", "GET", "/school/counselor-sync").json()[0]["student_user_id"] == str(m.ids["ana"])
    assert m.pedir("psicosur", "GET", "/school/counselor-sync").json() == []
    assert m.pedir("mama", "GET", "/school/counselor-sync").status_code == 403
    s.get(M.User, m.ids["ana"]).school_id = m.ids["sur"]
    s.commit()
    s.close()
    assert m.pedir("psico", "GET", "/school/counselor-sync").json()[0]["student_user_id"] is None


def test_editar_un_colegio_vacia_lo_que_llega_en_null(mundo):  # noqa: F811
    from app.db import models as M

    m = mundo
    ruta = f"/schools/{m.ids['prog']}"
    lleno = {"commercial_contact_email": "c@eq.dev", "estimated_students": 40, "city": "Bello", "logo_url": "https://eq.dev/l.png"}
    assert m.pedir("root", "PATCH", ruta, json=lleno).status_code == 200
    vacio = {"commercial_contact_email": None, "estimated_students": None, "logo_url": None, "tipo": None, "name": None, "slug": None}
    assert m.pedir("rectora", "PATCH", ruta, json=vacio).status_code == 403
    assert m.pedir("root", "PATCH", ruta, json=vacio).status_code == 200
    s = m.Sesion()
    e = s.get(M.School, m.ids["prog"])
    assert (e.commercial_contact_email, e.estimated_students, e.logo_url) == (None, None, None)
    # Lo que no se mandó se queda, y el tipo, el nombre y la dirección no se vacían.
    assert (e.city, e.tipo, e.name, e.slug) == ("Bello", "programa", "Org prog", "org-prog")
    s.close()


def test_registro_sobre_una_cuenta(mundo):  # noqa: F811
    from app.db import models as M

    m = mundo
    s = m.Sesion()
    s.add_all([
        M.AuditLog(user_id=m.ids["psico"], action="auth.login", resource_type="user", resource_id=str(m.ids["psico"])),
        M.AuditLog(user_id=m.ids["root"], action="user.suspend", resource_type="user", resource_id=str(m.ids["psico"])),
        M.AuditLog(user_id=m.ids["root"], action="user.suspend", resource_type="user", resource_id=str(m.ids["ana"])),
    ])
    s.commit()
    s.close()
    ruta = f"/admin/audit-log?about={m.ids['psico']}"
    d = m.pedir("root", "GET", ruta).json()
    assert d["total"] == 2 and sorted(i["action"] for i in d["items"]) == ["auth.login", "user.suspend"]
    assert m.pedir("psico", "GET", ruta).status_code == 403
