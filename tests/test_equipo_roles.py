"""Rediseño de los roles de equipo · 2026-12.

Cada función con su camino feliz, el rol equivocado y el otro colegio. Todo por
HTTP y con la sesión real: lo que se protege aquí son permisos, y un permiso
probado llamando la función directo no prueba nada.
"""
from __future__ import annotations

import io
import logging
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from tests.test_bot_gratuito_b4 import app_db  # noqa: F401

API = "/api/v1"


@pytest.fixture
def mundo(app_db):  # noqa: F811
    """Dos colegios, un programa, y una cuenta por rol."""
    from app.api.v1.auth import create_access_token
    from app.db.models import (
        Cohort,
        CohortPsychologistAssignment,
        License,
        OnboardingStatus,
        ParentRelationship,
        School,
        StudentCohortAssignment,
        User,
        UserRole,
    )

    app, Sesion = app_db
    s = Sesion()
    ids: dict = {}

    def escuela(clave, tipo="colegio"):
        e = School(name=f"Org {clave}", slug=f"org-{clave}", tipo=tipo)
        s.add(e)
        s.flush()
        s.add(License(school_id=e.id, seats=10, status="active", expires_at=datetime.utcnow() + timedelta(days=10)))
        ids[clave] = e.id

    def cuenta(clave, rol, escuela_=None, **k):
        u = User(
            email=f"{clave}@eq.dev", name=clave.capitalize(), hashed_password="x", role=rol,
            school_id=ids.get(escuela_), onboarding_status=OnboardingStatus.COMPLETED, **k,
        )
        s.add(u)
        s.flush()
        ids[clave] = u.id

    escuela("norte")
    escuela("sur")
    escuela("prog", "programa")
    cuenta("rectora", UserRole.SCHOOL_ADMIN, "norte")
    cuenta("rectorsur", UserRole.SCHOOL_ADMIN, "sur")
    cuenta("coord", UserRole.SCHOOL_ADMIN, "prog")
    cuenta("psico", UserRole.PSYCHOLOGIST, "norte")
    cuenta("psicosur", UserRole.PSYCHOLOGIST, "sur")
    cuenta("ana", UserRole.STUDENT, "norte", grade=11, birthdate=date(2009, 1, 1))
    cuenta("beto", UserRole.STUDENT, "norte", grade=9)
    cuenta("caro", UserRole.STUDENT, "sur", grade=11)
    cuenta("libre", UserRole.STUDENT)
    cuenta("mama", UserRole.PARENT)
    cuenta("papa", UserRole.PARENT)
    cuenta("asesor", UserRole.GH_ADVISOR)
    cuenta("comercial", UserRole.GH_COMMERCIAL)
    cuenta("root", UserRole.SUPER_ADMIN)
    for p, h in (("mama", "ana"), ("papa", "beto")):
        s.add(ParentRelationship(parent_user_id=ids[p], student_user_id=ids[h], relationship_type="madre"))
    g = Cohort(school_id=ids["norte"], key="11a", label="11A", grade=11)
    g2 = Cohort(school_id=ids["sur"], key="11s", label="11S", grade=11)
    s.add_all([g, g2])
    s.flush()
    ids["g11a"], ids["gsur"] = g.id, g2.id
    s.add(StudentCohortAssignment(cohort_id=g.id, student_user_id=ids["ana"]))
    s.add(CohortPsychologistAssignment(cohort_id=g.id, psychologist_user_id=ids["psico"]))
    s.commit()
    s.close()

    with TestClient(app) as c:
        def pedir(quien, metodo, ruta, token=None, **k):
            t = token or create_access_token({"sub": str(ids[quien])})
            return c.request(metodo, API + ruta, headers={"Authorization": f"Bearer {t}"}, **k)

        yield SimpleNamespace(pedir=pedir, ids=ids, Sesion=Sesion, cliente=c)


@pytest.fixture
def buzon(monkeypatch):
    """Un proveedor de correo de mentira: guarda lo que saldría."""
    from app.services import correos_equipo, email_service

    salidos = []

    def _enviar(to, subject, html_body, text_body=None, **k):
        salidos.append({"to": to, "subject": subject, "texto": text_body})
        return email_service.EmailSendResult(provider="prueba", delivered=True)

    monkeypatch.setattr(correos_equipo.email_service, "send_email", _enviar)
    monkeypatch.setattr(correos_equipo, "hay_proveedor", lambda: True)
    monkeypatch.setattr(correos_equipo.time, "sleep", lambda _s: None)
    return salidos


def _avisos(m, quien, tipo=None):
    from app.db.models import Notification

    s = m.Sesion()
    q = s.query(Notification).filter(Notification.user_id == m.ids[quien])
    if tipo:
        q = q.filter(Notification.type == tipo)
    filas = q.all()
    s.close()
    return filas


# --- mensajes del colegio a las familias ---------------------------------------


