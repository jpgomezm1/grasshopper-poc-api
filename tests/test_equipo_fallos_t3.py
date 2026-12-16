"""Lo que encontró la revisión de comercial y administrador (T3) · 2026-12."""
from __future__ import annotations

import csv
import io
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from tests.test_bot_gratuito_b4 import app_db  # noqa: F401
from tests.test_equipo_fallos_t1 import _limpio  # noqa: F401
from tests.test_equipo_fallos_t2 import _cuenta
from tests.test_equipo_roles import _agendar, _avisos, mundo  # noqa: F401

SECRETO = "crisis de ansiedad, citar a la familia"


# --- 1 · el id de otra persona, en todas las rutas registradas ------------------------

# Rutas con id de persona que a propósito no siguen la regla de pertenencia.
PERMITIDAS = {
    # Documentado en `admin_planes.py`: comercial y asesoría activan planes de
    # cualquier estudiante, también de colegio.
    ("GET", "/api/v1/admin/planes/{user_id}"): {"comercial", "asesor"},
    ("POST", "/api/v1/admin/planes/{user_id}"): {"comercial", "asesor"},
}
_PERSONA = {"user_id", "student_id", "lead_user_id"}


def _cuerpo(app, ruta, metodo, persona):
    """Un cuerpo válido, sacado del esquema: con un 422 no se prueba el permiso."""
    doc = app.openapi()
    esquema = doc["paths"][ruta][metodo.lower()].get("requestBody", {}).get("content", {}).get("application/json", {}).get("schema")

    def valor(e, nombre=""):
        if "$ref" in e:
            return valor(doc["components"]["schemas"][e["$ref"].rsplit("/", 1)[1]], nombre)
        if "allOf" in e or "anyOf" in e:
            return valor((e.get("allOf") or e.get("anyOf"))[0], nombre)
        if "enum" in e:
            return e["enum"][0]
        if "const" in e:
            return e["const"]
        t = e.get("type")
        if t == "object":
            return {k: valor(v, k) for k, v in e.get("properties", {}).items() if k in e.get("required", [])}
        if t == "array":
            return [valor(e["items"], nombre)] * max(1, e.get("minItems", 1))
        if t == "boolean":
            return True
        if t in ("integer", "number"):
            return e.get("minimum", 1)
        return {"uuid": str(persona), "date-time": "2027-01-01T10:00:00Z", "email": "x@y.co"}.get(e.get("format"), "x" * max(e.get("minLength", 0), 20))

    return valor(esquema) if esquema else None


def test_ninguna_ruta_entrega_a_una_persona_ajena(mundo):  # noqa: F811
    """Recorre lo registrado: una ruta nueva con id de persona entra sola aquí."""
    m = mundo
    app = m.cliente.app
    rutas = [
        (metodo, r.path, r)
        for r in app.routes
        if hasattr(r, "methods")
        for metodo in r.methods - {"HEAD", "OPTIONS"}
        if _PERSONA & set(r.param_convertors)
    ]
    assert len(rutas) > 40
    # caro es de otro colegio y nunca pidió contacto: no es de ninguno de estos.
    roles = ("comercial", "asesor", "psico", "rectora", "coord", "mama", "beto")
    malas = []
    for metodo, ruta, _ in rutas:
        camino = ruta
        for p in _PERSONA:
            camino = camino.replace("{%s}" % p, str(m.ids["caro"]))
        while "{" in camino:  # ids secundarios (nota, reporte…)
            a, b = camino.index("{"), camino.index("}")
            camino = camino[:a] + str(m.ids["caro"]) + camino[b + 1:]
        cuerpo = _cuerpo(app, ruta, metodo, m.ids["caro"])
        if ruta.endswith("/admin/planes/{user_id}") and cuerpo:
            cuerpo["plan"] = "gratis"  # se valida con un patrón, no con una lista
        for rol in roles:
            if rol in PERMITIDAS.get((metodo, ruta), ()):
                continue
            r = m.pedir(rol, metodo, camino.removeprefix("/api/v1"), json=cuerpo)
            if r.status_code not in (403, 404) or "caro" in r.text.lower():
                malas.append((rol, metodo, ruta, r.status_code, r.text[:120]))
    assert not malas, "\n".join(map(str, malas))


