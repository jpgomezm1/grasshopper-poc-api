"""Todos los correos salen de una sola plantilla y con la marca (2026-12-16)."""
import pathlib
import re
from types import SimpleNamespace as N

from app.services import brand, plantilla_correo

RAIZ = pathlib.Path(__file__).resolve().parents[1]


def test_la_plantilla_lleva_la_marca_y_escapa_lo_que_escribe_la_gente():
    html = plantilla_correo.armar(
        titulo="Hola <x>", parrafos=["Uno"], datos=[("Correo", "<b>a</b>"), ("Vacío", None)],
        titulo_lista="Por qué:", lista=["<i>z</i>"], boton="Ir", enlace='https://x.co/?a="b"', mostrar_enlace=True,
        resumen="<s>",
    )
    for parte in ("MENTORING", "by grasshopper", brand.INDIGO, brand.MAGENTA, "Si el botón no abre"):
        assert parte in html
    for crudo in ("<x>", "<b>a", "<i>z", "<s>", '"b"', "Vacío", "<img"):
        assert crudo not in html


def test_ningun_correo_arma_su_propio_html():
    """Quien manda un correo pasa por `plantilla_correo` · así no vuelve a salir uno sin marca."""
    sin_plantilla = []
    for carpeta in ("app", "scripts"):
        for f in (RAIZ / carpeta).rglob("*.py"):
            codigo = f.read_text(encoding="utf-8")
            if f.name == "email_service.py" or not re.search(r"\b(send_email|send_html)\(", codigo):
                continue
            if "plantilla_correo" not in codigo and f.name != "correos_equipo.py":
                sin_plantilla.append(f.name)
    assert sin_plantilla == []


def test_la_autorizacion_del_acudiente_llega_con_marca_y_boton(monkeypatch):
    from app.services import email_service, parental_consent_service as pcs

    enviado = {}
    monkeypatch.setattr(
        email_service, "send_email",
        lambda **k: enviado.update(k) or email_service.EmailSendResult(provider="stub", delivered=False),
    )
    estudiante = N(id="1", name='Sara "<b>x</b>"')
    pcs.request_consent(N(commit=lambda: None), estudiante, "mama@familia.dev")
    html = enviado["html_body"]
    assert "MENTORING" in html and "Revisar y firmar" in html and "<b>x" not in html
    assert f"/consentimiento-parental/{estudiante.parental_consent_token}" in html
