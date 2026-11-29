"""Los datos de demo del Colegio de Prueba Mentoring · auditoría UI/UX (2026-11-29).

Protege que:
 1. Sin `--aplicar` no se escribe nada, y sin el colegio de prueba no se crea nada.
 2. Siembra 25 estudiantes en 9°-12° con estados variados, cursos, tests con el
    scoring del backend (no con IA), rutas, una alerta, un caso, un evento y
    consentimientos firmados y pendientes.
 3. Nada que dispare Bitrix, correos o IA: sin consentimiento de CRM ni de
    comunicaciones, sin solicitud de consentimiento con correo de acudiente, y
    ni el SDK de Anthropic ni la red se tocan durante la siembra.
 4. Correrlo dos veces no duplica; `--borrar` quita solo lo suyo.
 5. El CRM de la agencia no lista a los `demo.*` como prospectos.
"""
from __future__ import annotations

import importlib.util
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.data.vocational_tests import calculate_vocational_scores
from app.db.models import (
    Base,
    CaseIntervention,
    ClinicalAlert,
    Cohort,
    CohortPsychologistAssignment,
    OnboardingStatus,
    Route,
    School,
    SchoolEvent,
    SchoolEventRSVP,
    SchoolLegalDocument,
    SchoolLegalSignature,
    StudentCaseFollowup,
    StudentCohortAssignment,
    User,
    UserRole,
    VocationalTestResult,
)

_RUTA = Path(__file__).resolve().parent.parent / "scripts" / "sembrar_colegio_demo.py"
_spec = importlib.util.spec_from_file_location("sembrar_colegio_demo", _RUTA)
script = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = script
_spec.loader.exec_module(script)

AHORA = datetime(2026, 11, 29, 17, 0, 0)


def _hash(clave: str) -> str:
    # bcrypt real tarda ~0,3 s por cuenta; aquí no se prueba el hash.
    return "hash-de-prueba"


@pytest.fixture()
def db():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    sesion = sessionmaker(bind=engine)()
    try:
        yield sesion
    finally:
        sesion.close()
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


@pytest.fixture()
def colegio(db):
    """Lo que deja `sembrar_staff_de_prueba.py`: el colegio y sus cuentas."""
    org = School(name="Colegio de Prueba Mentoring", slug=script.SLUG, tipo="colegio", license_active=True)
    db.add(org)
    db.flush()
    for email, rol in [
        (script.ADMIN, UserRole.SCHOOL_ADMIN),
        (script.PSICOLOGA, UserRole.PSYCHOLOGIST),
        (script.ESTUDIANTE_PRUEBA, UserRole.STUDENT),
    ]:
        db.add(User(email=email, hashed_password="x", role=rol, school_id=org.id))
    # Algo ajeno en el mismo colegio, que --borrar no debe tocar.
    db.add(Cohort(school_id=org.id, key="11B-2026", label="11° B"))
    db.add(SchoolEvent(school_id=org.id, title="Reunión de padres", starts_at=AHORA, audience="parents"))
    db.commit()
    return org


@pytest.fixture()
def sin_red(monkeypatch):
    """Frontera: el SDK de Anthropic, la red y el backend de correo revientan si se tocan."""
    import anthropic
    import httpx

    def _no(*a, **k):
        raise AssertionError("la siembra no debe llamar a la IA, a Bitrix ni a la red")

    monkeypatch.setattr(anthropic.Anthropic, "__init__", _no)
    monkeypatch.setattr(httpx.Client, "send", _no)
    monkeypatch.setattr("app.services.email_service.get_backend", _no)
    try:
        import requests

        monkeypatch.setattr(requests.Session, "request", _no)
    except ImportError:  # pragma: no cover
        pass


def _sembrar(db, aplicar=True):
    return script.sembrar(db, aplicar=aplicar, ahora=AHORA, hasher=_hash)


def _demos(db):
    return db.query(User).filter(User.email.like("demo.%@grasshopper.dev")).all()


def test_sin_colegio_no_hace_nada(db):
    informe = _sembrar(db)
    assert informe[0]["accion"] == "no existe"
    assert db.query(User).count() == 0


