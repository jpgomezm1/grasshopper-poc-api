"""Transactional email service · Sprint 7 · D-016 · extended Sprint 11.5 (QA-AUD-001).

Public API:
    send_report_email(to, student_name, report_pdf_bytes, school_name=None) -> EmailSendResult
    send_email(to, subject, html_body, text_body=None) -> EmailSendResult     · plain HTML, no attachment

Backend resolution at runtime (mirrors storage_service.py · D-010):
    if RESEND_API_KEY is set       → Resend backend
    else                           → Stub backend (logs · marks NOT delivered)

PII guard:
    - NEVER log the body or attachment bytes.
    - Email addresses are masked in logs (`a***@domain.tld`).
    - Stub does NOT persist the PDF anywhere new (it's already in storage).
"""
from __future__ import annotations

import base64
import logging
from dataclasses import dataclass
from typing import Optional, Protocol

logger = logging.getLogger(__name__)


# -----------------------------------------------------------------------------
# Public types
# -----------------------------------------------------------------------------


@dataclass(frozen=True)
class EmailSendResult:
    """Result of an email send attempt."""

    provider: str          # "resend" · "stub" · ...
    delivered: bool        # True only if provider accepted the message
    message_id: Optional[str] = None
    reason: Optional[str] = None  # error or "no_provider_configured"


# -----------------------------------------------------------------------------
# Backend protocol
# -----------------------------------------------------------------------------


class EmailBackend(Protocol):
    name: str

    def send_with_attachment(
        self,
        *,
        to: str,
        subject: str,
        html: str,
        attachment_bytes: bytes,
        attachment_filename: str,
        attachment_mime: str = "application/pdf",
    ) -> EmailSendResult: ...

    def send_html(
        self,
        *,
        to: str,
        subject: str,
        html: str,
        text: Optional[str] = None,
    ) -> EmailSendResult: ...


# -----------------------------------------------------------------------------
# PII helpers
# -----------------------------------------------------------------------------


def _mask_email(email: str) -> str:
    """Mask local part for logs · 'ana.lopez@x.com' → 'a***@x.com'."""
    if not email or "@" not in email:
        return "***"
    local, _, domain = email.partition("@")
    if not local:
        return f"***@{domain}"
    return f"{local[0]}***@{domain}"


# -----------------------------------------------------------------------------
# Stub backend (default when RESEND_API_KEY is missing)
# -----------------------------------------------------------------------------


class _StubBackend:
    name = "stub"

    def send_with_attachment(
        self,
        *,
        to: str,
        subject: str,
        html: str,
        attachment_bytes: bytes,
        attachment_filename: str,
        attachment_mime: str = "application/pdf",
    ) -> EmailSendResult:
        logger.info(
            "email_stub to=%s subject=%r bytes=%d filename=%s reason=no_provider_configured",
            _mask_email(to),
            subject,
            len(attachment_bytes or b""),
            attachment_filename,
        )
        return EmailSendResult(
            provider="stub",
            delivered=False,
            message_id=None,
            reason="no_provider_configured",
        )

    def send_html(
        self,
        *,
        to: str,
        subject: str,
        html: str,
        text: Optional[str] = None,
    ) -> EmailSendResult:
        logger.info(
            "email_stub_html to=%s subject=%r html_len=%d text_len=%d reason=no_provider_configured",
            _mask_email(to),
            subject,
            len(html or ""),
            len(text or ""),
        )
        return EmailSendResult(
            provider="stub",
            delivered=False,
            message_id=None,
            reason="no_provider_configured",
        )


# -----------------------------------------------------------------------------
# Resend backend (lazy-imported)
# -----------------------------------------------------------------------------


