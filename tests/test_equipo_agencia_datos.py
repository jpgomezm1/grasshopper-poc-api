"""Lo que pidieron las pantallas de comercial, asesoría y psicología · 2026-12."""
from __future__ import annotations

import io
from datetime import datetime

from tests.test_bot_gratuito_b4 import app_db  # noqa: F401
from tests.test_equipo_roles import mundo  # noqa: F401

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _programa(s, clave, **k):
    from app.db import models as M

    p = M.Program(**{**dict(
        program_id=clave, slug=clave, name=f"Programa {clave}", country="Spain", institution="Inst",
        type="pregrado", currency="USD", alliance_type="estandar"), **k})
    s.add(p)
    s.flush()
    return p


def _investigado(s, p, nombre, url, caidas=0):
    from app.db import models as M

    s.add(M.ProgramaInvestigado(
        institucion="Inst", nombre=nombre, nivel="pregrado", url_fuente=url, program_id=p.id,
        enlace_caidas_seguidas=caidas, enlace_revisado_en=datetime.utcnow()))


# --- la ficha del programa -----------------------------------------------------


def test_la_ficha_trae_lo_mismo_que_su_fila(mundo):  # noqa: F811
    m = mundo
    s = m.Sesion()
    p = _programa(s, "uno")
    _investigado(s, p, "Programa uno", "https://inst.dev/uno")
    varias = _programa(s, "varias")
    _investigado(s, varias, "A", "https://inst.dev/a")
    _investigado(s, varias, "B", "https://inst.dev/b")
    raro = _programa(s, "raro")
    _investigado(s, raro, "R", "javascript:alert(1)")
    cerrado = _programa(s, "cerrado")
    _investigado(s, cerrado, "C", "https://inst.dev/c", caidas=2)
    pid, ids = str(p.id), [str(x.id) for x in (varias, raro, cerrado)]
    s.commit()
    s.close()

    fila = next(i for i in m.pedir("comercial", "GET", "/programs").json()["items"] if i["id"] == pid)
    for ruta in (f"/programs/{pid}", "/programs/by-slug/uno"):
        f = m.pedir("asesor", "GET", ruta).json()
        for campo in ("revision", "tipo", "tipo_label", "pais_nombre", "continente"):
            assert f[campo] == fila[campo] and f[campo], campo
        assert f["pais_nombre"] == "España" and f["enlace_oficial"] == "https://inst.dev/uno"
    # Varias páginas, una dirección que no es web, o una que ya no responde: nada.
    for x in ids:
        assert m.pedir("comercial", "GET", f"/programs/{x}").json()["enlace_oficial"] is None
    # El panel reemplaza la ficha con lo que responde al editar.
    assert m.pedir("root", "PATCH", f"/programs/{pid}", json={"priority": 1}).json()["enlace_oficial"]
    for rol in ("psico", "rectora", "ana", "mama"):
        assert m.pedir(rol, "GET", f"/programs/{pid}").status_code == 403, rol


# --- exportar e importar --------------------------------------------------------


def _subir(m, contenido, commit=False, quien="root"):
    from app.core.rate_limiter import limiter

    limiter.reset()  # son 5 archivos por hora
    return m.pedir(quien, "POST", f"/programs/import?commit={'true' if commit else 'false'}",
                   files={"file": ("c.xlsx", contenido, XLSX)})


def test_lo_que_se_exporta_pasa_su_propia_revision_y_no_cambia_nada(mundo):  # noqa: F811
    from app.db import models as M

    m = mundo
    s = m.Sesion()
    _programa(s, "vacio", raw={"category": "High School", "programs_offered": ["X"]})
    _programa(s, "lleno", subject="Arte", city="Madrid", area="Arte", duration_months=12, cost_total=9000, budget_tier="low")
    s.commit()
    antes = {i["slug"]: i for i in m.pedir("root", "GET", "/programs").json()["items"]}
    archivo = m.pedir("root", "GET", "/programs/export.xlsx").content

    r = _subir(m, archivo).json()
    assert (r["errors"], r["valid_rows"], r["committed"]) == ([], 2, False)
    r = _subir(m, archivo, commit=True).json()
    assert r["committed"] and (r["inserted"], r["updated"]) == (0, 2), r
    despues = {i["slug"]: i for i in m.pedir("root", "GET", "/programs").json()["items"]}
    for slug in antes:
        assert {k: v for k, v in antes[slug].items() if k != "updated_at"} == {
            k: v for k, v in despues[slug].items() if k != "updated_at"}
    s.expire_all()
    p = s.query(M.Program).filter(M.Program.slug == "vacio").one()
    assert (p.cost_total, p.duration_months, p.budget_tier) == (None, None, None)
    assert p.raw["category"] == "High School" and p.raw["programs_offered"] == ["X"]
    s.close()
    assert _subir(m, archivo, quien="comercial").status_code == 403


def test_importar_rechaza_un_presupuesto_que_no_existe(mundo):  # noqa: F811
    from openpyxl import Workbook

    from app.api.v1.programs import REQUIRED_FIELDS
    from app.db import models as M

    m = mundo

    def archivo(**cambios):
        fila = {**dict(zip(REQUIRED_FIELDS, (
            "n1", "Nuevo", "nuevo", "Canada", "Toronto", "Inst", "pregrado", "Arte", "Arte", 12, 9000,
            "USD", "low", "estandar", "si"))), **cambios}
        wb = Workbook()
        wb.active.append(REQUIRED_FIELDS)
        wb.active.append([fila[c] for c in REQUIRED_FIELDS])
        b = io.BytesIO()
        wb.save(b)
        return b.getvalue()

    for campo, malo in (("budget_tier", "medio"), ("type", "tecnico"), ("currency", "PESOS"), ("alliance_type", "x")):
        r = _subir(m, archivo(**{campo: malo}), commit=True).json()
        assert [e["field"] for e in r["errors"]] == [campo] and malo in r["errors"][0]["msg"]
        assert r["committed"] is False and r["inserted"] == 0
    # Lo obligatorio de verdad sigue siéndolo.
    assert [e["field"] for e in _subir(m, archivo(name="")).json()["errors"]] == ["name"]
    assert _subir(m, archivo(budget_tier=" Medium "), commit=True).json()["inserted"] == 1
    s = m.Sesion()
    assert s.query(M.Program).one().budget_tier == "medium"
    s.close()
    assert m.pedir("root", "GET", "/programs").status_code == 200