def test_sin_aplicar_no_escribe(db, colegio):
    antes = db.query(User).count()
    informe = _sembrar(db, aplicar=False)
    assert db.query(User).count() == antes
    assert db.query(VocationalTestResult).count() == 0
    assert sum(1 for f in informe if f["quien"].startswith("demo.")) == 25


def test_siembra_variada_y_sin_ia_ni_bitrix_ni_correos(db, colegio, sin_red):
    _sembrar(db)
    demos = _demos(db)
    assert len(demos) == 25
    assert {u.grade for u in demos} == {9, 10, 11, 12}
    assert all(u.school_id == colegio.id and u.role == UserRole.STUDENT for u in demos)
    estados = {u.onboarding_status for u in demos}
    assert estados == {OnboardingStatus.COMPLETED, OnboardingStatus.IN_PROGRESS, OnboardingStatus.NOT_STARTED}

    # Bitrix (`has_crm_consent`) y el acompañamiento periódico miran estos dos.
    assert all(u.consent_crm_sync_at is None and u.consent_communications_at is None for u in demos)
    # Un pendiente con correo de acudiente saldría en el panel del equipo, que reenvía correos.
    assert all(u.parental_consent_parent_email is None and u.parental_consent_token is None for u in demos)

    # Actividad repartida en las últimas semanas, no "todos activos hoy".
    dias = {(AHORA - u.updated_at).days for u in demos}
    assert len(dias) > 8 and max(dias) >= 30 and min(dias) == 0
    assert all(u.created_at < u.updated_at for u in demos)


def test_los_tests_salen_del_scoring_del_backend(db, colegio):
    _sembrar(db)
    filas = db.query(VocationalTestResult).all()
    assert len(filas) > 40
    for f in filas:
        assert f.interpretation is None  # la lectura por IA no se genera
        esperado = calculate_vocational_scores(f.test_id, f.answers)
        assert {k: v for k, v in f.scores.items() if k != "_extras"} == esperado
    # El código RIASEC que se quiso dar es el que calcula el scoring.
    u = db.query(User).filter(User.email == "demo.13@grasshopper.dev").one()
    holland = db.query(VocationalTestResult).filter_by(user_id=u.id, test_id="holland").one()
    scores = {k: v for k, v in holland.scores.items() if k in "RIASEC"}
    assert max(scores, key=scores.get) == "S"
    assert holland.self_assessment["careers"][0] == "Psicología"
    # Los menores de 16 con tests tienen el consentimiento firmado (si no, el
    # endpoint no les habría dejado hacerlos).
    for d in script.ESTUDIANTES:
        if d.tests:
            assert d.consentimiento


def test_cursos_alerta_caso_evento_y_consentimientos(db, colegio):
    _sembrar(db)
    cursos = db.query(Cohort).filter(Cohort.key.in_([k for k, _ in script.CURSOS.values()])).all()
    assert len(cursos) == 4
    asignados = db.query(StudentCohortAssignment).count()
    assert asignados == 26  # 25 demo + el estudiante de prueba de 11°
    assert db.query(CohortPsychologistAssignment).count() == 4

    alerta = db.query(ClinicalAlert).one()
    assert alerta.severity == "medium" and alerta.acknowledged_at is None
    caso = db.query(StudentCaseFollowup).one()
    assert caso.status == "in_progress" and db.query(CaseIntervention).count() == 3

    evento = db.query(SchoolEvent).filter_by(title=script.EVENTO_TITULO).one()
    assert evento.starts_at > AHORA
    assert db.query(SchoolEventRSVP).filter_by(event_id=evento.id).count() > 5

    doc = db.query(SchoolLegalDocument).one()
    firmas = db.query(SchoolLegalSignature).filter_by(document_id=doc.id).count()
    pendientes = sum(1 for d in script.ESTUDIANTES if not d.consentimiento)
    assert firmas == 25 - pendientes and pendientes > 0

    rutas = db.query(Route).count()
    assert rutas >= 2 * sum(1 for d in script.ESTUDIANTES if d.estado == "completo")


def test_idempotente(db, colegio):
    _sembrar(db)
    conteo = {m: db.query(m).count() for m in (User, VocationalTestResult, Cohort, ClinicalAlert,
                                               StudentCaseFollowup, SchoolEvent, SchoolEventRSVP,
                                               SchoolLegalSignature, StudentCohortAssignment, Route)}
    informe = _sembrar(db)
    assert all(f["accion"].startswith("ya existe") for f in informe if f["quien"].startswith("demo."))
    assert {m: db.query(m).count() for m in conteo} == conteo