def test_mensaje_a_un_grupo_llega_solo_a_esas_familias_y_cuenta_la_lectura(mundo):
    m = mundo
    r = m.pedir("rectora", "GET", f"/school/me/mass-messages/audience?audience=parents&cohort_id={m.ids['g11a']}")
    assert r.json() == {"parents": 1, "students": 0, "total": 1}
    r = m.pedir("rectora", "POST", "/school/me/mass-messages", json={
        "subject": "Reunión", "body": "El jueves a las 7.", "audience": "parents", "cohort_id": str(m.ids["g11a"])})
    assert r.status_code == 201, r.text
    mid = r.json()["id"]
    assert r.json()["sent_count"] == 1 and r.json()["read_pct"] == 0

    mio = m.pedir("mama", "GET", "/parent/messages").json()
    assert [i["id"] for i in mio["items"]] == [mid]
    assert mio["items"][0]["about"] == ["Ana"]
    assert m.pedir("papa", "GET", "/parent/messages").json()["items"] == []
    assert m.pedir("papa", "POST", f"/parent/messages/{mid}/read").status_code == 404
    assert len(_avisos(m, "mama")) == 1 and _avisos(m, "papa") == []

    assert m.pedir("mama", "POST", f"/parent/messages/{mid}/read").status_code in (200, 201, 204)
    fila = m.pedir("rectora", "GET", "/school/me/mass-messages").json()[0]
    assert (fila["read_count"], fila["read_pct"], fila["cohort_label"]) == (1, 100, "11A")
    assert fila["author_name"] == "Rectora"


def test_mensaje_por_grado_y_a_todo_el_colegio(mundo):
    m = mundo
    base = {"subject": "Aviso", "body": "Texto", "audience": "parents"}
    assert m.pedir("rectora", "POST", "/school/me/mass-messages", json={**base, "grade": 9}).json()["sent_count"] == 1
    assert m.pedir("mama", "GET", "/parent/messages").json()["items"] == []
    assert len(m.pedir("papa", "GET", "/parent/messages").json()["items"]) == 1
    assert m.pedir("rectora", "POST", "/school/me/mass-messages", json=base).json()["sent_count"] == 2
    item = m.pedir("mama", "GET", "/parent/messages").json()["items"][0]
    assert item["about"] == []


def test_solo_el_administrador_de_ese_colegio_escribe(mundo):
    m = mundo
    cuerpo = {"subject": "Hola", "body": "Texto", "audience": "parents"}
    for rol in ("psico", "mama", "ana", "asesor", "comercial"):
        assert m.pedir(rol, "POST", "/school/me/mass-messages", json=cuerpo).status_code == 403, rol
        assert m.pedir(rol, "GET", "/school/me/mass-messages/audience").status_code == 403, rol
    # El grupo es de otro colegio.
    r = m.pedir("rectorsur", "POST", "/school/me/mass-messages", json={**cuerpo, "cohort_id": str(m.ids["g11a"])})
    assert r.status_code == 404
    # Sin familias vinculadas no se dice "enviado".
    assert m.pedir("rectorsur", "POST", "/school/me/mass-messages", json=cuerpo).status_code == 400
    r = m.pedir("rectora", "POST", "/school/me/mass-messages", json={**cuerpo, "cohort_id": str(m.ids["g11a"]), "grade": 11})
    assert r.status_code == 400


def test_al_estudiante_le_llega_el_texto_completo(mundo):
    largo = "a" * 400
    r = mundo.pedir("rectora", "POST", "/school/me/mass-messages", json={
        "subject": "Hola", "body": largo, "audience": "students", "grade": 11})
    assert r.json()["sent_count"] == 1 and r.json()["read_pct"] is None
    assert _avisos(mundo, "ana")[0].body == largo


# --- sesiones y notas ----------------------------------------------------------


