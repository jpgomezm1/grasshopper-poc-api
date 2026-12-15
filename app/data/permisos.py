"""Qué incluye cada plan en cada grado · la matriz, en UN solo sitio (D-2, Sprint 4).

Aprobada por JP el 2026-10-29, a partir de la malla del demo de Verónica
(`Hopper · Bot gratuito y perfilamiento (demo v2).html`, pestaña "Tests por
grado"). Si Verónica mueve un test de grado o cambia qué es pago, se cambia
AQUÍ y en ningún otro lado: el backend la aplica (`permisos_service`) y el front
la lee (`GET /me/permisos`).

## Decisiones por defecto (2026-10-29, se pueden cambiar)

- **Valores laborales y Anclas de carrera** no están en la malla del demo; van
  solo para profesionales porque son tests de trabajo.
- **Lo que el demo pide y no existe todavía** (Mentoring Profiler) está en
  `NO_DISPONIBLE`: se muestra como "pronto", no se puede usar. Se construye en
  E-2…E-5.
- **Sin grado conocido** (cuentas viejas que nunca dijeron su grado) se le
  ofrecen todos los tests de su plan: quitarle tests que ya podía hacer sería
  romper D9 ("ninguna cuenta que ya existe pierde acceso").
"""
from __future__ import annotations

from typing import Dict, Iterable, Optional, Tuple

from app.data.onboarding_hechos import (
    RUTA_GRADO_9,
    RUTA_GRADO_10,
    RUTA_GRADO_11,
    RUTA_GRADO_12,
    RUTA_PROFESIONAL,
)

# Orden de los planes · "requiere pago" = pago o VIP.
ORDEN_PLAN = {"gratis": 0, "pago": 1, "vip": 2}

# ---------------------------------------------------------------------------
# Funciones · el plan mínimo que las abre
# ---------------------------------------------------------------------------

FUNCIONES: Dict[str, Dict[str, str]] = {
    "onboarding": {"plan": "gratis", "nombre": "Conversación inicial con Hopper"},
    "senal_preliminar": {"plan": "gratis", "nombre": "Tu señal preliminar"},
    "tests": {"plan": "pago", "nombre": "Tests de tu etapa"},
    "lectura_tests": {"plan": "pago", "nombre": "Lectura completa de cada test"},
    "reporte_pdf": {"plan": "pago", "nombre": "Reporte en PDF"},
    "hoja_de_vida": {"plan": "pago", "nombre": "Hoja de vida"},
    "carta_motivacion": {"plan": "pago", "nombre": "Carta de motivación"},
    "chat_hopper": {"plan": "pago", "nombre": "Chat con Hopper"},
    "programas": {"plan": "pago", "nombre": "Programas y universidades"},
    "biblioteca": {"plan": "pago", "nombre": "Biblioteca de contenido y videos"},
    "practica_examenes": {"plan": "pago", "nombre": "Práctica de exámenes (SAT, IELTS y Saber 11)"},
    # E · Sprint 4 · el entregable de 11° del demo ("plan de preparación 11–12").
    "plan_preparacion": {"plan": "pago", "nombre": "Plan de preparación"},
    # E-4 · Sprint 4 · el checklist de aplicación de 12° del demo. También en
    # 11°: en Colombia muchos colegios terminan en 11° y ese es el año de aplicar.
    "kit_aplicacion": {"plan": "pago", "nombre": "Kit de aplicación"},
    # E-4 · Sprint 4 · la "entrevista con IA" del simulador de admisiones del demo.
    "entrevista_admision": {"plan": "pago", "nombre": "Simulador de entrevista"},
    # Decidido por JP el 2026-10-31 (X-5): el análisis de brecha del profesional
    # llamaba a la IA sin llave. Sin filtro de grado: es el que use su ruta.
    "analisis_brecha": {"plan": "pago", "nombre": "Análisis de brecha profesional"},
    # E-3 · Sprint 4 · el cuestionario de estilo de vida y presupuesto del demo.
    "estilo_de_vida": {"plan": "pago", "nombre": "Estilo de vida y presupuesto"},
    "profiler": {"plan": "vip", "nombre": "Mentoring Profiler"},
    "sesion_1a1": {"plan": "vip", "nombre": "Sesión 1:1 con un orientador"},
}

# Funciones que además dependen del grado · si no está, aplica a todos.
FUNCION_SOLO_EN_TRAMOS: Dict[str, Tuple[str, ...]] = {
    # 10° entra con el Saber 11 (Sprint 4, I-6): lo practica con tiempo. A 10°
    # el SAT y el IELTS le salen como "todavía no es tu momento", sin candado.
    "practica_examenes": (RUTA_GRADO_10, RUTA_GRADO_11, RUTA_GRADO_12, RUTA_PROFESIONAL),
    # E-2 · en 10° es la "hoja de ruta académica 10–12" del demo (otra forma, mismo lugar).
    "plan_preparacion": (RUTA_GRADO_10, RUTA_GRADO_11, RUTA_GRADO_12),
    "kit_aplicacion": (RUTA_GRADO_11, RUTA_GRADO_12),
    "entrevista_admision": (RUTA_GRADO_11, RUTA_GRADO_12),
    "estilo_de_vida": (RUTA_GRADO_11, RUTA_GRADO_12),
}

