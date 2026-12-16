"""El registro de movimientos, en palabras.

El servidor guarda códigos (`school_admin.gh_handoff`); quien lo consulta lee
"Pasó un estudiante a Mentoring". La categoría se calcula en SQL con las mismas
reglas para poder filtrar y contar sin traer la tabla.
"""
from __future__ import annotations

from typing import List

from sqlalchemy import case

from app.db.models import AuditLog

CATEGORIAS = ("cuentas", "colegios", "clinico", "comercial", "sistema", "accesos")

# En orden: gana la primera que calce, así que lo específico va arriba.
_REGLAS = (
    ("school_admin.alert_ack", "clinico"),
    ("school_admin.case_", "clinico"),
    ("school_admin.gh_handoff", "comercial"),
    ("student.program_recommended", "comercial"),
    ("clinical_", "clinico"),
    ("dossier.", "clinico"),
    ("orientation_session.", "clinico"),
    ("session_note.", "clinico"),
    ("followup_plan.", "clinico"),
    ("auth.", "accesos"),
    ("impersonation.", "accesos"),
    ("user.", "cuentas"),
    ("invitation.", "cuentas"),
    ("plan.", "cuentas"),
    ("parental_consent.", "cuentas"),
    ("consent_revoke", "cuentas"),
    ("data_deletion", "cuentas"),
    ("school_admin.", "colegios"),
    ("school.", "colegios"),
    ("license.", "colegios"),
    ("commercial.", "comercial"),
    ("crm.", "comercial"),
    ("gh_contact.", "comercial"),
    ("prospecto", "comercial"),
    ("program.", "comercial"),
)

