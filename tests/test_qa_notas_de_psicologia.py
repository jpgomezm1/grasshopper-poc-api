"""QA 2026-12-21 #2 · La administración del colegio leía y escribía las notas de la
psicóloga en Casos. Ahora, en los casos que abrió psicología, ve que existen y su estado,
pero no la descripción, el cierre ni las notas. Los que abre ella misma los ve enteros."""
from __future__ import annotations

import pytest

from tests.test_bot_gratuito_b4 import app_db  # noqa: F401
from tests.test_equipo_roles import mundo  # noqa: F401


@pytest.fixture(autouse=True)
def _limpio():
    from app.core.rate_limiter import limiter

    limiter.reset()


def test_la_administracion_no_lee_ni_escribe_las_notas_de_psicologia(mundo):  # noqa: F811
    m = mundo
    r = m.pedir("psico", "POST", "/school/me/cases", json={
        "student_user_id": str(m.ids["ana"]), "case_type": "emocional",
        "title": "Seguimiento", "description": "Le interesa la salud mental adolescente"})
    assert r.status_code == 201, r.text
    caso = r.json()["id"]
    r = m.pedir("psico", "POST", f"/school/me/cases/{caso}/interventions",
                json={"action": "parent_contact", "content": "Llamada con la mamá"})
    assert r.status_code == 201, r.text

    # La administración ve que el caso existe, pero sin lo que escribió psicología.
    r = m.pedir("rectora", "GET", "/school/me/cases")
    assert r.status_code == 200
    visto = next(c for c in r.json() if c["id"] == caso)
    assert visto["notas_reservadas"] is True and visto["description"] is None
    assert "salud mental" not in r.text and "Llamada" not in r.text
    assert m.pedir("rectora", "GET", f"/school/me/cases/{caso}/interventions").status_code == 403
    r = m.pedir("rectora", "POST", f"/school/me/cases/{caso}/interventions",
                json={"action": "note", "content": "Una nota"})
    assert r.status_code == 403

    # Psicología lo sigue viendo todo.
    r = m.pedir("psico", "GET", f"/school/me/cases/{caso}/interventions")
    assert r.status_code == 200 and "Llamada con la mamá" in r.text
    visto = next(c for c in m.pedir("psico", "GET", "/school/me/cases").json() if c["id"] == caso)
    assert visto["description"] == "Le interesa la salud mental adolescente"
    assert visto["notas_reservadas"] is False


def test_lo_que_abre_la_administracion_lo_sigue_viendo(mundo):  # noqa: F811
    m = mundo
    r = m.pedir("rectora", "POST", "/school/me/cases", json={
        "student_user_id": str(m.ids["ana"]), "case_type": "otro",
        "title": "Cambio de ciudad", "description": "Se muda en enero."})
    assert r.status_code == 201, r.text
    caso = r.json()["id"]
    assert r.json()["description"] == "Se muda en enero."
    r = m.pedir("rectora", "POST", f"/school/me/cases/{caso}/interventions",
                json={"action": "note", "content": "Hablé con el papá"})
    assert r.status_code == 201
    assert "Hablé con el papá" in m.pedir("rectora", "GET", f"/school/me/cases/{caso}/interventions").text


def test_la_coordinacion_no_ve_puntajes_de_personalidad_ni_el_diario(mundo):  # noqa: F811
    """QA #7 · ve que hizo el test de personalidad, sin sus puntajes, y no ve el diario."""
    from app.db import models as M

    m = mundo
    s = m.Sesion()
    uid = m.ids["ana"]
    ses = M.Session(user_id=uid, current_step="a", answers={}, completed_steps=[])
    s.add(ses)
    s.flush()
    s.add_all([
        M.JournalEntry(session_id=ses.id, content="Me gusta la biología", entry_type=M.JournalEntryType.INTEREST),
        M.VocationalTestResult(user_id=uid, test_id="bigfive", answers={}, scores={"N": 60}),
        M.VocationalTestResult(user_id=uid, test_id="holland", answers={}, scores={"I": 30}),
    ])
    s.commit()
    s.close()

    def tests(quien):
        r = m.pedir(quien, "GET", f"/school/me/students/{uid}")
        assert r.status_code == 200, r.text
        return {t["test_id"]: t["scores"] for t in r.json()["tests"]}, r.json()["journal_entries"]

    hechos, diario = tests("rectora")
    assert hechos == {"bigfive": {}, "holland": {"I": 30}} and diario == []
    hechos, diario = tests("psico")
    assert hechos["bigfive"] == {"N": 60} and diario[0]["content"] == "Me gusta la biología"