def test_los_ids_que_van_en_el_cuerpo_tampoco(mundo):  # noqa: F811
    m = mundo
    caro = str(m.ids["caro"])
    for rol, ruta, cuerpo in (
        ("psico", "/gh/sessions", {"student_user_id": caro, "scheduled_at": "2027-01-01T10:00:00Z", "type": "exploration"}),
        ("asesor", "/gh/sessions", {"student_user_id": caro, "scheduled_at": "2027-01-01T10:00:00Z", "type": "exploration"}),
        ("psico", "/school/me/cases", {"student_user_id": caro, "case_type": "otro", "title": "Caso de prueba"}),
    ):
        r = m.pedir(rol, "POST", ruta, json=cuerpo)
        assert r.status_code in (403, 404), (rol, ruta, r.status_code, r.text)


def test_el_id_del_recorrido_o_de_un_registro_ajeno_tampoco_abre(mundo):  # noqa: F811
    """La otra puerta: el id no es de la persona sino de su recorrido, nota o caso."""
    from app.db import models as M

    m = mundo
    caro = m.ids["caro"]
    s = m.Sesion()
    recorrido = M.Session(user_id=caro)
    cita = M.OrientationSession(student_user_id=caro, advisor_user_id=m.ids["psicosur"], scheduled_at=datetime(2027, 1, 1),
                                duration_min=30, type="exploration", status="scheduled")
    filas = {
        "case_id": M.StudentCaseFollowup(student_user_id=caro, school_id=m.ids["sur"], case_type="otro", title="x", opened_by_user_id=m.ids["psicosur"]),
        "alert_id": M.ClinicalAlert(student_user_id=caro, school_id=m.ids["sur"], severity="high", pattern_type="x"),
        "note_id": M.StudentAdminNote(student_user_id=caro, school_id=m.ids["sur"], author_user_id=m.ids["rectorsur"], content="x"),
        "comment_id": M.LeadComment(lead_user_id=caro, author_user_id=m.ids["comercial"], body="x"),
    }
    s.add_all([recorrido, cita, *filas.values()])
    s.commit()
    ids = {k: f.id for k, f in filas.items()}
    sid, cita_id = recorrido.id, cita.id
    s.close()
    app, vistas, malas = m.cliente.app, 0, []
    for r in app.routes:
        params = set(getattr(r, "param_convertors", ()))
        if not hasattr(r, "methods") or "/admin/alerts" in r.path:  # alertas del sistema
            continue
        if "session_id" in params:
            valor = cita_id if "/gh/sessions" in r.path else sid
        elif params & set(ids):
            valor = ids[(params & set(ids)).pop()]
        else:
            continue
        camino = r.path.removeprefix("/api/v1")
        while "{" in camino:
            a, b = camino.index("{"), camino.index("}")
            camino = camino[:a] + str(valor) + camino[b + 1:]
        for metodo in r.methods - {"HEAD", "OPTIONS"}:
            vistas += 1
            cuerpo = _cuerpo(app, r.path, metodo, caro)
            for rol in ("comercial", "asesor", "psico", "rectora", "beto"):
                resp = m.pedir(rol, metodo, camino, json=cuerpo)
                if resp.status_code not in (403, 404):
                    malas.append((rol, metodo, r.path, resp.status_code, resp.text[:120]))
    assert vistas > 30
    assert not malas, "\n".join(map(str, malas))
    # Meter a un ajeno en un grupo propio no lo agrega.
    assert m.pedir("rectora", "POST", f"/school/me/cohorts/{m.ids['g11a']}/students", json={"student_user_ids": [str(caro)]}).json() == {"assigned": 0}


