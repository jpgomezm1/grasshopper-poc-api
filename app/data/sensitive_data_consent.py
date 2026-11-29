"""Texto de la autorización para datos sensibles · SB-02 (2026-11-28).

Separada de la autorización general del registro a propósito. La Ley 1581/2012
(art. 6) y el Decreto 1377/2013 (art. 6) piden, para datos sensibles:

  · autorización EXPLÍCITA (una casilla sin marcar, no un "al continuar aceptas");
  · informar que responder es FACULTATIVO;
  · informar cuáles datos son sensibles y para qué se usan.

Y para menores (Decreto 1377, art. 12) la da su representante legal. Por eso el
mismo texto aparece en dos sitios: Preferencias (la persona misma) y la página de
firma del acudiente.

⚠️ BORRADOR DE TRABAJO, igual que el aviso pre-test y el consentimiento parental:
falta que lo revise la agencia junto con la política (SB-01, bloqueada por sus
datos legales). Cuando cambie el contenido, subir `SENSITIVE_CONSENT_VERSION`:
quedará registrado qué versión aceptó cada quien y el estado lo marcará como
"aceptó una versión anterior".
"""

SENSITIVE_CONSENT_VERSION = "v1-draft"

SENSITIVE_CONSENT_TITLE = "Autorización para datos sensibles"

# Cada punto responde una pregunta que hace un comité de datos: qué, para qué,
# quién lo ve, con quién se procesa, si es obligatorio y cómo se retira.
SENSITIVE_CONSENT_POINTS = (
    "Qué datos son: las notas que tu psicóloga o asesora escribe sobre tu "
    "proceso (tu ficha), lo que cuentas sobre cómo te sientes y la lectura "
    "clínica que hacen de tus tests, tus respuestas y tu bitácora.",
    "Para qué: para acompañarte mejor en tu orientación y para que una persona "
    "de orientación pueda notar a tiempo si necesitas apoyo.",
    # El administrador del colegio ve las alertas de riesgo (school_admin
    # /clinical-alerts): decirlo aquí es parte de que la autorización sea informada.
    "Quién los ve: la psicóloga de tu colegio o tu asesora de la agencia y el "
    "equipo que administra la plataforma; si aparece una señal de riesgo, "
    "también quien coordina el bienestar en tu colegio, para cuidarte. Nunca "
    "tus compañeros ni tu familia.",
    "Con quién se procesan: la lectura clínica se prepara con un proveedor de "
    "inteligencia artificial (Anthropic, con servidores en Estados Unidos) que "
    "los procesa por cuenta nuestra, solo para preparar esa lectura.",
    "Es voluntario: no tienes que autorizarlo. Si no lo haces, puedes seguir "
    "usando todo lo demás —tus tests, tus resultados, tus rutas y Hopper—; "
    "simplemente no se llena tu ficha ni se hace la lectura clínica.",
    "Puedes retirarlo cuando quieras desde Preferencias, sin dar motivos.",
)

SENSITIVE_CONSENT_FOOTER = (
    "Esto complementa la política de privacidad de Mentoring, donde están tus "
    "derechos y cómo ejercerlos (Ley 1581 de 2012)."
)

# Lo que se muestra junto a la casilla. Va en primera persona porque es la
# declaración que se registra.
SENSITIVE_CONSENT_CHECKBOX = (
    "Autorizo de forma expresa el tratamiento de mis datos sensibles para lo "
    "que se describe arriba."
)
SENSITIVE_CONSENT_CHECKBOX_PARENT = (
    "Además, autorizo de forma expresa el tratamiento de los datos sensibles "
    "del/la estudiante para lo que se describe arriba. Es opcional."
)


def as_payload() -> dict:
    """El texto tal cual lo pintan el front y la página del acudiente.

    Una sola fuente: si el front tuviera su propia copia, la versión registrada
    en la base podría no corresponder a lo que la persona leyó.
    """
    return {
        "version": SENSITIVE_CONSENT_VERSION,
        "title": SENSITIVE_CONSENT_TITLE,
        "points": list(SENSITIVE_CONSENT_POINTS),
        "footer": SENSITIVE_CONSENT_FOOTER,
        "checkbox": SENSITIVE_CONSENT_CHECKBOX,
        "checkbox_parent": SENSITIVE_CONSENT_CHECKBOX_PARENT,
    }