# --- la ficha del estudiante en asesoría -------------------------------------------


def test_la_ficha_de_asesoria_trae_contacto_acudiente_y_avance(mundo):  # noqa: F811
    from app.db import models as M

    m = mundo
    s = m.Sesion()
    for quien in ("ana", "libre"):
        s.get(M.User, m.ids[quien]).phone = "300"
    s.get(M.User, m.ids["mama"]).phone = "311"
    s.commit()
    ruta = f"/gh/students/{m.ids['ana']}"
    assert m.pedir("asesor", "GET", ruta).status_code == 403  # no pidió contacto
    s.get(M.User, m.ids["ana"]).gh_contact_requested_at = datetime.utcnow()
    s.commit()
    s.close()

    r = m.pedir("asesor", "GET", ruta)
    d = r.json()
    assert d["phone"] == "300" and d["grade"] == 11
    assert d["parents"] == [{"name": "Mama", "relationship": "madre"}]
    assert d["avance"]["total"] == len(d["avance"]["pasos"]) and d["avance"]["hechos"] >= 1
    assert "311" not in r.text and "mama@eq.dev" not in r.text
    # Sin solicitud, hoy la asesoría no ve el teléfono: sigue sin verlo.
    libre = f"/gh/students/{m.ids['libre']}"
    assert m.pedir("asesor", "GET", libre).json()["phone"] is None
    assert m.pedir("root", "GET", libre).json()["phone"] == "300"
    for rol in ("comercial", "psico", "rectora", "mama", "ana"):
        assert m.pedir(rol, "GET", ruta).status_code == 403, rol


# --- tareas sobre una persona --------------------------------------------------------


def test_tareas_de_una_persona_sin_ver_las_de_otro(mundo):  # noqa: F811
    from app.db import models as M

    m = mundo
    s = m.Sesion()
    for de, sobre, texto in (("comercial", "libre", "mia"), ("comercial", "caro", "otra persona"), ("asesor", "libre", "ajena")):
        s.add(M.Task(assigned_to_user_id=m.ids[de], lead_user_id=m.ids[sobre], description=texto))
    s.commit()
    s.close()
    ruta = f"/tasks?lead_user_id={m.ids['libre']}"

    def textos(quien, cola=""):
        d = m.pedir(quien, "GET", ruta + cola).json()
        assert d["total"] == len(d["items"])
        return [i["description"] for i in d["items"]]

    assert textos("comercial") == ["mia"]
    assert textos("comercial", f"&user_id={m.ids['asesor']}") == ["mia"]
    assert textos("asesor") == ["ajena"] and textos("psico") == []
    assert textos("root", f"&user_id={m.ids['asesor']}") == ["ajena"]
    for rol in ("rectora", "mama", "ana"):
        assert m.pedir(rol, "GET", ruta).status_code == 403, rol


# --- psicología ------------------------------------------------------------------------


def test_el_tipo_mbti_de_un_test_hecho_en_la_app(mundo):  # noqa: F811
    from app.data.vocational_tests import VOCATIONAL_TESTS
    from app.services.psychometrics_service import _mbti_type
    from app.services.scoring_service import derive_test_extras

    preguntas = next(t for t in VOCATIONAL_TESTS if t["id"] == "mbti")["questions"]
    respuestas = {q["id"]: (q["options"][0]["value"] if q.get("options") else 5) for q in preguntas}
    extras = derive_test_extras("mbti", respuestas)
    assert len(extras["type"]) == 4
    assert _mbti_type({"EI": 50, "_extras": extras}) == extras["type"]
    assert _mbti_type({"type": "intj", "_extras": extras}) == "INTJ"
    assert _mbti_type({"_extras": None}) is None and _mbti_type({}) is None


def test_el_caso_creado_desde_una_alerta_se_lee(mundo):  # noqa: F811
    from app.db import models as M

    m = mundo
    s = m.Sesion()
    vieja = M.StudentCaseFollowup(
        student_user_id=m.ids["ana"], school_id=m.ids["norte"], case_type="otro", title="Viejo",
        description="Auto-creado desde alerta clínica · ansiedad_decision")
    s.add(vieja)
    alertas = [M.ClinicalAlert(student_user_id=m.ids["ana"], school_id=m.ids["norte"], severity="medium", pattern_type=t)
               for t in ("ansiedad_decision", "algo_nuevo")]
    s.add_all(alertas)
    s.commit()
    for a in [str(a.id) for a in alertas]:
        r = m.pedir("rectora", "POST", f"/school/me/clinical-alerts/{a}/ack",
                    json={"create_case": True, "case_title": "Hablar", "case_type": "otro"})
        assert r.status_code == 200, r.text
        caso = s.query(M.StudentCaseFollowup).order_by(M.StudentCaseFollowup.created_at.desc()).first()
        assert caso.description == "Se creó desde una alerta de la IA: señales que necesitan atención prioritaria."
    s.refresh(vieja)
    assert vieja.description.endswith("ansiedad_decision")
    s.close()