class _ResendBackend:
    name = "resend"

    def __init__(self, api_key: str, from_email: str) -> None:
        try:
            import resend  # type: ignore
        except ImportError as exc:  # pragma: no cover · S12
            raise RuntimeError(
                "resend SDK not installed · `pip install resend`"
            ) from exc

        resend.api_key = api_key
        self._resend = resend
        self._from = from_email

    def send_with_attachment(
        self,
        *,
        to: str,
        subject: str,
        html: str,
        attachment_bytes: bytes,
        attachment_filename: str,
        attachment_mime: str = "application/pdf",
    ) -> EmailSendResult:
        try:
            params = {
                "from": self._from,
                "to": [to],
                "subject": subject,
                "html": html,
                "attachments": [
                    {
                        "filename": attachment_filename,
                        "content": base64.b64encode(attachment_bytes).decode("ascii"),
                        "content_type": attachment_mime,
                    }
                ],
            }
            res = self._resend.Emails.send(params)  # type: ignore[attr-defined]
        except Exception as exc:  # pragma: no cover · S12 live
            logger.warning(
                "resend send failed to=%s err=%s",
                _mask_email(to),
                exc,
            )
            return EmailSendResult(
                provider="resend",
                delivered=False,
                message_id=None,
                reason=str(exc)[:120],
            )

        message_id = None
        if isinstance(res, dict):
            message_id = res.get("id")
        logger.info(
            "resend send ok to=%s message_id=%s",
            _mask_email(to),
            message_id,
        )
        return EmailSendResult(
            provider="resend",
            delivered=True,
            message_id=message_id,
            reason=None,
        )

    def send_html(
        self,
        *,
        to: str,
        subject: str,
        html: str,
        text: Optional[str] = None,
    ) -> EmailSendResult:
        try:
            params: dict = {
                "from": self._from,
                "to": [to],
                "subject": subject,
                "html": html,
            }
            if text:
                params["text"] = text
            res = self._resend.Emails.send(params)  # type: ignore[attr-defined]
        except Exception as exc:  # pragma: no cover · S12 live
            logger.warning(
                "resend send_html failed to=%s err=%s",
                _mask_email(to),
                exc,
            )
            return EmailSendResult(
                provider="resend",
                delivered=False,
                message_id=None,
                reason=str(exc)[:120],
            )

        message_id = None
        if isinstance(res, dict):
            message_id = res.get("id")
        logger.info(
            "resend send_html ok to=%s message_id=%s",
            _mask_email(to),
            message_id,
        )
        return EmailSendResult(
            provider="resend",
            delivered=True,
            message_id=message_id,
            reason=None,
        )


# -----------------------------------------------------------------------------
# Backend resolution
# -----------------------------------------------------------------------------


_backend: EmailBackend | None = None


# Dominio verificado en Resend (2026-11-27). Ver la nota en `config.email_from`.
REMITENTE_VERIFICADO = "Mentoring <notifications@updates.stayirrelevant.com>"


def remitente(settings) -> str:
    """EMAIL_FROM → RESEND_FROM_EMAIL → el remitente verificado · nunca uno sin verificar."""
    for valor in (getattr(settings, "email_from", ""), getattr(settings, "resend_from_email", "")):
        if (valor or "").strip():
            return valor.strip()
    return REMITENTE_VERIFICADO


def _build_backend() -> EmailBackend:
    """Resolve which backend to use based on env."""
    from app.config import get_settings

    settings = get_settings()
    api_key = (settings.resend_api_key or "").strip()
    from_email = remitente(settings)

    if not api_key:
        return _StubBackend()
    try:
        return _ResendBackend(api_key=api_key, from_email=from_email)
    except RuntimeError as exc:  # SDK missing
        logger.warning("resend SDK missing · falling back to stub: %s", exc)
        return _StubBackend()


def get_backend() -> EmailBackend:
    global _backend
    if _backend is None:
        _backend = _build_backend()
    return _backend


def reset_backend_for_tests() -> None:
    global _backend
    _backend = None


# -----------------------------------------------------------------------------
# Email body template (inline · co-branded)
# -----------------------------------------------------------------------------


