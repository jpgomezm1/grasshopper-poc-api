"""Los errores del flujo de autenticación salen en español · auditoría UI/UX 2026-11-29.

El front muestra el `detail` tal cual: el login decía "Incorrect email or
password". La excepción deliberada es "Email already registered" en el registro,
que el front reconoce por el texto (ver el comentario en `auth.py`).
"""
from __future__ import annotations

from datetime import datetime, timedelta

from fastapi.testclient import TestClient

from tests.test_bot_gratuito_b4 import app_db  # noqa: F401
from tests.test_planes_d1 import _usuario


def test_login_con_correo_inexistente(app_db):
    app, _ = app_db
    r = TestClient(app).post(
        "/api/v1/auth/login", json={"email": "nadie@mensajes.dev", "password": "Algo12345"}
    )
    assert r.status_code == 401
    assert r.json()["detail"] == "Correo o contraseña incorrectos."


def test_login_con_contrasena_mala(app_db):
    app, Sesion = app_db
    s = Sesion()
    _usuario(s, "mala@mensajes.dev")
    s.close()
    r = TestClient(app).post(
        "/api/v1/auth/login", json={"email": "mala@mensajes.dev", "password": "otra-cosa"}
    )
    assert r.status_code == 401
    assert r.json()["detail"] == "Correo o contraseña incorrectos."


def test_cuenta_desactivada(app_db):
    app, Sesion = app_db
    s = Sesion()
    u = _usuario(s, "off@mensajes.dev")
    u.is_active = False
    s.commit()
    s.close()
    r = TestClient(app).post(
        "/api/v1/auth/login", json={"email": "off@mensajes.dev", "password": "testpass123"}
    )
    assert r.status_code == 403
    assert r.json()["detail"].startswith("Tu cuenta está desactivada.")


def test_token_de_sesion_invalido(app_db):
    app, _ = app_db
    r = TestClient(app).get("/api/v1/auth/me", headers={"Authorization": "Bearer no-es-un-jwt"})
    assert r.status_code == 401
    assert r.json()["detail"] == "Tu sesión venció. Vuelve a iniciar sesión."


def test_enlace_de_recuperacion_inexistente(app_db):
    app, _ = app_db
    r = TestClient(app).post(
        "/api/v1/auth/reset-password", json={"token": "no-existe", "new_password": "Nueva12345"}
    )
    assert r.status_code == 400
    assert r.json()["detail"] == "Este enlace ya no sirve: venció o ya se usó. Pide uno nuevo."


def test_enlace_de_recuperacion_vencido(app_db):
    app, Sesion = app_db
    s = Sesion()
    u = _usuario(s, "vencido@mensajes.dev")
    u.password_reset_token = "tok-vencido"
    u.password_reset_expires = datetime.utcnow() - timedelta(hours=1)
    s.commit()
    s.close()
    r = TestClient(app).post(
        "/api/v1/auth/reset-password", json={"token": "tok-vencido", "new_password": "Nueva12345"}
    )
    assert r.status_code == 400
    assert r.json()["detail"] == "Este enlace ya venció. Pide uno nuevo."


def test_demasiados_intentos_de_login_se_explica_en_espanol(app_db):
    app, _ = app_db
    c = TestClient(app)
    respuestas = [
        c.post("/api/v1/auth/login", json={"email": "x@mensajes.dev", "password": "Algo12345"})
        for _ in range(8)
    ]
    bloqueada = next(r for r in respuestas if r.status_code == 429)
    cuerpo = bloqueada.json()
    assert cuerpo["error"] == "rate_limit_exceeded"  # el campo para máquinas no cambia
    assert cuerpo["detail"].startswith("Hiciste demasiados intentos seguidos. Espera ")