def test_borrar_quita_solo_lo_suyo(db, colegio):
    _sembrar(db)
    script.borrar(db, aplicar=False)
    assert len(_demos(db)) == 25  # la simulación no borra

    script.borrar(db, aplicar=True)
    assert _demos(db) == []
    for m in (VocationalTestResult, Route, ClinicalAlert, StudentCaseFollowup, CaseIntervention,
              SchoolEventRSVP, SchoolLegalDocument, SchoolLegalSignature, StudentCohortAssignment,
              CohortPsychologistAssignment):
        assert db.query(m).count() == 0, m
    # Lo ajeno sigue: las cuentas de prueba, el otro curso y el otro evento.
    assert db.query(User).count() == 3
    assert [c.key for c in db.query(Cohort).all()] == ["11B-2026"]
    assert [e.title for e in db.query(SchoolEvent).all()] == ["Reunión de padres"]


def test_borrar_deja_lo_compartido_si_alguien_real_lo_uso(db, colegio):
    _sembrar(db)
    evento = db.query(SchoolEvent).filter_by(title=script.EVENTO_TITULO).one()
    real = db.query(User).filter_by(email=script.ADMIN).one()
    db.add(SchoolEventRSVP(event_id=evento.id, user_id=real.id, status="going"))
    db.commit()
    script.borrar(db, aplicar=True)
    assert db.query(SchoolEvent).filter_by(title=script.EVENTO_TITULO).count() == 1
    assert db.query(SchoolEventRSVP).count() == 1


def test_el_crm_de_la_agencia_no_los_lista(db, colegio):
    from app.services import crm_service

    _sembrar(db)
    emails = {u.email for u in crm_service._candidate_users_query(db).all()}
    assert not any(e.startswith("demo.") for e in emails)
    assert script.ESTUDIANTE_PRUEBA in emails  # las prueba.* sí siguen
    assert script.PATRON_EMAIL == crm_service.EMAIL_DEMO_COLEGIO


def test_clave_desde_entorno(db, colegio, monkeypatch):
    usadas = []
    monkeypatch.setenv(script.VAR_CLAVE, "clave-de-demo-larga")
    script.sembrar(db, aplicar=True, ahora=AHORA, hasher=lambda c: usadas.append(c) or "h",
                   clave_desde_entorno=True)
    assert set(usadas) == {"clave-de-demo-larga"}


def test_claves_aleatorias_distintas(db, colegio):
    usadas = []
    script.sembrar(db, aplicar=True, ahora=AHORA, hasher=lambda c: usadas.append(c) or "h")
    assert len(set(usadas)) == 25


# ---------------------------------------------------------------------------
# Segunda pasada (29-11) · decididos, licencia y nombres de carrera con tildes
# ---------------------------------------------------------------------------


def _decididos(db):
    from app.db.models import User as U

    return [db.query(U).filter(U.email == f"demo.{n}@grasshopper.dev").one() for n in script.DECIDIDOS]


def test_los_decididos_tienen_el_100_y_el_colegio_los_cuenta(db, colegio):
    from app.db.models import EnglishTestResult
    from app.data.english_test_questions import calculate_score
    from app.services import avance_service, school_panel_service

    _sembrar(db)
    decididos = _decididos(db)
    assert len(decididos) >= 3 and {u.grade for u in decididos} == {11, 12}
    for u in decididos:
        avance = avance_service.avance_de(db, u)
        assert avance.porcentaje == 100, (u.email, [p for p in avance.pasos if not p.hecho])
        # El inglés sale del calificador del backend, no de un nivel escrito a mano.
        ingles = db.query(EnglishTestResult).filter_by(user_id=u.id).one()
        assert calculate_score(ingles.answers)["cefr_level"] == ingles.cefr_level == u.english_cefr_level
        # Todo lo agregado es anterior a su última actividad, que no se movió.
        assert ingles.created_at < u.updated_at
        assert u.updated_at < AHORA - timedelta(minutes=10)

    # Los demás no se volvieron decididos de rebote.
    otros = [u for u in _demos(db) if u.email not in {x.email for x in decididos}]
    assert all(avance_service.avance_de(db, u).porcentaje < 100 for u in otros)

    school_panel_service.invalidate_cache(colegio.id)
    kpis = school_panel_service.build_dashboard_kpis(db, colegio, refresh=True)
    assert kpis.students_completado == len(script.DECIDIDOS)