def _build_html_body(student_name: str, school_name: Optional[str]) -> str:
    co_brand = ""
    if school_name:
        co_brand = (
            f'<p style="color:#6B675E;font-size:12px;margin:0 0 8px 0;">'
            f"Reporte preparado para {school_name}</p>"
        )
    return f"""
<!DOCTYPE html>
<html lang="es">
<head><meta charset="utf-8"/></head>
<body style="font-family:Lato,Segoe UI,Helvetica,Arial,sans-serif;background:#F9F5E9;padding:32px;color:#1D1D1B;">
  <div style="max-width:560px;margin:0 auto;background:#fff;border:1px solid #E2DDD0;border-radius:12px;padding:32px;">
    <p style="margin:0 0 4px 0;font-size:22px;font-weight:700;letter-spacing:-0.02em;color:#EE7238;">Mentoring</p>
    <p style="margin:0 0 24px 0;font-size:12px;color:#6B675E;">Conecta con tu propósito, trasciende con tu talento</p>
    {co_brand}
    <h1 style="font-size:22px;margin:0 0 12px 0;color:#1D1D1B;font-weight:700;letter-spacing:-0.01em;">
      Tu reporte de orientación profesional
    </h1>
    <p style="font-size:15px;line-height:1.6;margin:0 0 16px 0;">
      Hola {student_name},
    </p>
    <p style="font-size:15px;line-height:1.6;margin:0 0 16px 0;">
      Te enviamos adjunto tu reporte personalizado de Mentoring. Es un punto
      de partida para conversar con tu familia
      {"y con tu equipo de orientación en " + school_name if school_name else ""}
      sobre los siguientes pasos en tu camino académico.
    </p>
    <p style="font-size:15px;line-height:1.6;margin:0 0 16px 0;">
      Cuando tengas dudas o nueva información, vuelve a la plataforma y
      regenera tu análisis · siempre tendremos una versión actualizada para ti.
    </p>
    <p style="font-size:13px;color:#6B675E;margin:24px 0 0 0;">
      — El equipo de Mentoring
    </p>
  </div>
  <p style="text-align:center;font-size:11px;color:#6B675E;margin:16px 0 0 0;">
    Documento confidencial · uso personal y familiar
  </p>
</body>
</html>
""".strip()


# -----------------------------------------------------------------------------
# Public surface
# -----------------------------------------------------------------------------


def send_report_email(
    *,
    to: str,
    student_name: str,
    report_pdf_bytes: bytes,
    school_name: Optional[str] = None,
    filename: str = "reporte-mentoring.pdf",
) -> EmailSendResult:
    """Send the PDF report to the recipient.

    Returns EmailSendResult with the provider used and outcome.
    """
    if not to or "@" not in to:
        return EmailSendResult(
            provider="stub",
            delivered=False,
            reason="invalid_recipient",
        )

    if not report_pdf_bytes:
        return EmailSendResult(
            provider="stub",
            delivered=False,
            reason="empty_pdf",
        )

    subject = "Tu reporte de orientación profesional · Mentoring"
    html = _build_html_body(student_name=student_name, school_name=school_name)

    return get_backend().send_with_attachment(
        to=to,
        subject=subject,
        html=html,
        attachment_bytes=report_pdf_bytes,
        attachment_filename=filename,
        attachment_mime="application/pdf",
    )


def send_email(
    *,
    to: str,
    subject: str,
    html_body: str,
    text_body: Optional[str] = None,
) -> EmailSendResult:
    """Send a plain transactional HTML email (no attachments).

    Used by flows that need a generic email helper · invitations (S9 · QA-AUD-001),
    forgot-password (post-S12), notify_failure (Bitrix S10).

    Returns EmailSendResult with the provider used and outcome. Falls back to
    stub backend when RESEND_API_KEY is not configured (`delivered=False`,
    `reason="no_provider_configured"`).
    """
    if not to or "@" not in to:
        return EmailSendResult(
            provider="stub",
            delivered=False,
            reason="invalid_recipient",
        )

    if not subject or not html_body:
        return EmailSendResult(
            provider="stub",
            delivered=False,
            reason="empty_subject_or_body",
        )

    return get_backend().send_html(
        to=to,
        subject=subject,
        html=html_body,
        text=text_body,
    )


# Re-export for tests / introspection
mask_email = _mask_email