@pytest.mark.parametrize("rol", ["comercial", "asesor"])
def test_las_rutas_de_comercial_siguen_la_regla_de_la_ficha(mundo, rol):  # noqa: F811
    from app.db import models as M

    m = mundo
    m.pedir("psico", "POST", "/tasks", json={"description": SECRETO, "lead_user_id": str(m.ids["ana"])})
    base = f"/admin/commercial/leads/{m.ids['ana']}"
    for met, cola, cuerpo in (("GET", "activity", None), ("GET", "comments", None), ("GET", "tags", None), ("GET", "benchmarks", None),
                              ("POST", "comments", {"body": "hola"}), ("PUT", "tags", {"tag_ids": []})):
        r = m.pedir(rol, met, f"{base}/{cola}", json=cuerpo)
        assert r.status_code == 403 and SECRETO not in r.text, cola
    s = m.Sesion()
    assert s.query(M.LeadComment).count() == 0
    # Cuando pide orientación sí la ven, pero no lo que anotó su psicóloga.
    ana = s.get(M.User, m.ids["ana"])
    ana.gh_contact_requested_at, ana.gh_contact_status = datetime.utcnow(), "pending"
    s.commit()
    s.close()
    r = m.pedir(rol, "POST", base + "/comments", json={"body": "hola", "mentions": [str(m.ids["beto"]), str(m.ids["asesor"]), str(m.ids["comercial"])]})
    assert r.status_code == 201
    assert _avisos(m, "beto", "comment.mention") == []
    r = m.pedir(rol, "GET", base + "/activity")
    assert r.status_code == 200 and SECRETO not in r.text
    assert SECRETO in m.pedir("root", "GET", base + "/activity").text
    # Alguien que llegó directo, como siempre. Un acudiente no es un prospecto.
    assert m.pedir(rol, "GET", f"/admin/commercial/leads/{m.ids['libre']}/comments").status_code == 200
    assert m.pedir(rol, "GET", f"/admin/commercial/leads/{m.ids['mama']}/comments").status_code == 403


# --- 2 · tareas ------------------------------------------------------------------------


def test_una_tarea_no_revela_a_quien_no_se_puede_ver(mundo):  # noqa: F811
    from app.db import models as M

    m = mundo
    casos = (("psico", "caro", "ana"), ("comercial", "ana", "libre"), ("asesor", "ana", "libre"), ("comercial", "root", "libre"))
    for rol, ajena, propia in casos:
        r = m.pedir(rol, "POST", "/tasks", json={"description": "llamar", "lead_user_id": str(m.ids[ajena])})
        assert r.status_code == 404 and ajena not in r.text.lower(), (rol, ajena)
        r = m.pedir(rol, "POST", "/tasks", json={"description": "llamar", "lead_user_id": str(m.ids[propia])})
        assert r.status_code == 201 and r.json()["lead_name"] == propia.capitalize()
        tid = r.json()["id"]
        r = m.pedir(rol, "PATCH", f"/tasks/{tid}", json={"lead_user_id": str(m.ids[ajena])})
        assert r.status_code == 404 and ajena not in r.text.lower()
        assert m.pedir(rol, "PATCH", f"/tasks/{tid}", json={"status": "done", "lead_user_id": str(m.ids[propia])}).status_code == 200
        assert m.pedir(rol, "PATCH", f"/tasks/{tid}", json={"lead_user_id": None}).json()["lead_user_id"] is None
    s = m.Sesion()
    assert s.query(M.Task).count() == len(casos)
    # Una que quedó de antes: se puede cerrar, sin nombre ni correo.
    vieja = M.Task(assigned_to_user_id=m.ids["psico"], lead_user_id=m.ids["caro"], description="vieja", status="open",
                   priority="normal", due_at=datetime.utcnow() - timedelta(days=1))
    s.add(vieja)
    s.commit()
    tid = vieja.id
    s.close()
    for ruta in ("/tasks", "/admin/commercial/today"):
        r = m.pedir("psico", "GET", ruta)
        # El texto lo escribe una persona y suele llevar el nombre: tampoco sale.
        assert r.status_code == 200 and str(tid) in r.text, ruta
        assert "vieja" not in r.text and "caro" not in r.text.lower(), ruta
    assert m.pedir("psico", "PATCH", f"/tasks/{tid}", json={"description": "otra"}).status_code == 404
    r = m.pedir("psico", "PATCH", f"/tasks/{tid}", json={"status": "done"})
    assert r.status_code == 200 and r.json()["lead_name"] is None


# --- 3 · la sesión abierta sigue la regla del ingreso -------------------------------------


