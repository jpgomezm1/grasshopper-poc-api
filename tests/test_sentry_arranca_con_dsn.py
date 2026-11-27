"""La API arranca con Sentry activo · el deploy v113 (2026-11-27) no arrancó por esto.

`requirements.txt` pedía `sentry-sdk>=1.40.0` y el build instaló la 3.0.1, que ya
no acepta `send_default_pii`: `TypeError: Unknown option 'send_default_pii'` en
`init_sentry()` y la API caída (H10) hasta el rollback a v112.

Ninguna prueba lo vio porque en local no hay `SENTRY_DSN_BACKEND` y `init_sentry`
sale antes de llamar al SDK. Esta prueba le pone un DSN falso para pasar por el
camino real de producción. Con sentry-sdk 3.0.1 falla con el mismo error.

Las versiones exactas quedaron fijas en `constraints.txt`.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.core import sentry_init


@pytest.fixture
def con_dsn(monkeypatch):
    ajustes = SimpleNamespace(
        # DSN con formato válido pero que no apunta a nada real: sin envíos.
        sentry_dsn_backend="https://abc123@o0.ingest.sentry.io/0",
        sentry_environment="test",
        sentry_release="test",
        app_version="test",
        sentry_traces_sample_rate=0.0,
    )
    monkeypatch.setattr(sentry_init, "get_settings", lambda: ajustes)
    yield
    import sentry_sdk

    sentry_sdk.init(dsn=None)  # deja el SDK apagado para el resto de la suite


def test_init_sentry_con_dsn_no_revienta(con_dsn):
    assert sentry_init.init_sentry() is True


def test_requirements_carga_las_versiones_fijas():
    from pathlib import Path

    raiz = Path(__file__).resolve().parents[1]
    req = (raiz / "requirements.txt").read_text(encoding="utf-8")
    assert "-c constraints.txt" in req
    fijas = (raiz / "constraints.txt").read_text(encoding="utf-8")
    assert "sentry-sdk==2." in fijas