def test_completa_a_los_que_ya_existian_sin_moverles_la_actividad(db, colegio):
    """Producción ya tenía la primera siembra: el paso nuevo debe completar a esos."""
    from app.db.models import EnglishTestResult
    from app.services import avance_service

    _sembrar(db)
    # Se deja a demo.20 como lo dejó la primera siembra: sin inglés ni motivadores.
    u = db.query(User).filter_by(email="demo.20@grasshopper.dev").one()
    db.query(EnglishTestResult).filter_by(user_id=u.id).delete()
    db.query(VocationalTestResult).filter_by(user_id=u.id, test_id="motivadores").delete()
    db.query(User).filter_by(id=u.id).update(
        {User.english_test_completed: False, User.english_cefr_level: None, User.updated_at: u.updated_at},
        synchronize_session=False)
    db.commit()
    db.refresh(u)
    antes = u.updated_at
    assert avance_service.avance_de(db, u).porcentaje < 100

    informe = _sembrar(db, aplicar=False)
    fila = next(f for f in informe if f["quien"] == "decidido demo.20@grasshopper.dev")
    assert fila["accion"] == "completar" and "motivadores" in fila["descripcion"] and "inglés" in fila["descripcion"]
    assert avance_service.avance_de(db, u).porcentaje < 100  # la simulación no escribe

    _sembrar(db)
    db.refresh(u)
    assert avance_service.avance_de(db, u).porcentaje == 100
    assert u.updated_at == antes

    informe = _sembrar(db)
    assert all(f["accion"] == "ya completo (100 %)" for f in informe if f["quien"].startswith("decidido"))


def test_licencia_vigente_y_coherente_en_tablero_y_configuracion(db, colegio):
    from app.db.models import License
    from app.services import school_panel_service
    from app.services.license_service import licencia_vigente

    _sembrar(db)
    lic = licencia_vigente(db, colegio.id)
    assert lic is not None and lic.notes == script.LICENCIA["notes"]
    assert lic.seats >= 26 and 360 <= (lic.expires_at - AHORA).days <= 366
    assert colegio.license_active is True and colegio.license_expires_at == lic.expires_at

    school_panel_service.invalidate_cache(colegio.id)
    kpis = school_panel_service.build_dashboard_kpis(db, colegio, refresh=True)
    assert kpis.active_license.tier == lic.tier and kpis.active_license.seats_total == lic.seats
    assert kpis.active_license.expires_at == lic.expires_at and not kpis.active_license.is_expired

    _sembrar(db)  # idempotente
    assert db.query(License).count() == 1

    script.borrar(db, aplicar=True)
    assert db.query(License).count() == 0


def test_no_duplica_si_el_colegio_ya_tiene_una_licencia_real(db, colegio):
    from app.db.models import License

    db.add(License(school_id=colegio.id, tier="enterprise", seats=500, expires_at=AHORA + timedelta(days=90)))
    db.commit()
    informe = _sembrar(db)
    assert next(f for f in informe if f["quien"] == "licencia del colegio")["accion"].startswith("no se crea")
    assert db.query(License).count() == 1
    script.borrar(db, aplicar=True)
    assert db.query(License).count() == 1  # la ajena no se toca


def test_las_carreras_del_tablero_llevan_tildes(db, colegio):
    from app.services import school_panel_service

    _sembrar(db)
    school_panel_service.invalidate_cache(colegio.id)
    kpis = school_panel_service.build_dashboard_kpis(db, colegio, refresh=True)
    etiquetas = {b.code: b.label for b in kpis.top_recommended_paths}
    assert etiquetas, "el tablero debe mostrar carreras"
    nombres = {k: n for v in script.CARRERAS.values() for k, n in v}
    for code, label in etiquetas.items():
        assert label == nombres[code]
    assert "Psicología" in etiquetas.values()