@pytest.mark.parametrize("quien", ["psico", "rectora", "comercial", "ana", "mama"])
def test_suspender_corta_la_sesion_y_reactivar_la_devuelve(mundo, quien):  # noqa: F811
    m = mundo
    assert m.pedir(quien, "GET", "/auth/me").status_code == 200
    assert m.pedir("root", "POST", f"/admin/users/{m.ids[quien]}/suspend").json()["estado"] == "suspendida"
    r = m.pedir(quien, "GET", "/auth/me")
    assert r.status_code == 401 and "suspendida" in r.json()["detail"]
    assert m.pedir(quien, "POST", "/tasks", json={"description": "no debe"}).status_code == 401
    assert m.pedir("root", "POST", f"/admin/users/{m.ids[quien]}/reactivate").json()["estado"] == "activa"
    assert m.pedir(quien, "GET", "/auth/me").status_code == 200


def test_archivar_corta_a_su_equipo_y_estudiantes_y_a_nadie_mas(mundo):  # noqa: F811
    m = mundo
    assert m.pedir("root", "DELETE", f"/schools/{m.ids['norte']}").status_code == 200
    for quien in ("rectora", "psico", "ana", "beto"):
        r = m.pedir(quien, "GET", "/auth/me")
        assert r.status_code == 401 and "archivado" in r.json()["detail"], quien
    for quien in ("mama", "caro", "rectorsur", "libre", "comercial", "root"):
        assert m.pedir(quien, "GET", "/auth/me").status_code == 200, quien
    # «Ver como» sigue sirviendo sobre un colegio archivado, y se puede salir.
    r = m.pedir("root", "POST", f"/admin/impersonate/{m.ids['ana']}/start", json={"scope": "read_only"})
    token = r.json()["token"]
    assert m.pedir(None, "GET", "/auth/me", token=token).status_code == 200
    m.pedir("root", "POST", f"/admin/users/{m.ids['ana']}/suspend")
    assert m.pedir(None, "GET", "/auth/me", token=token).status_code == 401
    assert m.pedir(None, "POST", "/admin/impersonate/stop", token=token).status_code < 300
    assert m.pedir("root", "POST", f"/schools/{m.ids['norte']}/restore").status_code == 200
    assert m.pedir("rectora", "GET", "/auth/me").status_code == 200


def test_el_ingreso_y_la_sesion_dicen_lo_mismo():
    from app.api.v1.auth import motivo_de_bloqueo
    from app.db.models import UserRole

    def u(**k):
        return SimpleNamespace(**{"is_active": True, "suspended_at": None, "school_id": 1, "role": UserRole.STUDENT, **k})

    assert motivo_de_bloqueo(u(is_active=None), False) is None  # cuentas viejas
    assert "desactivada" in motivo_de_bloqueo(u(is_active=False), False)[2]
    assert motivo_de_bloqueo(u(), True)[0] == "auth.login_failed_archived_school"
    assert motivo_de_bloqueo(u(role=UserRole.SUPER_ADMIN), True) is None


def test_el_login_rechaza_con_la_misma_regla(mundo):  # noqa: F811
    from app.api.v1.auth import get_password_hash
    from app.db import models as M

    m = mundo
    s = m.Sesion()
    s.get(M.User, m.ids["psico"]).hashed_password = get_password_hash("clave-larga-1")
    s.commit()
    s.close()

    def entrar():
        return m.cliente.post("/api/v1/auth/login", json={"email": "psico@eq.dev", "password": "clave-larga-1"})

    assert entrar().status_code == 200
    m.pedir("root", "DELETE", f"/schools/{m.ids['norte']}")
    assert entrar().status_code == 403 and "archivado" in entrar().json()["detail"]


# --- 4 · fórmulas ----------------------------------------------------------------------------


