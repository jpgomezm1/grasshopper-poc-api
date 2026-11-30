"""S5-31 · la revisión diaria de los enlaces del catálogo.

Se le dijo a Verónica que el catálogo se actualiza de forma escalonada y no
existía. Protege que:

  1. Solo un 404/410 o una redirección a la portada cuenten como caída; un 403,
     un 500 o un timeout no (muchos sitios bloquean a quien no es navegador).
  2. Con 2 caídas seguidas quede "posiblemente cerrado", y una respuesta buena
     reinicie el contador. Nunca se desactiva nada solo.
  3. La tanda tome primero lo nunca revisado y luego lo más viejo, y no escriba
     sin `--aplicar`.
  4. Lo posiblemente cerrado no le llegue al estudiante (búsqueda y recomendador).
  5. El panel muestre la revisión por ficha, el resumen global y el filtro.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace as NS

import pytest

from app.services import revision_de_enlaces as rev


@pytest.mark.parametrize(
    "codigo, final, esperado",
    [
        (200, "https://u.edu/programas/fisica", rev.VIVO),
        (404, None, rev.CAIDO),
        (410, None, rev.CAIDO),
        (200, "https://u.edu/", rev.PORTADA),
        (200, "https://u.edu/en", rev.PORTADA),
        (403, None, rev.SIN_RESPUESTA),
        (500, None, rev.SIN_RESPUESTA),
        (None, None, rev.SIN_RESPUESTA),
    ],
)
def test_clasificar(codigo, final, esperado):
    assert rev.clasificar(codigo, "https://u.edu/programas/fisica", final) == esperado


def test_la_portada_pedida_no_es_caida():
    assert rev.clasificar(200, "https://u.edu/", "https://u.edu/") == rev.VIVO


def test_dos_caidas_seguidas_y_una_buena_reinicia():
    f = NS(enlace_caidas_seguidas=None)
    rev.registrar(f, rev.CAIDO, 404)
    assert not rev.posiblemente_cerrado(f.enlace_caidas_seguidas)
    rev.registrar(f, rev.SIN_RESPUESTA, None)     # no sabemos nada: no mueve
    assert f.enlace_caidas_seguidas == 1
    rev.registrar(f, rev.PORTADA, 200)
    assert rev.posiblemente_cerrado(f.enlace_caidas_seguidas)
    rev.registrar(f, rev.VIVO, 200)
    assert f.enlace_caidas_seguidas == 0


class _Resp:
    def __init__(self, codigo, url):
        self.status_code, self.url = codigo, url


class _Cliente:
    """Frontera HTTP falsa: el código real de `revisar` corre igual."""

    def __init__(self, respuestas):
        self.respuestas, self.pedidas = respuestas, []

    def head(self, url, follow_redirects=True):
        self.pedidas.append(("HEAD", url))
        codigo = self.respuestas.get(url, 200)
        if isinstance(codigo, Exception):
            raise codigo
        return _Resp(codigo, url)

    def get(self, url, follow_redirects=True):
        self.pedidas.append(("GET", url))
        return _Resp(200, url)


def test_si_el_sitio_no_acepta_head_se_pide_con_get():
    c = _Cliente({"https://u.edu/x": 405})
    assert rev.revisar("https://u.edu/x", c) == (rev.VIVO, 200)
    assert c.pedidas == [("HEAD", "https://u.edu/x"), ("GET", "https://u.edu/x")]


def test_un_timeout_no_rompe():
    c = _Cliente({"https://u.edu/x": TimeoutError()})
    assert rev.revisar("https://u.edu/x", c) == (rev.SIN_RESPUESTA, None)


# ---------------------------------------------------------------------------
# Con base de datos
# ---------------------------------------------------------------------------

from tests.test_stale_recommendation_cache import db_session  # noqa: E402,F401


def _pi(db, nombre, revisado=None, caidas=None, program_id=None):
    from app.db.models import ProgramaInvestigado
    p = ProgramaInvestigado(
        institucion="U", nombre=nombre, nivel="pregrado", activo=True,
        url_fuente=f"https://u.edu/{nombre}", dominio="u.edu",
        enlace_revisado_en=revisado, enlace_caidas_seguidas=caidas, program_id=program_id,
    )
    db.add(p)
    db.commit()
    return p


def test_la_tanda_toma_primero_lo_nunca_revisado(db_session):
    from scripts.revisar_enlaces_catalogo import tanda
    hoy = datetime.utcnow()
    _pi(db_session, "reciente", revisado=hoy)
    _pi(db_session, "vieja", revisado=hoy - timedelta(days=200))
    _pi(db_session, "nunca")
    assert [f.nombre for f in tanda(db_session, 2)] == ["nunca", "vieja"]


def test_cada_seis_meses_y_la_caida_se_confirma_a_la_semana(db_session):
    """JP, 30-11: cada programa cada 6 meses; uno caído se re-revisa a la semana."""
    from scripts.revisar_enlaces_catalogo import tanda
    hoy = datetime.utcnow()
    _pi(db_session, "bien_hace_3_meses", revisado=hoy - timedelta(days=90), caidas=0)
    _pi(db_session, "bien_hace_7_meses", revisado=hoy - timedelta(days=210), caidas=0)
    _pi(db_session, "caido_hace_2_dias", revisado=hoy - timedelta(days=2), caidas=1)
    _pi(db_session, "caido_hace_8_dias", revisado=hoy - timedelta(days=8), caidas=1)
    _pi(db_session, "nunca")
    assert [f.nombre for f in tanda(db_session, 10)] == [
        "caido_hace_8_dias", "nunca", "bien_hace_7_meses",
    ]


def test_correr_aplica_y_cuenta(db_session):
    from scripts.revisar_enlaces_catalogo import correr
    p = _pi(db_session, "cerrado", caidas=1)
    _pi(db_session, "abierto")
    c = _Cliente({"https://u.edu/cerrado": 404})
    conteo = correr(db_session, c, 10, aplicar=True, dormir=lambda s: None)
    db_session.refresh(p)
    assert p.enlace_estado == rev.CAIDO and p.enlace_caidas_seguidas == 2
    assert p.activo is True  # nunca se desactiva solo
    assert conteo["posiblemente_cerrado"] == 1 and conteo[rev.VIVO] == 1


def test_sin_aplicar_no_escribe(db_session):
    from scripts.revisar_enlaces_catalogo import correr
    p = _pi(db_session, "x")
    correr(db_session, _Cliente({}), 10, aplicar=False, dormir=lambda s: None)
    db_session.refresh(p)
    assert p.enlace_revisado_en is None


def test_la_busqueda_excluye_lo_posiblemente_cerrado():
    from app.services.busqueda_programas import Filtros, _where
    sql, _ = _where(Filtros())
    assert f"COALESCE(pi.enlace_caidas_seguidas, 0) < {rev.CAIDAS_PARA_CERRADO}" in sql


# ---------------------------------------------------------------------------
# El panel
# ---------------------------------------------------------------------------

from fastapi.testclient import TestClient  # noqa: E402

from tests.test_programs_list_nullable_b042 import _login, _user, app_with_db  # noqa: E402,F401


def test_el_panel_muestra_la_revision(app_with_db):
    from app.db.models import Program, UserRole

    app, SessionLocal = app_with_db
    db = SessionLocal()
    ficha = Program(program_id="f1", name="Uni", slug="uni", country="USA", institution="Uni",
                    type="pregrado", currency="USD", alliance_type="estandar", active=True)
    otra = Program(program_id="f2", name="Otra", slug="otra", country="USA", institution="Otra",
                   type="pregrado", currency="USD", alliance_type="estandar", active=True)
    db.add_all([ficha, otra])
    db.commit()
    hoy = datetime(2026, 11, 28, 6, 0)
    _pi(db, "a", revisado=hoy, caidas=2, program_id=ficha.id)
    _pi(db, "b", revisado=hoy, caidas=0, program_id=ficha.id)
    _pi(db, "c", program_id=ficha.id)
    _pi(db, "d", program_id=otra.id)
    db.close()

    email = _user(SessionLocal, "sa@x.com", UserRole.SUPER_ADMIN)
    c = TestClient(app)
    h = {"Authorization": f"Bearer {_login(c, email)}"}

    items = {i["name"]: i for i in c.get("/api/v1/programs", headers=h).json()["items"]}
    assert items["Uni"]["revision"] == {
        "total": 3, "revisados": 2, "ultima": hoy.isoformat() + "Z", "posiblemente_cerrados": 1,
    }

    solo = c.get("/api/v1/programs?enlaces_caidos=true", headers=h).json()["items"]
    assert [i["name"] for i in solo] == ["Uni"]

    resumen = c.get("/api/v1/programs/facetas", headers=h).json()["revision"]
    # Con "Z": la API entrega toda fecha-hora en UTC explícito (app/core/json_utc.py).
    assert resumen == {"total": 4, "revisados": 2, "ultima": hoy.isoformat() + "Z", "posiblemente_cerrados": 1}