# Lo que el demo pide y todavía no existe en la plataforma.
NO_DISPONIBLE = ("profiler",)

# ---------------------------------------------------------------------------
# Tests por grado · ids de `app/data/vocational_tests.py`
# ---------------------------------------------------------------------------

# El PRIMERO de cada grado es corto (menos de 10 preguntas) · 2026-12-15, JP con
# el cliente: un primer test corto, para que vea algo suyo rápido. iStrong (60
# preguntas, 18 minutos) era el primero de 11° y Big Five (50) el de 10°.
# Motivadores son 5 preguntas y 4 minutos. Los largos no desaparecen: quedan de
# segundos, cuando ya vio para qué sirven.
TESTS_POR_TRAMO: Dict[str, Tuple[str, ...]] = {
    # Explorador Inicial · autoconocimiento sin presión de elegir carrera.
    # Holland en 9° es la versión juvenil (`vocational_bank_selector`).
    RUTA_GRADO_9: ("vark", "motivadores", "holland"),
    # Perfil de Competencias · motivadores otra vez, para medir la evolución.
    RUTA_GRADO_10: ("motivadores", "bigfive", "habilidades-blandas"),
    # Filtro realista.
    RUTA_GRADO_11: ("motivadores", "istrong", "mbti", "bigfive"),
    # Plan de vuelo · decisión #4 del demo: "re-chequeo corto: motivadores +
    # confianza en la decisión". El re-chequeo va primero porque es lo que
    # dice qué le falta para decidir (E-4, Sprint 4).
    RUTA_GRADO_12: ("recheck", "motivadores"),
    # Reinvención y upskilling.
    RUTA_PROFESIONAL: ("motivadores", "mbti", "istrong", "values", "career-anchors"),
}

# Dónde Motivadores es NUEVO en la ruta (en 10° ya estaba, solo cambió de puesto).
_MOTIVADORES_AGREGADO_EN = (RUTA_GRADO_11, RUTA_PROFESIONAL)


def tests_de_su_ruta(tramo: Optional[str], hechos: Iterable[str]) -> Tuple[str, ...]:
    """Los tests de SU ruta, sabiendo cuáles hizo ya · la usan el avance, la guía,
    el plan de preparación y los recordatorios.

    Motivadores entró a 11° y profesional para ser un PRIMER test corto. A quien
    ya hizo otro de su grado ese papel no le sirve, y sumárselo le bajaba el
    avance (de 100 % a 86 % a quien ya había terminado) y le mandaba el correo de
    "te falta 1 test de tu grado". Si lo hizo, cuenta como cualquier otro.
    """
    tests = TESTS_POR_TRAMO.get(tramo, ()) if tramo else ()
    hechos = set(hechos)
    if (
        tramo in _MOTIVADORES_AGREGADO_EN
        and "motivadores" not in hechos
        and hechos.intersection(tests)
    ):
        return tuple(t for t in tests if t != "motivadores")
    return tests


# Los tests que el plan GRATIS puede hacer, con su lectura.
#
# Propuesta de JP/irrelevant del 2026-11-27 para abrir la conversación con
# Verónica (docs/Estado y planes/RECORRIDO_USUARIO_NUEVO_2026-11-27.md). Hasta
# hoy el gratis terminaba el chat y TODO tenía candado: llegaba al muro de pago
# con las manos vacías. Con esto vive el producto de verdad (chat + carreras +
# un test con su lectura) antes de toparse con el pago. Retoma lo que ella
# misma pidió en el Sprint 2: "un pedazo gratis de plataforma".
#
# Son los PRIMEROS de la malla de su grado, en orden (los que `nextStep` le pide
# primero). Donde entró Motivadores de primero (2026-12-15), el que ya era gratis
# SIGUE siéndolo: nadie pierde algo que tenía.
# Para cambiarlos o quitarlos (dejar el dict vacío = como antes), solo aquí.
TESTS_GRATIS_POR_TRAMO: Dict[str, Tuple[str, ...]] = {
    RUTA_GRADO_9: ("vark",),
    RUTA_GRADO_10: ("motivadores", "bigfive"),
    RUTA_GRADO_11: ("motivadores", "istrong"),
    RUTA_GRADO_12: ("recheck",),
    RUTA_PROFESIONAL: ("motivadores", "mbti"),
}

# El test de inglés (AMES) va aparte: no es un test vocacional. Opcional en 10°.
INGLES_EN_TRAMOS: Tuple[str, ...] = (RUTA_GRADO_10, RUTA_GRADO_11, RUTA_GRADO_12, RUTA_PROFESIONAL)