def _agendar(m, quien="psico", estudiante="ana", dias=2):
    cuando = (datetime.utcnow() + timedelta(days=dias)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return m.pedir(quien, "POST", "/gh/sessions", json={
        "student_user_id": str(m.ids[estudiante]), "scheduled_at": cuando, "type": "exploration"})


def test_ciclo_de_una_sesion(mundo):
    m = mundo
    r = _agendar(m)
    assert r.status_code == 201, r.text
    sid = r.json()["id"]
    nueva = (datetime.utcnow() + timedelta(days=5)).replace(microsecond=0)
    r = m.pedir("psico", "PATCH", f"/gh/sessions/{sid}", json={"scheduled_at": nueva.isoformat() + "Z"})
    assert r.status_code == 200 and r.json()["scheduled_at"].startswith(nueva.isoformat())
    assert m.pedir("psico", "PATCH", f"/gh/sessions/{sid}", json={"status": "cancelled"}).json()["status"] == "cancelled"
    tipos = [n.type for n in _avisos(m, "ana")]
    assert sorted(tipos) == ["session.cancelled", "session.rescheduled", "session.scheduled"]
    # Ponerle otra hora a una cancelada la vuelve a agendar.
    otra = (nueva + timedelta(days=1)).isoformat() + "Z"
    assert m.pedir("psico", "PATCH", f"/gh/sessions/{sid}", json={"scheduled_at": otra}).json()["status"] == "scheduled"
    r = m.pedir("psico", "PATCH", f"/gh/sessions/{sid}", json={"status": "completed", "summary": "Bien"})
    assert r.json()["status"] == "completed" and r.json()["summary"] == "Bien"
    sid2 = _agendar(m, dias=-1).json()["id"]
    assert m.pedir("psico", "PATCH", f"/gh/sessions/{sid2}", json={"status": "no_show"}).json()["status"] == "no_show"
    st = m.pedir("psico", "GET", "/gh/sessions-stats").json()
    assert (st["total"], st["completed"], st["no_show"], st["attendance_pct"]) == (2, 1, 1, 50)


def test_la_psicologa_solo_agenda_y_ve_a_los_de_su_colegio(mundo):
    m = mundo
    assert _agendar(m, "psico", "caro").status_code == 403
    sid = _agendar(m).json()["id"]
    assert m.pedir("psicosur", "GET", f"/gh/sessions/{sid}").status_code == 403
    assert m.pedir("psicosur", "PATCH", f"/gh/sessions/{sid}", json={"status": "cancelled"}).status_code == 403
    assert m.pedir("psicosur", "GET", "/gh/sessions").json()["total"] == 0
    for rol in ("rectora", "mama", "ana", "comercial"):
        assert _agendar(m, rol).status_code == 403, rol


def test_familia_colegio_y_estudiante_no_leen_las_notas(mundo):
    m = mundo
    sid = _agendar(m).json()["id"]
    secreto = "contenido clínico reservado"
    for privacidad in ("private", "shared_supervisor", "shared_team"):
        r = m.pedir("psico", "POST", f"/gh/sessions/{sid}/notes", json={"content": secreto, "privacy": privacidad})
        assert r.status_code == 201, r.text
    m.pedir("psico", "PATCH", f"/gh/sessions/{sid}", json={"status": "completed"})
    m.pedir("psico", "PUT", f"/gh/students/{m.ids['ana']}/followup-plan", json={"tasks": secreto, "next_session": ""})
    assert len(m.pedir("psico", "GET", f"/gh/sessions/{sid}/notes").json()) == 3

    aid = m.ids["ana"]
    for rol in ("mama", "rectora", "ana", "comercial", "psicosur"):
        for ruta in (f"/gh/sessions/{sid}/notes", f"/gh/students/{aid}/dossier", f"/gh/students/{aid}/followup-plan"):
            r = m.pedir(rol, "GET", ruta)
            assert r.status_code in (403, 404), (rol, ruta, r.status_code)
    # Y tampoco se cuelan por las pantallas que sí pueden ver.
    for rol, ruta in (
        ("mama", f"/parent/children/{aid}/profile"),
        ("mama", f"/parent/children/{aid}/timeline"),
        ("mama", "/parent/me"),
        ("mama", "/notifications/me"),
        ("rectora", f"/school/me/students/{aid}"),
        ("rectora", "/school/me/students"),
        ("rectora", "/school/me/psychologists-performance"),
        ("rectora", "/school/me/resumen"),
        ("ana", "/me/sessions"),
        ("ana", "/notifications/me"),
    ):
        r = m.pedir(rol, "GET", ruta)
        assert r.status_code == 200, (rol, ruta, r.status_code)
        assert secreto not in r.text, (rol, ruta)


def test_plan_de_seguimiento_lee_el_formato_de_antes(mundo):
    from app.db.models import StudentDossierNote

    m = mundo
    ruta = f"/gh/students/{m.ids['ana']}/followup-plan"
    assert m.pedir("psico", "GET", ruta).json() == {
        "tasks": "", "next_session": "", "updated_at": None, "author_name": None}
    s = m.Sesion()
    s.add(StudentDossierNote(
        student_user_id=m.ids["ana"], advisor_user_id=m.ids["asesor"], section="general",
        content="[FOLLOWUP]\nTareas para el estudiante:\nLeer\n---\nVer\n---\nPróxima sesión:\nMartes",
        updated_at=datetime.utcnow() - timedelta(days=1)))
    s.commit()
    s.close()
    assert m.pedir("psico", "GET", ruta).json()["tasks"] == "Leer\n---\nVer"
    r = m.pedir("psico", "PUT", ruta, json={"tasks": "Nueva", "next_session": "Viernes"})
    assert (r.json()["tasks"], r.json()["next_session"], r.json()["author_name"]) == ("Nueva", "Viernes", "Psico")
    m.pedir("psico", "PUT", ruta, json={"tasks": "Otra", "next_session": ""})
    s = m.Sesion()
    # El plan del asesor queda intacto y el propio no se duplica.
    assert s.query(StudentDossierNote).count() == 2
    s.close()
    assert m.pedir("psicosur", "PUT", ruta, json={"tasks": "x"}).status_code == 403


def test_lo_que_cambio_desde_la_ultima_sesion(mundo):
    from app.db.models import VocationalTestResult

    m = mundo
    ruta = f"/gh/students/{m.ids['ana']}/changes"
    assert m.pedir("psico", "GET", ruta).json()["since"] is None
    sid = _agendar(m, dias=-3).json()["id"]
    m.pedir("psico", "PATCH", f"/gh/sessions/{sid}", json={"status": "completed"})
    s = m.Sesion()
    for dias, test in ((10, "riasec"), (1, "big5")):
        s.add(VocationalTestResult(
            user_id=m.ids["ana"], test_id=test, answers={}, scores={},
            created_at=datetime.utcnow() - timedelta(days=dias)))
    s.commit()
    s.close()
    d = m.pedir("psico", "GET", ruta).json()
    assert d["last_session_id"] == sid and [i["kind"] for i in d["items"]] == ["test"]
    assert m.pedir("rectora", "GET", ruta).status_code == 403


def test_riesgo_critico_solo_para_quien_puede_verlo(mundo):
    from app.db.models import User

    m = mundo
    s = m.Sesion()
    for quien in ("ana", "caro"):
        u = s.query(User).filter(User.id == m.ids[quien]).first()
        u.clinical_analysis_cache = {"behavioral_patterns": [{"pattern": "riesgo_critico", "severity": "high"}]}
        u.clinical_analysis_cached_at = datetime.utcnow() - timedelta(days=90)
    s.commit()
    s.close()
    items = m.pedir("psico", "GET", "/gh/risk-flags").json()["items"]
    assert [i["name"] for i in items] == ["Ana"]
    assert m.pedir("asesor", "GET", "/gh/risk-flags").json()["items"] == []
    for rol in ("rectora", "mama", "ana", "comercial"):
        assert m.pedir(rol, "GET", "/gh/risk-flags").status_code == 403
    fila = lambda rol: next(i for i in m.pedir(rol, "GET", "/school/me/students").json()["items"] if i["name"] == "Ana")  # noqa: E731
    assert fila("psico")["critical_risk"] is True
    assert fila("rectora")["critical_risk"] is None


# --- ver como ------------------------------------------------------------------


def test_ver_como_es_solo_lectura_y_se_puede_cerrar(mundo):
    m = mundo
    r = m.pedir("root", "POST", f"/admin/impersonate/{m.ids['rectora']}/start", json={"scope": "read_only"})
    assert r.status_code == 200, r.text
    t = r.json()["token"]
    assert m.pedir(None, "GET", "/auth/me", token=t).json()["email"] == "rectora@eq.dev"
    estado = m.pedir(None, "GET", "/auth/impersonation", token=t).json()
    assert (estado["active"], estado["scope"], estado["actor_name"], estado["target_name"]) == (
        True, "read_only", "Root", "Rectora")
    for metodo, ruta, cuerpo in (
        ("POST", "/school/me/mass-messages", {"subject": "x", "body": "y", "audience": "parents"}),
        ("POST", f"/school/me/gh-coordination/handoff/{m.ids['ana']}", {"consent_given": True}),
        ("PATCH", "/school/me/branding", {"locale": "es"}),
        ("DELETE", f"/school/me/cohorts/{m.ids['g11a']}", None),
        ("PUT", "/auth/me/onboarding", {}),
    ):
        r = m.pedir(None, metodo, ruta, token=t, json=cuerpo)
        assert r.status_code == 403 and r.json()["detail"]["code"] == "solo_lectura", (metodo, ruta, r.text)
    # La persona observada no puede cerrarla con su sesión normal.
    m.pedir("rectora", "POST", "/admin/impersonate/stop")
    assert m.pedir(None, "GET", "/auth/me", token=t).status_code == 200
    assert m.pedir(None, "POST", "/admin/impersonate/stop", token=t).status_code == 204
    assert m.pedir(None, "GET", "/auth/me", token=t).status_code == 401
    assert m.pedir("rectora", "GET", "/auth/impersonation").json() == {"active": False}
    from app.db.models import AuditLog

    s = m.Sesion()
    fin = s.query(AuditLog).filter(AuditLog.action == "impersonation.stop").all()
    s.close()
    assert [f.user_id for f in fin] == [m.ids["root"]]


def test_ver_como_solo_super_admin_y_cerrar_desde_su_sesion(mundo):
    m = mundo
    for rol in ("rectora", "asesor", "comercial", "psico"):
        r = m.pedir(rol, "POST", f"/admin/impersonate/{m.ids['ana']}/start", json={"scope": "read_only"})
        assert r.status_code == 403
    t = m.pedir("root", "POST", f"/admin/impersonate/{m.ids['ana']}/start", json={}).json()["token"]
    assert m.pedir("root", "POST", "/admin/impersonate/stop").status_code == 204
    assert m.pedir(None, "GET", "/auth/me", token=t).status_code == 401


# --- paso a Mentoring ----------------------------------------------------------


def test_el_paso_exige_consentimiento_y_queda_quien_y_cuando(mundo):
    from app.db.models import AuditLog, User

    m = mundo
    ruta = f"/school/me/gh-coordination/handoff/{m.ids['ana']}"
    for cuerpo in ({}, {"notes": "x"}, {"consent_given": False}):
        assert m.pedir("rectora", "POST", ruta, json=cuerpo).status_code in (400, 422), cuerpo
    s = m.Sesion()
    assert s.get(User, m.ids["ana"]).gh_contact_requested_at is None
    s.close()
    for rol in ("psico", "mama", "asesor"):
        assert m.pedir(rol, "POST", ruta, json={"consent_given": True}).status_code == 403
    assert m.pedir("rectorsur", "POST", ruta, json={"consent_given": True}).status_code == 404
    r = m.pedir("rectora", "POST", ruta, json={"consent_given": True, "consent_from": "familia"})
    assert r.status_code == 200, r.text
    assert r.json()["consent_confirmed_by_name"] == "Rectora" and r.json()["consent_confirmed_at"]
    s = m.Sesion()
    reg = s.query(AuditLog).filter(AuditLog.action == "school_admin.gh_handoff").one()
    s.close()
    assert reg.user_id == m.ids["rectora"] and reg.payload["consent_given"] is True
    fila = m.pedir("rectora", "GET", "/school/me/gh-coordination/students").json()[0]
    assert fila["consent_from"] == "familia" and fila["consent_confirmed_by_name"] == "Rectora"


# --- contraseña temporal -------------------------------------------------------


def test_contrasena_temporal_sin_proveedor_lo_dice(mundo, caplog, monkeypatch):
    from app.services import correos_equipo

    monkeypatch.setattr(correos_equipo, "hay_proveedor", lambda: False)
    caplog.set_level(logging.DEBUG)
    r = mundo.pedir("root", "POST", f"/admin/users/{mundo.ids['psico']}/reset-password")
    d = r.json()
    assert d["sent_via_email"] is False and d["email_reason"] == "sin_proveedor"
    _la_clave_no_quedo(mundo, caplog, d["temp_password"])


def test_contrasena_temporal_con_proveedor_sale(mundo, buzon, caplog):
    caplog.set_level(logging.DEBUG)
    d = mundo.pedir("root", "POST", f"/admin/users/{mundo.ids['psico']}/reset-password").json()
    assert d["sent_via_email"] is True and d["email_reason"] is None
    assert buzon[0]["to"] == "psico@eq.dev" and d["temp_password"] in buzon[0]["texto"]
    _la_clave_no_quedo(mundo, caplog, d["temp_password"])
    r = mundo.cliente.post(f"{API}/auth/login", json={"email": "psico@eq.dev", "password": d["temp_password"]})
    assert r.status_code == 200
    assert mundo.pedir("rectora", "POST", f"/admin/users/{mundo.ids['psico']}/reset-password").status_code == 403


def _la_clave_no_quedo(m, caplog, clave):
    from app.db.models import AuditLog

    assert clave not in caplog.text
    s = m.Sesion()
    assert all(clave not in str(a.payload) for a in s.query(AuditLog).all())
    s.close()


# --- invitaciones --------------------------------------------------------------


def _ruta_de_aceptar(m):
    return next(r.path for r in m.cliente.app.routes if getattr(r, "name", "") == "accept_invitation")


def test_el_acudiente_invitado_queda_con_su_hijo(mundo, buzon):
    m = mundo
    r = m.pedir("rectora", "POST", f"/school/me/students/{m.ids['ana']}/invite-parents",
                json={"emails": [{"email": "Tia@eq.dev", "relationship": "guardian"}]})
    assert r.status_code in (200, 201), r.text
    assert r.json()["emails_sent"] == 1 and buzon[0]["to"] == "tia@eq.dev"
    # La misma persona, invitada por otro hijo.
    m.pedir("rectora", "POST", f"/school/me/students/{m.ids['beto']}/invite-parents",
            json={"emails": [{"email": "tia@eq.dev", "relationship": "guardian"}]})
    p = m.pedir("rectora", "GET", f"/school/me/students/{m.ids['ana']}/parents").json()
    assert [x["email"] for x in p["pending"]] == ["tia@eq.dev"]
    token = r.json()["links"][0]["accept_url"].rsplit("/", 1)[1]
    ruta = _ruta_de_aceptar(m).replace("{token}", token)
    r = m.cliente.post(ruta, json={"token": token, "password": "clave-larga-123", "name": "Tía",
                                   "acepta_tratamiento_datos": True})
    assert r.status_code in (200, 201), r.text
    t = r.json()["access_token"]
    hijos = {h["student_name"] for h in m.pedir(None, "GET", "/parent/me", token=t).json()["children"]}
    assert hijos == {"Ana", "Beto"}


def test_reenviar_una_vencida_y_los_permisos(mundo, buzon):
    from app.db.models import Invitation

    m = mundo
    r = m.pedir("rectora", "POST", "/school/me/invitations", json={"email": "n@eq.dev", "role": "student"})
    assert r.status_code == 201 and r.json()["email_sent"] is True, r.text
    iid = r.json()["id"]
    s = m.Sesion()
    s.get(Invitation, UUID(iid)).expires_at = datetime.utcnow() - timedelta(days=1)
    s.commit()
    s.close()
    lista = m.pedir("rectora", "GET", "/school/me/invitations?search=n@eq").json()
    assert lista["items"][0]["status"] == "expired"
    ruta = f"/school/me/invitations/{iid}/resend"
    assert m.pedir("psico", "POST", ruta).status_code == 403
    assert m.pedir("rectorsur", "POST", ruta).status_code == 404
    r = m.pedir("rectora", "POST", ruta, json={"expires_in_days": 5})
    assert r.status_code == 200 and r.json()["status"] == "pending" and r.json()["accept_url"]
    m.pedir("rectora", "DELETE", f"/school/me/invitations/{iid}")
    assert m.pedir("rectora", "POST", ruta).status_code == 409


def test_invitar_en_masa_avisa_antes_y_manda_los_correos(mundo, buzon):
    m = mundo
    filas = [
        {"email": "nuevo@eq.dev", "cohort_key": "11A"},
        {"email": "ANA@eq.dev"},
        {"email": "nuevo@eq.dev"},
        {"email": "malo"},
        {"email": "otro@eq.dev", "cohort_key": "zz"},
    ]
    d = m.pedir("rectora", "POST", "/school/me/students/bulk-invite/preview", json={"rows": filas}).json()
    assert [i["status"] for i in d["items"]] == [
        "ok", "ya_tiene_cuenta", "repetido", "correo_invalido", "grupo_no_existe"]
    assert (d["ok"], d["total"], d["seats_free"]) == (2, 5, 8)
    r = m.pedir("rectora", "POST", "/school/me/students/bulk-invite", json={"rows": [filas[0]], "expires_in_days": 7})
    assert r.json()["emails_queued"] == 1 and [c["to"] for c in buzon] == ["nuevo@eq.dev"]
    assert m.pedir("psico", "POST", "/school/me/students/bulk-invite/preview", json={"rows": filas}).status_code == 403


# --- colegio · lo demás --------------------------------------------------------


def test_resumen_config_y_recordatorio(mundo, buzon):
    m = mundo
    d = m.pedir("psico", "GET", "/school/me/resumen").json()
    assert d["students_total"] == 2 and {g["grade"] for g in d["by_grade"]} == {9, 11}
    assert (d["seats_total"], d["seats_used"], d["seats_free"]) == (10, 2, 8)
    assert m.pedir("rectora", "GET", "/school/me/config").json()["seats_total"] == 10
    cuerpo = {"student_user_ids": [str(m.ids["ana"]), str(m.ids["caro"])], "message": "Te falta poco"}
    r = m.pedir("psico", "POST", "/school/me/students/reminder", json=cuerpo).json()
    assert (r["notified"], r["emails_queued"], r["skipped"]) == (1, 1, 1)
    assert _avisos(m, "caro") == [] and len(_avisos(m, "ana", "school.reminder")) == 1
    assert m.pedir("psico", "POST", "/school/me/students/reminder", json=cuerpo).json()["already_reminded"] == 1
    assert m.pedir("rectorsur", "POST", "/school/me/students/reminder",
                   json={"student_user_ids": [str(m.ids["ana"])]}).status_code == 404
    for rol in ("mama", "ana", "asesor", "comercial"):
        assert m.pedir(rol, "GET", "/school/me/resumen").status_code == 403


def test_filtros_de_estudiantes_y_ficha(mundo):
    m = mundo
    nombres = lambda q, rol="rectora": [i["name"] for i in m.pedir(rol, "GET", f"/school/me/students?{q}").json()["items"]]  # noqa: E731
    assert nombres("grade=9") == ["Beto"]
    assert nombres(f"cohort_id={m.ids['g11a']}") == ["Ana"]
    assert nombres(f"cohort_id={m.ids['gsur']}") == []
    assert len(nombres("sort=stalled_first")) == 2
    d = m.pedir("rectora", "GET", f"/school/me/students/{m.ids['ana']}").json()
    assert d["cohort_label"] == "11A" and d["grade"] == 11 and d["age"] >= 17


def test_cambiar_de_grupo_no_toca_a_los_de_otro_colegio(mundo):
    from app.db.models import StudentCohortAssignment

    m = mundo
    s = m.Sesion()
    s.add(StudentCohortAssignment(cohort_id=m.ids["gsur"], student_user_id=m.ids["caro"]))
    s.commit()
    s.close()
    r = m.pedir("rectora", "POST", "/school/me/students/bulk-reassign-cohort", json={
        "student_user_ids": [str(m.ids["caro"]), str(m.ids["beto"])], "target_cohort_id": str(m.ids["g11a"])})
    assert r.json()["reassigned"] == 1, r.text
    s = m.Sesion()
    assert [a.cohort_id for a in s.query(StudentCohortAssignment).filter(
        StudentCohortAssignment.student_user_id == m.ids["caro"])] == [m.ids["gsur"]]
    s.close()


def test_grupos_psicologos_y_desempeno(mundo):
    m = mundo
    g = m.pedir("psico", "GET", "/school/me/cohorts").json()["items"][0]
    assert g["psychologists"][0]["name"] == "Psico" and sum(g["by_status"].values()) == 1
    p = m.pedir("rectora", "GET", "/school/me/psychologists-performance").json()
    assert p["items"][0]["students_in_cohorts"] == 1 and p["cohorts_without_psychologist"] == []
    ruta = f"/school/me/cohorts/{m.ids['g11a']}/psychologists/{m.ids['psico']}"
    assert m.pedir("rectorsur", "DELETE", ruta).status_code == 404
    assert m.pedir("psico", "DELETE", ruta).status_code == 403
    assert m.pedir("rectora", "DELETE", ruta).json() == {"removed": 1}
    p = m.pedir("rectora", "GET", "/school/me/psychologists-performance").json()
    assert [c["label"] for c in p["cohorts_without_psychologist"]] == ["11A"]
    r = m.pedir("rectora", "POST", "/school/me/cohorts", json={"key": "zz", "label": "ZZ"})
    assert r.json()["label"] == "ZZ", r.text


@pytest.mark.parametrize("kind,firma", [("rectoria", b"%PDF"), ("grupos", b"%PDF"), ("detenidos", b"PK")])
def test_descargas_del_colegio(mundo, kind, firma):
    r = mundo.pedir("rectora", "GET", f"/school/me/reports/download?kind={kind}")
    assert r.status_code == 200 and r.content.startswith(firma)
    assert mundo.pedir("psico", "GET", f"/school/me/reports/download?kind={kind}").status_code == 403
    r = mundo.pedir("rectorsur", "GET", f"/school/me/reports/download?kind={kind}&cohort_id={mundo.ids['g11a']}")
    assert r.status_code == 404


def test_el_excel_no_ejecuta_formulas_y_el_pdf_aguanta_un_emoji(mundo):
    from openpyxl import load_workbook

    from app.db.models import User

    m = mundo
    s = m.Sesion()
    u = s.get(User, m.ids["ana"])
    u.name = "=HYPERLINK(1) 🙂"
    u.onboarding_status = u.onboarding_status
    u.updated_at = datetime.utcnow() - timedelta(days=60)
    s.commit()
    s.close()
    assert m.pedir("rectora", "GET", "/school/me/reports/download?kind=grupos").status_code == 200
    r = m.pedir("rectora", "GET", "/school/me/reports/download?kind=detenidos")
    filas = list(load_workbook(io.BytesIO(r.content)).active.iter_rows(values_only=True))
    assert all(not str(f[0]).startswith("=") for f in filas)


def test_archivar_una_alerta_guarda_el_motivo(mundo):
    from app.db.models import ClinicalAlert

    m = mundo
    s = m.Sesion()
    a = ClinicalAlert(id=uuid4(), school_id=m.ids["norte"], student_user_id=m.ids["ana"],
                      pattern_type="anxiety", severity="high")
    s.add(a)
    s.commit()
    aid = a.id
    s.close()
    ruta = f"/school/me/clinical-alerts/{aid}/ack"
    assert m.pedir("rectorsur", "POST", ruta, json={"reason": "x"}).status_code == 404
    assert m.pedir("rectora", "POST", ruta, json={"reason": "Ya se habló"}).status_code == 200
    fila = m.pedir("rectora", "GET", "/school/me/clinical-alerts").json()
    fila = (fila["items"] if isinstance(fila, dict) else fila)[0]
    assert (fila["ack_reason"], fila["acknowledged_by_name"]) == ("Ya se habló", "Rectora")


def test_confirmados_de_un_evento(mundo):
    from app.db.models import SchoolEvent, SchoolEventRSVP

    m = mundo
    s = m.Sesion()
    ev = {}
    for org in ("norte", "prog"):
        e = SchoolEvent(id=uuid4(), school_id=m.ids[org], title="Feria", starts_at=datetime.utcnow(), audience="parents")
        s.add(e)
        s.flush()
        s.add(SchoolEventRSVP(event_id=e.id, user_id=m.ids["mama"], status="going"))
        ev[org] = e.id
    s.commit()
    s.close()
    d = m.pedir("rectora", "GET", f"/school/me/events/{ev['norte']}/confirmados").json()
    assert d["going"] == 1 and d["items"][0]["name"] == "Mama"
    d = m.pedir("coord", "GET", f"/school/me/events/{ev['prog']}/confirmados").json()
    assert d["going"] == 1 and d["items"] == []
    assert m.pedir("rectorsur", "GET", f"/school/me/events/{ev['norte']}/confirmados").status_code == 404


def test_un_programa_no_entra_a_lo_individual_nuevo(mundo):
    m = mundo
    for metodo, ruta in (
        ("GET", "/school/me/resumen"),
        ("POST", "/school/me/students/reminder"),
        ("GET", "/school/me/reports/download?kind=grupos"),
    ):
        r = m.pedir("coord", metodo, ruta, json={"student_user_ids": [str(uuid4())]} if metodo == "POST" else None)
        assert r.status_code == 403 and r.json()["detail"]["code"] == "solo_agregado", ruta
    assert m.pedir("coord", "GET", "/school/me/config").json()["tipo"] == "programa"


# --- asesoría y comercial ------------------------------------------------------


def test_enviar_un_programa_con_motivo(mundo):
    from app.db.models import Program, SavedOferta

    m = mundo
    s = m.Sesion()
    p = Program(id=uuid4(), program_id="p-diseno", type="pregrado", name="Diseño", slug="diseno", country="Canada", institution="X", active=True)
    s.add(p)
    s.commit()
    pid = str(p.id)
    s.close()
    ruta = f"/gh/students/{m.ids['libre']}/send-program"
    r = m.pedir("asesor", "POST", ruta, json={"oferta_id": pid, "note": "Va con lo tuyo"})
    assert r.json() == {"saved": True, "already_saved": False}, r.text
    assert m.pedir("asesor", "POST", ruta, json={"oferta_id": "diseno"}).json()["already_saved"] is True
    s = m.Sesion()
    assert s.query(SavedOferta).filter(SavedOferta.user_id == m.ids["libre"]).count() == 1
    s.close()
    assert "Va con lo tuyo" in _avisos(m, "libre", "program.recommended")[0].body
    assert m.pedir("asesor", "POST", ruta, json={"oferta_id": str(uuid4())}).status_code == 404
    # Estudiante de colegio que no ha pedido contacto: fuera del alcance.
    r = m.pedir("asesor", "POST", f"/gh/students/{m.ids['ana']}/send-program", json={"oferta_id": pid})
    assert r.status_code == 403
    for rol in ("psico", "comercial", "rectora", "libre"):
        assert m.pedir(rol, "POST", ruta, json={"oferta_id": pid}).status_code == 403


def test_listado_del_asesor_trae_sus_sesiones(mundo):
    m = mundo
    assert _agendar(m, "asesor", "libre", dias=3).status_code == 201
    _agendar(m, "asesor", "libre", dias=-2)
    d = m.pedir("asesor", "GET", "/gh/students?next=con_sesion").json()
    assert d["total"] == 1 and d["items"][0]["next_session_at"] and d["items"][0]["open_sessions_overdue"] == 1
    assert m.pedir("asesor", "GET", "/gh/students?next=sin_sesion").json()["total"] == 0


def test_filtros_del_comercial(mundo):
    from app.db.models import User

    m = mundo
    s = m.Sesion()
    for quien in ("libre", "ana"):
        u = s.get(User, m.ids[quien])
        u.gh_contact_requested_at, u.gh_contact_status = datetime.utcnow(), "pending"
    s.get(User, m.ids["libre"]).assigned_to_user_id = m.ids["comercial"]
    s.commit()
    s.close()
    nombres = lambda q: [i["name"] for i in m.pedir("comercial", "GET", f"/gh/contact-requests?{q}").json()["items"]]  # noqa: E731
    assert nombres("origin=b2c") == ["Libre"] and nombres("origin=colegio") == ["Ana"] and nombres("search=lib") == ["Libre"]
    leads = lambda a: m.pedir("comercial", "GET", f"/admin/crm/leads?assigned={a}").json()["items"]  # noqa: E731
    assert [(i["name"], i["assigned_to_name"]) for i in leads("me")] == [("Libre", "Comercial")]
    assert "Libre" not in [i["name"] for i in leads("none")]
    assert m.pedir("comercial", "GET", "/admin/crm/leads?assigned=xx").status_code == 422
    assert m.pedir("psico", "GET", "/admin/crm/leads").status_code == 403


def test_buscar_prospectos_no_deja_el_correo_en_el_registro(mundo):
    from app.db.models import AuditLog

    assert mundo.pedir("comercial", "GET", "/prospectos?q=ana@correo.com").status_code == 200
    s = mundo.Sesion()
    reg = s.query(AuditLog).filter(AuditLog.action == "prospectos.consultados").one()
    s.close()
    assert "ana@correo.com" not in str(reg.payload) and reg.payload["con_busqueda"] is True


# --- administrador -------------------------------------------------------------


def test_lo_que_necesita_atencion_y_la_ficha_de_una_cuenta(mundo):
    m = mundo
    d = m.pedir("root", "GET", "/admin/attention").json()
    assert len(d["licenses_expiring"]) == 3 and d["licenses_expiring"][0]["days_left"] == 9
    assert d["inactive_schools"] == [] and d["pending_consents"] == 0
    f = m.pedir("root", "GET", f"/admin/users/{m.ids['ana']}/detail").json()
    assert f["parents"][0]["name"] == "Mama" and f["user"]["school_name"] == "Org norte" and f["plan"]["plan"]
    assert m.pedir("root", "GET", f"/admin/users/{m.ids['mama']}/detail").json()["children"][0]["name"] == "Ana"
    for rol in ("rectora", "asesor", "comercial", "psico"):
        assert m.pedir(rol, "GET", "/admin/attention").status_code == 403
        assert m.pedir(rol, "GET", f"/admin/users/{m.ids['ana']}/detail").status_code == 403


def test_registro_en_palabras(mundo):
    m = mundo
    m.pedir("root", "POST", f"/admin/users/{m.ids['psico']}/suspend")
    m.pedir("rectora", "POST", f"/school/me/gh-coordination/handoff/{m.ids['ana']}", json={"consent_given": True})
    hoy = (datetime.utcnow() - timedelta(hours=5)).date().isoformat()
    d = m.pedir("root", "GET", f"/admin/audit-log?since={hoy}&until={hoy}").json()
    assert d["total"] >= 2 and d["by_category"]["cuentas"] == 1
    item = next(i for i in d["items"] if i["action"] == "user.suspend")
    assert (item["label"], item["category"], item["user_name"], item["resource_name"]) == (
        "Suspendió una cuenta", "cuentas", "Root", "Psico")
    d = m.pedir("root", "GET", "/admin/audit-log?category=comercial").json()
    assert [i["action"] for i in d["items"]] == ["school_admin.gh_handoff"]
    assert m.pedir("root", "GET", "/admin/audit-log?q=suspendi").json()["total"] == 1
    assert m.pedir("root", "GET", "/admin/audit-log?category=zz").status_code == 422
    ayer = (datetime.utcnow() - timedelta(days=2)).date().isoformat()
    assert m.pedir("root", "GET", f"/admin/audit-log?until={ayer}").json()["total"] == 0


def test_colegios_por_tipo_y_licencia_y_costos(mundo):
    m = mundo
    nombres = lambda q: [i["name"] for i in m.pedir("root", "GET", f"/schools?{q}").json()["items"]]  # noqa: E731
    assert nombres("tipo=programa") == ["Org prog"]
    assert len(nombres("license=expiring")) == 3 and nombres("license=none") == [] and nombres("license=expired") == []
    fila = next(i for i in m.pedir("root", "GET", "/schools").json()["items"] if i["name"] == "Org norte")
    assert (fila["seats_total"], fila["seats_used"]) == (10, 2)
    d = m.pedir("root", "GET", "/admin/integrations/ai-costs?days=7").json()
    assert d["previous_calls"] == 0 and d["change_pct"] is None