ETIQUETAS = {
    "auth.login_super_admin": "Entró como administrador",
    "auth.login_failed": "Intento de entrada fallido",
    "auth.login_failed_archived_school": "Intento de entrada a un colegio archivado",
    "auth.forgot_password": "Pidió recuperar su contraseña",
    "impersonation.start": "Empezó a ver como otra persona",
    "impersonation.stop": "Dejó de ver como otra persona",
    "user.admin_create": "Creó una cuenta",
    "user.admin_update": "Cambió los datos de una cuenta",
    "user.admin_delete": "Dio de baja una cuenta",
    "user.suspend": "Suspendió una cuenta",
    "user.reactivate": "Reactivó una cuenta",
    "user.password_reset": "Creó una contraseña temporal",
    "user.create_school_user": "Creó una cuenta en un colegio",
    "user.deactivate": "Desactivó una cuenta",
    "user.bulk_move_school": "Movió un estudiante de colegio",
    "user.bulk_reset_journey": "Reinició el proceso de un estudiante",
    "user.bulk_merge": "Unió dos cuentas",
    "user.bulk_delete": "Dio de baja varias cuentas",
    "invitation.create": "Creó una invitación",
    "invitation.resend": "Reenvió una invitación",
    "invitation.revoke": "Anuló una invitación",
    "invitation.accept": "Aceptó una invitación",
    "invitation.accept_blocked_takeover": "Se bloqueó una invitación a una cuenta existente",
    "plan.activado": "Activó un plan",
    "plan.pagado": "Pagó un plan",
    "plan.pago_revertido": "Revirtió un pago",
    "parental_consent.admin_resend": "Reenvió la autorización al acudiente",
    "consent_revoke_desync": "Falló la revocación de una autorización",
    "data_deletion_desync": "Falló un borrado de datos personales",
    "school.create": "Creó un colegio",
    "school.update": "Cambió los datos de un colegio",
    "school.archive": "Archivó un colegio",
    "school.restore": "Restauró un colegio",
    "school.upload_logo": "Subió el logo de un colegio",
    "license.create": "Asignó una licencia",
    "license.update": "Cambió una licencia",
    "license.cancel": "Canceló una licencia",
    "school_admin.gh_handoff": "Pasó un estudiante a Mentoring",
    "school_admin.alert_ack": "Atendió una alerta",
    "school_admin.case_create": "Abrió un caso",
    "school_admin.case_update": "Actualizó un caso",
    "school_admin.cohort_update": "Cambió un grupo",
    "school_admin.cohort_archive": "Archivó un grupo",
    "school_admin.cohort_assign_psy": "Asignó quién acompaña a un grupo",
    "school_admin.cohort_unassign_psy": "Quitó a quien acompañaba a un grupo",
    "school_admin.bulk_invite": "Invitó a varios estudiantes",
    "school_admin.bulk_inactivate": "Desactivó varios estudiantes",
    "school_admin.bulk_reassign_cohort": "Cambió estudiantes de grupo",
    "school_admin.parents_invite": "Invitó a los acudientes de un estudiante",
    "school_admin.mass_message_send": "Envió un mensaje del colegio",
    "school_admin.student_reminder": "Envió un recordatorio a estudiantes",
    "school_admin.event_create": "Creó un evento",
    "school_admin.event_update": "Cambió un evento",
    "school_admin.event_archive": "Archivó un evento",
    "school_admin.report_executive": "Generó el reporte ejecutivo",
    "school_admin.report_roi": "Generó el reporte de resultados",
    "school_admin.report_download": "Descargó un reporte del colegio",
    "school_admin.branding_update": "Cambió la configuración del colegio",
    "school_admin.admin_note_create": "Escribió una nota de un estudiante",
    "school_admin.admin_note_update": "Cambió una nota de un estudiante",
    "school_admin.admin_note_delete": "Borró una nota de un estudiante",
    "school_admin.custom_field_create": "Creó un campo del colegio",
    "school_admin.custom_field_update": "Cambió un campo del colegio",
    "school_admin.legal_doc_create": "Publicó un documento legal",
    "clinical_analysis.generated": "Generó un análisis clínico",
    "clinical_pdf.generated": "Generó un informe clínico",
    "dossier.note_created": "Escribió una nota del expediente",
    "dossier.note_updated": "Cambió una nota del expediente",
    "dossier.note_deleted": "Borró una nota del expediente",
    "followup_plan.update": "Guardó el plan de seguimiento",
    "orientation_session.created": "Agendó una sesión",
    "orientation_session.update": "Actualizó una sesión",
    "orientation_session.delete": "Borró una sesión",
    "session_note.created": "Escribió una nota de sesión",
    "gh_contact.requested": "Pidió que lo contactaran",
    "gh_contact.status_changed": "Cambió el estado de una solicitud",
    "commercial.lead_assign": "Asignó un contacto",
    "commercial.lead_handoff": "Entregó un contacto a otra persona",
    "commercial.lead_tags_set": "Cambió las etiquetas de un contacto",
    "commercial.comment_create": "Escribió una nota comercial",
    "commercial.task_create": "Creó una tarea",
    "commercial.task_update": "Cambió una tarea",
    "commercial.task_delete": "Borró una tarea",
    "commercial.stage_create": "Creó una etapa comercial",
    "commercial.stage_update": "Cambió una etapa comercial",
    "commercial.stage_delete": "Borró una etapa comercial",
    "commercial.stage_reorder": "Reordenó las etapas comerciales",
    "commercial.tag_create": "Creó una etiqueta",
    "commercial.tag_delete": "Borró una etiqueta",
    "commercial.auto_assign_rule_create": "Creó una regla de asignación",
    "crm.pipeline_status_change": "Movió un contacto de etapa",
    "prospecto.estado": "Cambió el estado de un prospecto",
    "prospectos.consultados": "Consultó los prospectos",
    "prospectos.exportados": "Exportó los prospectos",
    "program.create": "Creó un programa",
    "program.update": "Cambió un programa",
    "program.delete": "Retiró un programa",
    "program.import": "Importó programas",
    "program.upload_image": "Subió la imagen de un programa",
    "program.upload_logo": "Subió el logo de una institución",
    "student.program_recommended": "Recomendó un programa a un estudiante",
    "feature_flag.create": "Creó una función",
    "feature_flag.update": "Cambió una función",
    "feature_flag.toggle": "Prendió o apagó una función",
    "feature_flag.delete": "Borró una función",
    "ai_prompt.create": "Creó una versión de instrucciones de la IA",
    "ai_prompt.activate": "Activó una versión de instrucciones de la IA",
    "integration_config.update": "Cambió una integración",
    "backup.export_created": "Creó una exportación",
    "backup.export_downloaded": "Descargó una exportación",
    "bitrix.manual_sync": "Sincronizó con Bitrix",
    "bitrix.inbound_received": "Llegó un cambio desde Bitrix",
    "inbound_status": "Bitrix actualizó un contacto",
    "skip_dedup": "No se envió a Bitrix: ya existía",
    "skip_no_consent": "No se envió a Bitrix: falta la autorización",
    "webhook.signature_invalid": "Se rechazó un aviso externo con firma inválida",
    "webhook.application_token_invalid": "Se rechazó un aviso externo sin permiso",
    "webhook.replay_blocked": "Se bloqueó un aviso externo repetido",
}


def etiqueta(accion: str) -> str:
    # Una acción nueva sin frase no muestra su código: se ve en `action`.
    return ETIQUETAS.get(accion, "Otro movimiento")


def categoria(accion: str) -> str:
    return next((c for prefijo, c in _REGLAS if accion.startswith(prefijo)), "sistema")


def categoria_sql():
    return case(
        *[(AuditLog.action.startswith(p, autoescape=True), c) for p, c in _REGLAS], else_="sistema"
    )


def acciones_que_dicen(texto: str) -> List[str]:
    t = texto.strip().lower()
    return [a for a, frase in ETIQUETAS.items() if t in frase.lower()]