def test_un_nombre_con_formula_no_se_ejecuta_en_ningun_archivo(mundo):  # noqa: F811
    from openpyxl import load_workbook

    m = mundo
    malo = '=HYPERLINK("http://x","ver")'
    _cuenta(m, "hostil", "student")
    from app.db import models as M

    s = m.Sesion()
    s.get(M.User, m.ids["hostil"]).name = malo
    s.add(M.Program(program_id="P1", name=malo, slug="p1", country="Canadá", institution="U", type="curso_corto", currency="USD",
                    alliance_type="estandar", active=True))
    s.commit()
    s.close()
    r = m.pedir("comercial", "GET", "/admin/crm/leads/export?format=csv")
    assert r.status_code == 200 and "'" + malo in {c for f in csv.reader(io.StringIO(r.text)) for c in f}
    for quien, ruta in (("comercial", "/admin/crm/leads/export?format=xlsx"), ("root", "/programs/export.xlsx")):
        r = m.pedir(quien, "GET", ruta)
        assert r.status_code == 200, r.text
        celdas = [c for fila in load_workbook(io.BytesIO(r.content)).active for c in fila]
        assert any("HYPERLINK" in str(c.value) for c in celdas) and not [c for c in celdas if c.data_type == "f"], ruta


# --- 5, 6 y el cupo · importar ---------------------------------------------------------------


def _libro(**cambios):
    from openpyxl import Workbook

    fila = {"program_id": "X1", "name": "Uno", "slug": "uno", "country": "Canadá", "city": "Toronto", "institution": "U",
            "type": "curso_corto", "area": "a", "subject": "b", "duration_months": 6, "cost_total": 100, "currency": "USD",
            "budget_tier": "", "alliance_type": "estandar", "active": "si", **cambios}
    fila = {k: v for k, v in fila.items() if v != "QUITAR"}
    w = Workbook()
    w.active.append(list(fila))
    w.active.append(list(fila.values()))
    b = io.BytesIO()
    w.save(b)
    return b.getvalue()


def _subir(m, contenido, commit=False):
    return m.pedir("root", "POST", f"/programs/import?commit={'true' if commit else 'false'}",
                   files={"file": ("c.xlsx", contenido, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")})


def test_importar_usa_los_limites_del_formulario(mundo):  # noqa: F811
    m = mundo
    for campo, malos in (("cost_total", (-5, 1_000_000_001)), ("duration_months", (-9, 0, 121))):
        for malo in malos:
            errores = _subir(m, _libro(**{campo: malo})).json()["errors"]
            assert len(errores) == 1, errores
            (e,) = errores
            assert e["field"] == campo and e["msg"].startswith("tiene que estar entre")
    assert _subir(m, _libro(cost_total=0, duration_months=120)).json()["errors"] == []
    assert _subir(m, _libro(cost_total="", duration_months="")).json()["errors"] == []


def test_los_errores_del_archivo_estan_en_espanol(mundo):  # noqa: F811
    r = _subir(mundo, b"esto no es un excel")
    assert r.status_code == 400 and r.json()["detail"].startswith("No pudimos leer el archivo.")
    r = _subir(mundo, _libro(program_id="QUITAR", cost_total="QUITAR"))
    assert r.status_code == 400 and "Código (program_id), Costo total (cost_total)" in r.json()["detail"]


def test_revisar_no_gasta_el_cupo_de_importar(mundo, monkeypatch):  # noqa: F811
    from app.config import get_settings

    if not get_settings().rate_limit_enabled:
        monkeypatch.setattr(get_settings(), "rate_limit_enabled", True)
    m = mundo
    for _ in range(8):
        assert _subir(m, _libro()).status_code == 200
    codigos = [_subir(m, _libro(), commit=True).status_code for _ in range(6)]
    assert codigos == [200] * 5 + [429]


# --- 8 y 9 · cuentas ----------------------------------------------------------------------------


def test_eliminada_y_suspendida_se_distinguen(mundo):  # noqa: F811
    m = mundo
    m.pedir("root", "POST", f"/admin/users/{m.ids['beto']}/suspend")
    assert m.pedir("root", "DELETE", f"/admin/users/{m.ids['ana']}").status_code == 204

    def lista(estado):
        return {u["name"]: u["estado"] for u in m.pedir("root", "GET", f"/admin/users?status={estado}&role=student").json()["items"]}

    assert lista("suspended") == {"Beto": "suspendida"}
    assert lista("inactive") == {"Ana": "eliminada"}
    assert set(lista("active")) == {"Caro", "Libre"}


@pytest.mark.parametrize("via", ["masiva", "ficha"])
def test_mover_de_colegio_saca_del_grupo_y_el_anterior_deja_de_verlo(mundo, via):  # noqa: F811
    from app.db import models as M

    m = mundo
    caso = m.pedir("psico", "POST", "/school/me/cases", json={"student_user_id": str(m.ids["ana"]), "case_type": "otro", "title": "Caso de Ana"}).json()["id"]
    s = m.Sesion()
    s.add(M.ClinicalAlert(student_user_id=m.ids["ana"], school_id=m.ids["norte"], severity="high", pattern_type="x"))
    s.commit()
    m.pedir("rectora", "POST", f"/school/me/students/{m.ids['ana']}/invite-parents", json={"emails": [{"email": "tia@eq.dev", "relationship": "guardian"}]})
    assert m.pedir("rectora", "GET", "/school/me/resumen").json()["pending_alerts"] == 1

    def mover(a):
        if via == "masiva":
            return m.pedir("root", "POST", "/admin/users/bulk/move-school", json={"user_ids": [str(m.ids["ana"])], "target_school_id": str(m.ids[a])})
        return m.pedir("root", "PATCH", f"/admin/users/{m.ids['ana']}", json={"school_id": str(m.ids[a])})

    assert mover("sur").status_code == 200
    for quien in ("psico", "rectora"):
        assert m.pedir(quien, "GET", "/school/me/cases").json() == []
        assert m.pedir(quien, "GET", "/school/me/clinical-alerts").json() == []
        assert m.pedir(quien, "GET", f"/school/me/cases/{caso}/interventions").status_code == 404
        assert m.pedir(quien, "PATCH", f"/school/me/cases/{caso}", json={"status": "resolved"}).status_code == 404
        assert m.pedir(quien, "GET", f"/school/me/students/{m.ids['ana']}").status_code == 404
    assert m.pedir("rectora", "GET", "/school/me/resumen").json()["pending_alerts"] == 0
    grupos = {g["id"]: g["students_count"] for g in m.pedir("rectora", "GET", "/school/me/cohorts").json()["items"]}
    assert grupos[str(m.ids["g11a"])] == 0
    assert m.pedir("rectora", "GET", "/school/me/invitations?status=pending").json()["items"] == []
    # El colegio nuevo ve a la persona, no el caso del anterior. Y nada se borró.
    assert m.pedir("psicosur", "GET", f"/school/me/students/{m.ids['ana']}").status_code == 200
    assert m.pedir("psicosur", "GET", "/school/me/cases").json() == []
    assert s.query(M.StudentCaseFollowup).count() == 1
    s.close()
    assert mover("norte").status_code == 200
    assert [c["id"] for c in m.pedir("psico", "GET", "/school/me/cases").json()] == [caso]


# --- 22 · las sesiones siguen al estudiante, no a quien las creó ------------------------


def _mover(m, via, quien, a):
    if via == "masiva":
        return m.pedir("root", "POST", "/admin/users/bulk/move-school", json={"user_ids": [str(m.ids[quien])], "target_school_id": str(m.ids[a])})
    return m.pedir("root", "PATCH", f"/admin/users/{m.ids[quien]}", json={"school_id": str(m.ids[a]) if a else None})


@pytest.mark.parametrize("via,destino", [("masiva", "sur"), ("ficha", "sur"), ("ficha", None)])
def test_la_psicologa_anterior_pierde_las_sesiones(mundo, via, destino):  # noqa: F811
    from app.db import models as M

    m = mundo
    s = m.Sesion()
    ana = s.get(M.User, m.ids["ana"])
    ana.gh_contact_requested_at = datetime.utcnow()  # también la lleva asesoría
    s.commit()
    futura = _agendar(m, dias=3).json()["id"]
    pasada = _agendar(m, dias=-3).json()["id"]
    cerrada = _agendar(m, dias=-9).json()["id"]
    assert m.pedir("psico", "PATCH", f"/gh/sessions/{cerrada}", json={"status": "completed", "summary": "Hablamos"}).status_code == 200
    de_asesoria = _agendar(m, quien="asesor", dias=4).json()["id"]
    de_beto = _agendar(m, estudiante="beto", dias=5).json()["id"]
    nota = m.pedir("psico", "POST", f"/gh/sessions/{cerrada}/notes", json={"content": "x", "privacy": "shared_team"}).json()["id"]
    s.add_all([
        M.Task(assigned_to_user_id=m.ids["psico"], lead_user_id=m.ids["ana"], description="Llamar a Ana", status="open",
               priority="normal", due_at=datetime.utcnow() + timedelta(minutes=30)),
        M.Notification(user_id=m.ids["psico"], type="task.created", title="Solicitud de sesión", body="Ana pidió agendar una sesión",
                       data={"lead_user_id": str(m.ids["ana"]), "navigate_to": "/tasks"}),
    ])
    s.commit()
    tarea = s.query(M.Task).one().id
    s.add(M.Notification(user_id=m.ids["psico"], type="task.due_soon", title="Tarea próxima · Llamar a Ana", data={"task_id": str(tarea)}))
    s.commit()
    assert "Ana" in m.pedir("psico", "GET", "/notifications/me").text
    avisos_antes = len(_avisos(m, "ana", "session.cancelled"))

    assert _mover(m, via, "ana", destino).status_code == 200

    # Nada de Ana, ni para leer ni para escribir.
    ids = [x["id"] for x in m.pedir("psico", "GET", "/gh/sessions").json()["items"]]
    assert ids == [de_beto]
    assert m.pedir("psico", "GET", f"/gh/sessions?student_user_id={m.ids['ana']}").json()["items"] == []
    assert m.pedir("psico", "GET", "/gh/sessions-stats").json()["total"] == 1
    for sid in (futura, pasada, cerrada):
        for metodo, ruta, cuerpo in (
            ("GET", "", None), ("PATCH", "", {"status": "no_show"}), ("DELETE", "", None),
            ("GET", "/notes", None), ("POST", "/notes", {"content": "y", "privacy": "private"}),
            ("PATCH", f"/notes/{nota}", {"content": "z"}), ("DELETE", f"/notes/{nota}", None),
        ):
            r = m.pedir("psico", metodo, f"/gh/sessions/{sid}{ruta}", **({"json": cuerpo} if cuerpo else {}))
            assert r.status_code in (403, 404) and "Ana" not in r.text, (metodo, ruta, r.status_code)
    for ruta in ("/tasks", "/notifications/me", "/admin/commercial/today"):
        r = m.pedir("psico", "GET", ruta)
        assert r.status_code == 200 and "Ana" not in r.text and "ana@" not in r.text, ruta
    equipo = {p["psychologist_user_id"]: p for p in m.pedir("rectora", "GET", "/school/me/psychologists-performance").json()["items"]}
    assert equipo[str(m.ids["psico"])]["sessions_count"] == 1

    # La futura se canceló, con su motivo y un solo aviso; lo demás, intacto.
    s.expire_all()
    estado = {str(x.id): (x.status, x.summary) for x in s.query(M.OrientationSession).all()}
    motivo = "cambiaste de colegio" if destino else "ya no estás en ese colegio"
    assert estado[futura][0] == "cancelled" and motivo in estado[futura][1]
    assert estado[pasada] == ("scheduled", None) and estado[cerrada] == ("completed", "Hablamos")
    assert estado[de_asesoria][0] == "scheduled" and estado[de_beto][0] == "scheduled"
    assert s.query(M.SessionNote).count() == 1
    avisos = _avisos(m, "ana", "session.cancelled")
    assert len(avisos) == avisos_antes + 1 and motivo in avisos[-1].body
    assert avisos[-1].data["navigate_to"] == "/me/sessions"
    if destino is None:
        assert s.get(M.User, m.ids["ana"]).school_id is None
        assert s.query(M.StudentCohortAssignment).filter_by(student_user_id=m.ids["ana"]).count() == 0

    # Asesoría conserva la suya; la psicóloga nueva, los permisos de siempre.
    assert [x["id"] for x in m.pedir("asesor", "GET", "/gh/sessions").json()["items"]] == [de_asesoria]
    assert m.pedir("asesor", "PATCH", f"/gh/sessions/{de_asesoria}", json={"duration_min": 30}).status_code == 200
    vistas = {x["id"] for x in m.pedir("psicosur", "GET", "/gh/sessions").json()["items"]}
    assert vistas == ({futura, pasada, cerrada, de_asesoria} if destino else set())
    s.close()


def test_sin_tocar_el_colegio_no_se_cancela_nada(mundo):  # noqa: F811
    m = mundo
    sid = _agendar(m).json()["id"]
    assert m.pedir("root", "PATCH", f"/admin/users/{m.ids['ana']}", json={"name": "Ana"}).status_code == 200
    assert _mover(m, "ficha", "ana", "norte").status_code == 200
    assert _mover(m, "masiva", "ana", "norte").status_code == 200
    assert m.pedir("psico", "GET", f"/gh/sessions/{sid}").json()["status"] == "scheduled"
    assert _avisos(m, "ana", "session.cancelled") == []


def test_si_el_cambio_falla_no_queda_cita_cancelada_ni_aviso(mundo, monkeypatch):  # noqa: F811
    from app.api.v1 import users_admin

    m = mundo
    sid = _agendar(m).json()["id"]

    def falla(*a, **k):
        raise RuntimeError("se cayó")

    monkeypatch.setattr(users_admin, "log_action", falla)
    with pytest.raises(RuntimeError):
        _mover(m, "masiva", "ana", "sur")
    assert m.pedir("psico", "GET", f"/gh/sessions/{sid}").json()["status"] == "scheduled"
    assert _avisos(m, "ana", "session.cancelled") == []


def test_si_se_va_la_psicologa_sus_citas_se_cancelan(mundo):  # noqa: F811
    m = mundo
    sid = _agendar(m).json()["id"]
    assert _mover(m, "ficha", "psico", "sur").status_code == 200
    assert m.pedir("psico", "GET", "/gh/sessions").json()["items"] == []
    assert m.pedir("root", "GET", f"/gh/sessions/{sid}").json()["status"] == "cancelled"
    assert "tu psicóloga ya no está" in _avisos(m, "ana", "session.cancelled")[-1].body


def test_asesoria_pierde_la_sesion_solo_si_pierde_al_estudiante(mundo):  # noqa: F811
    m = mundo
    sid = _agendar(m, quien="asesor", estudiante="libre").json()["id"]
    assert m.pedir("asesor", "GET", f"/gh/sessions/{sid}").status_code == 200
    # Entra a un colegio sin haber pedido orientación: ya no le toca.
    assert _mover(m, "ficha", "libre", "norte").status_code == 200
    assert m.pedir("asesor", "GET", f"/gh/sessions/{sid}").status_code == 403
    assert m.pedir("asesor", "GET", "/gh/sessions").json()["items"] == []
    assert m.pedir("asesor", "GET", "/gh/sessions-stats").json()["total"] == 0


# --- 14 · licencias ---------------------------------------------------------------------------------


def test_al_renovar_la_anterior_queda_reemplazada(mundo):  # noqa: F811
    m = mundo
    ruta = f"/schools/{m.ids['norte']}/licenses"
    r = m.pedir("root", "POST", ruta, json={"tier": "pro", "seats": 50, "expires_at": "2028-01-01T00:00:00"})
    assert r.status_code == 201, r.text
    assert [x["replaced"] for x in m.pedir("root", "GET", ruta).json()] == [False, True]


def test_el_aviso_de_tarea_por_vencer_dice_la_hora_de_colombia(mundo):  # noqa: F811
    from app.core.hora_colombia import en_colombia, hora_para_leer
    from app.db import models as M
    from app.services.commercial_service import emit_task_due_soon_notifications

    assert hora_para_leer(datetime(2026, 12, 16, 20, 5)) == "3:05 p. m."
    assert hora_para_leer(datetime(2026, 12, 16, 5, 0)) == "12:00 a. m."

    m = mundo
    s = m.Sesion()
    vence = datetime.utcnow() + timedelta(minutes=30)
    s.add(M.Task(assigned_to_user_id=m.ids["psico"], description="Preparar taller", status="open",
                 priority="normal", due_at=vence))
    s.commit()
    assert emit_task_due_soon_notifications(s) == 1
    aviso = s.query(M.Notification).filter(M.Notification.type == "task.due_soon").one()
    assert aviso.body == f"Vence en menos de una hora, a las {hora_para_leer(vence)}"
    assert f":{en_colombia(vence).minute:02d} " in aviso.body and "T" not in aviso.body
