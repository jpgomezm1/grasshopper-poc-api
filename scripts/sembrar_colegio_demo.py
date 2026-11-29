"""Datos de demo en el Colegio de Prueba Mentoring · auditoría UI/UX (2026-11-29).

La auditoría del 29-11 (`docs/Estado y planes/AUDITORIA_UIUX_2026-11-29/hallazgos/colegio.md`)
encontró que el "Colegio de Prueba Mentoring" tenía UN estudiante y todo lo
demás vacío: en una demo frente a un rector el producto se ve vacío y los
gráficos (donut de un color, índice 69,2) no dicen nada. JP autorizó sembrar
datos de demo en ESE colegio (lo crea `sembrar_staff_de_prueba.py`; este
script no crea el colegio: si no existe, no hace nada).

## Qué siembra

- **25 estudiantes ficticios** (`demo.<n>@grasshopper.dev`) repartidos en 9°,
  10°, 11° y 12°, con nombres colombianos y estados variados del onboarding
  (completo · en curso · sin empezar).
- **Cursos** como los modela el sistema: una `Cohort` por grado ("9° A"…), con
  los estudiantes asignados y la psicóloga de prueba a cargo.
- **Resultados de tests** calculados con el scoring determinista del backend
  (`calculate_vocational_scores` + `derive_test_extras`, lo mismo que hace
  `POST /vocational-tests/{id}/submit`) sobre respuestas generadas con una
  semilla fija. **Nunca con IA.**
- **Carreras sugeridas** (rutas del journey) y lo que el estudiante escribió en
  "¿qué carreras crees que te encajan?", redactadas aquí a partir del código
  RIASEC de cada uno. Son texto fijo, no una lectura del modelo.
- Fechas de actividad repartidas en las últimas semanas (con un par de
  estudiantes "sin actividad hace más de 21 días" para que el tablero tenga de
  todo), una alerta de bienestar de severidad media, un caso abierto de la
  psicóloga con sus intervenciones, una feria universitaria con confirmaciones,
  y el documento de consentimiento parental del colegio con firmas de algunos
  acudientes (otros quedan pendientes).
- **Algunos decididos** (29-11, segunda pasada): con `avance_service`,
  "completado" exige el 100 % de los pasos de su grado, y nadie lo tenía: el
  tablero decía "0 decididos" y un estudiante con 80 % salía "En proceso".
  Cuatro estudiantes de 11° y 12° (`DECIDIDOS`) quedan con TODO su proceso:
  onboarding, cada test de su grado (`permisos.TESTS_POR_TRAMO`), el test de
  inglés (con el calificador del backend, `calculate_score`) y al menos una
  ruta. Este paso sí completa a estudiantes que ya existían (solo agrega lo que
  les falta), porque la primera siembra ya está en producción.
- **Una licencia vigente** del colegio (`LICENCIA`): sin ella la tarjeta del
  inicio decía "sin licencia". Como la crea la agencia (`POST
  /schools/{id}/licenses`): fila en `licenses` + el espejo en
  `School.license_active/license_expires_at`. Ojo: con licencia, los
  estudiantes del colegio tienen el plan pago (`plan_service.plan_vigente`),
  como en un colegio real que compró el servicio.

## Lo que NO hace, a propósito

- **No sincroniza con Bitrix**: `consent_crm_sync_at` queda vacío, que es lo que
  mira `consent_service.has_crm_consent` antes de cualquier envío al CRM. Y
  `crm_service` excluye `demo.*@grasshopper.dev` de la lista de prospectos de
  la agencia: con tests hechos, un estudiante de colegio puede pasar el umbral
  del "radar" y el equipo comercial lo vería como un lead real.
- **No manda correos ni notificaciones**: `consent_communications_at` vacío (el
  acompañamiento periódico no les escribe), sin `PushSubscription`, y el
  consentimiento pendiente NO deja `parental_consent_parent_email` ni token: con
  eso el estudiante saldría en "consentimientos pendientes" del equipo, que
  tiene un botón de reenviar que SÍ manda correo.
- **No dispara IA**: los resultados se insertan directo. El endpoint de envío de
  tests lanza en segundo plano la lectura del test y la lectura completa; aquí
  no se pasa por él. No se crean perfiles consolidados ni lecturas
  (`interpretation` queda vacío): la pantalla muestra su estado "sin lectura".
- **No toca nada que no sea suyo**: solo crea filas nuevas y `--borrar` quita
  solo esas (los `demo.*`, y los cursos, el evento y el documento que llevan
  exactamente la clave, el título o el texto de aquí). Correrlo dos veces no
  duplica: lo que ya existe se deja como está.

## Las claves

Cada cuenta recibe una clave aleatoria que **no se imprime ni se guarda**: nadie
entra como estos estudiantes. Si para una demo hace falta entrar con uno, se
corre con `--clave-desde-entorno` y la clave sale de la variable
`DEMO_COLEGIO_CLAVE` (tampoco se imprime).

## Uso (en producción)

    heroku run -a grasshopper-api --no-tty -- python scripts/sembrar_colegio_demo.py            # simula
    heroku run -a grasshopper-api --no-tty -- python scripts/sembrar_colegio_demo.py --aplicar  # siembra
    heroku run -a grasshopper-api --no-tty -- python scripts/sembrar_colegio_demo.py --aplicar --borrar
"""
from __future__ import annotations

import argparse
import os
import random
import secrets
import sys
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

SLUG = "colegio-de-prueba-mentoring"
DOMINIO = "grasshopper.dev"
# El patrón que excluye a estas cuentas de los prospectos de la agencia
# (`crm_service`). Si cambia el correo de aquí, cambia allá.
PATRON_EMAIL = f"demo.%@{DOMINIO}"
ADMIN = f"prueba.colegio.admin@{DOMINIO}"
PSICOLOGA = f"prueba.psicologa@{DOMINIO}"
ESTUDIANTE_PRUEBA = f"prueba.colegio.estudiante@{DOMINIO}"
VAR_CLAVE = "DEMO_COLEGIO_CLAVE"
ANIO = 2026
# Las fechas se calculan contra "ahora" en cada corrida: la demo siempre se ve
# reciente. Lo que es fijo es la semilla de las respuestas (mismo resultado).
SEMILLA = 20261129

# Edad típica en Colombia a fines de 2026 (9° ≈ 14 años) · mismo criterio que
# `sembrar_cuentas_por_grado.py`. 9° y 10° quedan por debajo de 16: sin
# consentimiento parental no pueden hacer tests (`needs_parental_consent`).
NACIMIENTO = {9: 2012, 10: 2011, 11: 2010, 12: 2009}
ETAPA = {9: "high_school_early", 10: "high_school_early", 11: "high_school", 12: "high_school"}


@dataclass(frozen=True)
class Demo:
    n: int
    nombre: str
    grado: int
    estado: str  # completo · en_curso · sin_empezar
    riasec: str = ""  # las dos letras que dominan sus intereses
    tests: int = 0
    dias: int = 0  # hace cuántos días fue su última actividad
    consentimiento: bool = True  # el acudiente firmó
    acudiente: str = ""  # quien firma (o firmaría) el consentimiento
    destino: Optional[str] = None  # international_interest del onboarding

    @property
    def email(self) -> str:
        return f"demo.{self.n}@{DOMINIO}"


ESTUDIANTES: List[Demo] = [
    # 9°
    Demo(1, "Valentina Ríos Castaño", 9, "completo", "SA", 3, 2, acudiente="Claudia Castaño", destino="intl_maybe"),
    Demo(2, "Santiago Muñoz Herrera", 9, "completo", "IR", 2, 5, acudiente="Jorge Muñoz", destino="intl_no"),
    Demo(3, "Mariana López Restrepo", 9, "en_curso", dias=9, acudiente="Patricia Restrepo"),
    Demo(4, "Juan José Cárdenas Peña", 9, "sin_empezar", dias=40, consentimiento=False, acudiente="Luz Marina Peña"),
    Demo(5, "Isabella Ortiz Vélez", 9, "completo", "AS", 1, 26, acudiente="Andrés Ortiz", destino="intl_maybe"),
    Demo(6, "Samuel Gómez Arango", 9, "sin_empezar", dias=38, consentimiento=False, acudiente="Diana Arango"),
    # 10°
    Demo(7, "Sara Valencia Mejía", 10, "completo", "IA", 4, 1, acudiente="Mónica Mejía", destino="intl_yes"),
    Demo(8, "Tomás Hernández Giraldo", 10, "completo", "RC", 2, 7, acudiente="Carlos Hernández", destino="intl_no"),
    Demo(9, "Gabriela Patiño Ospina", 10, "completo", "SI", 3, 3, acudiente="Liliana Ospina", destino="intl_maybe"),
    Demo(10, "Nicolás Zapata Londoño", 10, "en_curso", dias=18, acudiente="Hernán Zapata"),
    Demo(11, "Antonella Jaramillo Ruiz", 10, "sin_empezar", dias=35, consentimiento=False, acudiente="Natalia Ruiz"),
    Demo(12, "Emilio Cardona Rendón", 10, "completo", "CE", 1, 12, acudiente="Gloria Rendón", destino="intl_no"),
    # 11°
    Demo(13, "Daniela Bedoya Salazar", 11, "completo", "SI", 5, 0, acudiente="Adriana Salazar", destino="intl_yes"),
    Demo(14, "Alejandro Quintero Mora", 11, "completo", "EC", 4, 4, acudiente="Ricardo Quintero", destino="intl_yes"),
    Demo(15, "Luciana Agudelo Franco", 11, "completo", "AE", 3, 6, acudiente="Beatriz Franco", destino="intl_maybe"),
    Demo(16, "Martín Rojas Ocampo", 11, "completo", "IR", 5, 2, acudiente="Fernando Rojas", destino="intl_yes"),
    Demo(17, "Manuela Castro Duque", 11, "en_curso", dias=3, acudiente="Sandra Duque"),
    Demo(18, "David Correa Montoya", 11, "completo", "SE", 2, 33, acudiente="Juan Carlos Correa", destino="intl_no"),
    Demo(19, "Paula Andrea Arias Gil", 11, "sin_empezar", dias=30, consentimiento=False, acudiente="Marta Gil"),
    # 12°
    Demo(20, "Camilo Ramírez Toro", 12, "completo", "EI", 5, 1, acudiente="Álvaro Ramírez", destino="intl_yes"),
    Demo(21, "Juliana Echeverri Vargas", 12, "completo", "AS", 4, 2, acudiente="Catalina Vargas", destino="intl_maybe"),
    Demo(22, "Sebastián Molina Cano", 12, "completo", "CI", 3, 8, acudiente="Mauricio Molina", destino="intl_no"),
    Demo(23, "Laura Sofía Henao Ríos", 12, "completo", "SA", 5, 0, acudiente="Esperanza Ríos", destino="intl_yes"),
    Demo(24, "Felipe Uribe Marín", 12, "en_curso", dias=10, acudiente="Ángela Marín"),
    Demo(25, "María José Pineda Álzate", 12, "completo", "RI", 2, 15, acudiente="Óscar Pineda", destino="intl_maybe"),
]

# El orden en que cada grado hace los tests. `habilidades-blandas` es solo de
# 10° y `recheck` solo de 12° (`gradeRoutes`): no se le siembra a otro grado un
# test que su ruta no ofrece.
ORDEN_TESTS = {
    9: ["holland", "bigfive", "vark", "values", "motivadores"],
    10: ["holland", "habilidades-blandas", "bigfive", "vark", "values"],
    11: ["holland", "bigfive", "mbti", "values", "istrong"],
    12: ["holland", "mbti", "bigfive", "recheck", "career-anchors"],
}

# Lo que cada letra RIASEC sugiere · carreras redactadas aquí, no por la IA.
CARRERAS = {
    "R": [("ingenieria_mecanica", "Ingeniería Mecánica"), ("ingenieria_ambiental", "Ingeniería Ambiental")],
    "I": [("ciencia_de_datos", "Ciencia de Datos"), ("ingenieria_biomedica", "Ingeniería Biomédica")],
    "A": [("diseno_grafico", "Diseño Gráfico"), ("arquitectura", "Arquitectura")],
    "S": [("psicologia", "Psicología"), ("medicina", "Medicina")],
    "E": [("administracion_de_empresas", "Administración de Empresas"), ("negocios_internacionales", "Negocios Internacionales")],
    "C": [("contaduria_publica", "Contaduría Pública"), ("economia", "Economía")],
}
INTERES = {
    "R": "construir y arreglar cosas con mis manos",
    "I": "entender por qué pasan las cosas y resolver problemas difíciles",
    "A": "crear cosas nuevas: dibujar, diseñar y contar historias",
    "S": "ayudar a otras personas y explicarles lo que sé",
    "E": "liderar proyectos y convencer a otros de una idea",
    "C": "organizar la información y que todo cuadre",
}

# Lo compartido · se identifica por estas claves exactas para no tocar lo ajeno.
CURSOS = {g: (f"{g}A-{ANIO}", f"{g}° A") for g in (9, 10, 11, 12)}
COLOR_CURSO = {9: "#EE7238", 10: "#47368C", 11: "#BB388B", 12: "#2E8B57"}
EVENTO_TITULO = "Feria universitaria Mentoring"
EVENTO_DESCRIPCION = (
    "Universidades de Colombia y del exterior presentan sus programas. Trae tus "
    "preguntas: costos, becas, requisitos y cómo es estudiar cada carrera."
)
DOCUMENTO_TIPO = "parental_consent"
DOCUMENTO_VERSION = "1.0"
DOCUMENTO_TEXTO = (
    "Autorizo a mi hijo o hija a usar Mentoring, la plataforma de orientación "
    "profesional del colegio, y a que su información se trate según la política "
    "de datos del colegio (Ley 1581 de 2012). Puedo revocar esta autorización en "
    "cualquier momento escribiendo a la coordinación académica."
)
ALERTA = {
    "n": 15,
    "severity": "medium",
    "pattern_type": "Estrés por la elección de carrera",
    "summary": (
        "En sus conversaciones con Hopper dijo varias veces que se siente presionada "
        "por decidir carrera este año y que duerme poco antes de los exámenes. No hay "
        "señales de riesgo; conviene una conversación de acompañamiento."
    ),
}
# Los que terminan TODO su proceso (ver el docstring). Dos de 11° y dos de 12°,
# con actividad reciente (un decidido "perdido" hace 30 días no tendría sentido).
# Lo que sacan en el test de inglés: aciertos de 60 (B1 o B2, `placement_for`).
DECIDIDOS = {13: 44, 16: 36, 20: 50, 23: 33}

# La licencia del colegio de demo · se reconoce por la nota exacta (no se toca
# otra). 40 cupos para 26 estudiantes: se ve uso real y queda espacio para
# invitar en la demo. Vence en un año desde la siembra.
LICENCIA = {
    "tier": "pro",
    "seats": 40,
    "dias": 365,
    "notes": "Licencia de demo del Colegio de Prueba Mentoring (scripts/sembrar_colegio_demo.py).",
}

CASO = {
    "n": 9,
    "case_type": "academic",
    "status": "in_progress",
    "title": "Orientación: elegir entre Psicología y Medicina",
    "description": (
        "Gabriela pidió hablar porque sus resultados apuntan a lo social y lo "
        "investigativo, y no sabe si inclinarse por Psicología o por Medicina. "
        "La familia quiere entender los costos de cada opción."
    ),
    "intervenciones": [
        (12, "note", "Primera conversación. Le interesa la salud mental adolescente; le preocupa la duración de Medicina."),
        (6, "meeting", "Revisamos juntas sus resultados de Holland y Big Five y dos programas de cada carrera."),
        (2, "parent_contact", "Llamada con la mamá: acordamos que visiten la feria universitaria y vuelvan a hablar."),
    ],
}


# ---------------------------------------------------------------------------
# Respuestas y puntajes · deterministas
# ---------------------------------------------------------------------------


def _respuestas(test: Dict[str, Any], d: Demo, rng: random.Random) -> Dict[str, Any]:
    """Respuestas completas de un test (ninguna sin responder).

    En Holland las preguntas de sus dos letras van altas y el resto variado:
    así el código que calcula el scoring es el que se le quiso dar.
    """
    respuestas: Dict[str, Any] = {}
    for q in test["questions"]:
        if q.get("type") == "forced_choice":
            opciones = [o["value"] for o in q.get("options", [])]
            respuestas[q["id"]] = rng.choice(opciones)
            continue
        if test["id"] == "holland":
            cat = q.get("category")
            if cat == d.riasec[:1]:
                valor = rng.choice([5, 5, 4])
            elif cat == d.riasec[1:2]:
                valor = rng.choice([4, 4, 5, 3])
            else:
                valor = rng.choice([1, 2, 2, 3, 3])
        else:
            valor = rng.choice([2, 3, 3, 4, 4, 5])
        respuestas[q["id"]] = valor
    return respuestas


def _puntajes(test_id: str, respuestas: Dict[str, Any]) -> Dict[str, Any]:
    """Lo mismo que guarda `POST /vocational-tests/{id}/submit`, sin el endpoint."""
    from app.data.vocational_tests import calculate_vocational_scores
    from app.services.scoring_service import derive_test_extras

    scores = dict(calculate_vocational_scores(test_id, respuestas))
    extras = derive_test_extras(test_id, respuestas)
    if extras is not None:
        scores["_extras"] = extras
    return scores


def _hace(ahora: datetime, dias: float, hora_local: int) -> datetime:
    """Un momento de hace `dias` días a una hora de colegio en Colombia (UTC-5).

    Se guarda en UTC naive, como todo el modelo. La hora importa: el mapa de
    calor del colegio agrupa la actividad por día y hora.
    """
    base = (ahora - timedelta(days=dias)).replace(minute=0, second=0, microsecond=0)
    momento = base.replace(hour=(hora_local + 5) % 24) + timedelta(minutes=(int(dias * 37) % 50))
    return min(momento, ahora - timedelta(minutes=20))


def _onboarding(d: Demo) -> Dict[str, Any]:
    anio = NACIMIENTO[d.grado]
    base: Dict[str, Any] = {
        "life_stage": ETAPA[d.grado],
        "grade": str(d.grado),
        "school_last_grade": "12",
        "birthdate": f"{anio}-12-31",
    }
    if d.estado == "en_curso":
        return base
    letra = d.riasec[:1]
    base.update(
        {
            "voice_passion": f"Me gusta {INTERES[letra]}.",
            "voice_strengths": f"Soy constante y me va bien cuando puedo {INTERES[d.riasec[1:2]]}.",
            "main_goal": "discover",
            "timeline": "1_year" if d.grado >= 11 else "2_years",
        }
    )
    if d.destino:
        base["international_interest"] = d.destino
    return base


# ---------------------------------------------------------------------------
# Siembra
# ---------------------------------------------------------------------------


def _clave(desde_entorno: bool) -> str:
    if desde_entorno:
        clave = os.environ.get(VAR_CLAVE, "")
        if len(clave) < 10:
            raise SystemExit(f"--clave-desde-entorno: {VAR_CLAVE} debe tener al menos 10 caracteres")
        return clave
    return secrets.token_urlsafe(24)


def _crear_estudiante(db: Any, d: Demo, colegio: Any, ahora: datetime, rng: random.Random, hasher, clave: str) -> Any:
    from app.db.models import (
        JournalEntry,
        JournalEntryType,
        JourneyStage,
        OnboardingStatus,
        Route,
        Session as JourneySession,
        User,
        UserRole,
        VocationalTestResult,
    )
    from app.data.disclaimer import DISCLAIMER_VERSION
    from app.data.vocational_tests import get_test_by_id

    ultima = _hace(ahora, d.dias, 10 + d.n % 7)
    creado = ultima - timedelta(days=21 + d.n % 20)
    estado = {
        "completo": OnboardingStatus.COMPLETED,
        "en_curso": OnboardingStatus.IN_PROGRESS,
        "sin_empezar": OnboardingStatus.NOT_STARTED,
    }[d.estado]

    # Los tests y su fecha se deciden ANTES de crear la cuenta: el aviso legal
    # aceptado (`test_disclaimers`) va en el mismo INSERT. Escribirlo después
    # sería un UPDATE, y ahí el `onupdate` de `updated_at` pone la hora de la
    # siembra aunque se le reasigne el mismo valor (SQLAlchemy no ve cambio).
    tests = ORDEN_TESTS[d.grado][: d.tests] if d.estado == "completo" else []
    # Repartidos entre el registro y la última actividad; el último, ese día.
    lapso = max(1.0, (ultima - creado).total_seconds() / 86400 - 1)
    fechas = [
        ultima if i == len(tests) - 1
        else _hace(ultima, lapso * (len(tests) - 1 - i) / len(tests), 9 + (d.n + i) % 8)
        for i in range(len(tests))
    ]
    u = User(
        email=d.email,
        name=d.nombre,
        hashed_password=hasher(clave),
        role=UserRole.STUDENT,
        school_id=colegio.id,
        onboarding_status=estado,
        onboarding_answers=_onboarding(d) if d.estado != "sin_empezar" else {},
        grade=d.grado,
        school_reported_last_grade=12,
        birthdate=date(NACIMIENTO[d.grado], 12, 31),
        # Tratamiento de datos sí (lo pide la app para pasar del registro).
        # CRM y comunicaciones NO: ver el docstring (Bitrix y correos).
        consent_data_processing_at=creado,
        consent_data_processing_version="demo",
        consent_parental_at=(creado + timedelta(days=2)) if d.consentimiento else None,
        created_at=creado,
        # `updated_at` es la "última actividad" que leen el colegio y sus
        # alertas. Va en el INSERT: un UPDATE posterior lo pisaría con la hora
        # de la siembra (`onupdate`).
        updated_at=ultima,
        last_login_at=ultima if d.estado != "sin_empezar" else None,
        test_disclaimers={t: {"accepted_at": f.isoformat(), "version": DISCLAIMER_VERSION}
                          for t, f in zip(tests, fechas)},
    )
    db.add(u)
    db.flush()

    if d.estado != "completo":
        return u

    for test_id, hecho in zip(tests, fechas):
        test = get_test_by_id(test_id)
        respuestas = _respuestas(test, d, rng)
        fila = VocationalTestResult(
            user_id=u.id,
            test_id=test_id,
            answers=respuestas,
            scores=_puntajes(test_id, respuestas),
            source="internal",
            created_at=hecho,
            updated_at=hecho,
        )
        if test_id == "holland":
            # "¿Qué carreras crees que te encajan?" · lo escribe el estudiante
            # después de ver su resultado (A6). Va en orden de preferencia.
            fila.self_assessment = {
                "careers": [CARRERAS[d.riasec[0]][0][1], CARRERAS[d.riasec[1]][0][1], CARRERAS[d.riasec[0]][1][1]]
            }
            fila.self_assessment_at = hecho
        db.add(fila)

    # Las rutas (carreras sugeridas) viven en la sesión del journey.
    sesion = JourneySession(
        user_id=u.id,
        current_step="routes",
        current_stage=JourneyStage.ROUTES,
        answers={},
        completed_steps=["welcome", "context", "interests"],
        selected_routes=[],
        created_at=creado,
        updated_at=ultima,
    )
    db.add(sesion)
    db.flush()
    carreras = [CARRERAS[d.riasec[0]][0], CARRERAS[d.riasec[1]][0]]
    if d.tests >= 3:
        carreras.append(CARRERAS[d.riasec[0]][1])
    for j, (clave_ruta, nombre) in enumerate(carreras):
        db.add(
            Route(
                session_id=sesion.id,
                key=clave_ruta,
                name=nombre,
                why=f"Tus resultados muestran que te gusta {INTERES[d.riasec[0] if j != 1 else d.riasec[1]]}.",
                what_it_looks_like=f"Una carrera de 4 a 5 años; puedes estudiarla en Colombia o en el exterior.",
                next_step="Habla con tu orientadora y visita la feria universitaria del colegio.",
                evidence={"fuente": "demo", "riasec": d.riasec},
                is_generic=False,
                is_primary=(j == 0),
                created_at=ultima,
                updated_at=ultima,
            )
        )
    sesion.selected_routes = [carreras[0][0]]
    db.add(
        JournalEntry(
            session_id=sesion.id,
            content=f"Me llamó la atención {carreras[0][1]}: quiero saber cómo es el día a día.",
            entry_type=JournalEntryType.INTEREST,
            tags=["demo"],
            auto_generated=False,
            created_at=ultima,
            updated_at=ultima,
        )
    )
    return u


def _respuestas_ingles(aciertos: int, rng: random.Random) -> Dict[str, Any]:
    """Respuestas del test de inglés con exactamente `aciertos` correctas."""
    from app.data.english_test_questions import ENGLISH_TEST_QUESTIONS

    bien = set(rng.sample(range(len(ENGLISH_TEST_QUESTIONS)), aciertos))
    respuestas: Dict[str, Any] = {}
    for i, q in enumerate(ENGLISH_TEST_QUESTIONS):
        if i in bien:
            respuestas[q["id"]] = q["correct"]
        else:
            respuestas[q["id"]] = rng.choice([o for o in q["options"] if o != q["correct"]])
    return respuestas


def _faltantes(db: Any, u: Any) -> Tuple[List[str], bool, bool]:
    """Qué le falta para el 100 %: (tests de su grado, inglés, ruta activa).

    Se lee de `avance_service` y no de una lista propia: si mañana cambia la
    escalera, los decididos siguen siendo decididos al re-sembrar.
    """
    from app.services import avance_service

    avance = avance_service.avance_de(db, u)
    tests = [p.id.split(":", 1)[1] for p in avance.pasos if p.id.startswith("test:") and not p.hecho]
    ingles = any(p.id == "ingles" and not p.hecho for p in avance.pasos)
    ruta = any(p.id == "rutas" and not p.hecho for p in avance.pasos)
    return tests, ingles, ruta


def _completar_proceso(db: Any, u: Any, d: Demo, *, aplicar: bool) -> Tuple[str, str]:
    """Le agrega a un decidido lo que le falte · nunca toca lo que ya tiene.

    Todo queda fechado ANTES de su última actividad (`updated_at`), y esa fecha
    se conserva: es lo que lee el colegio como "última actividad" y un UPDATE
    normal la pisaría con la hora de la siembra (`onupdate`).
    """
    from app.data.disclaimer import DISCLAIMER_VERSION
    from app.data.english_test_questions import calculate_score
    from app.data.vocational_tests import get_test_by_id
    from app.db.models import (
        EnglishTestResult,
        OnboardingStatus,
        Route,
        Session as JourneySession,
        User,
        VocationalTestResult,
    )

    if u.onboarding_status != OnboardingStatus.COMPLETED:
        # Los decididos son todos "completo": si alguien cambió eso a mano, no
        # se le inventa un onboarding.
        return "no se completa", "no tiene el onboarding terminado"
    tests, ingles, sin_ruta = _faltantes(db, u)
    falta = ", ".join(tests + (["inglés"] if ingles else []) + (["ruta"] if sin_ruta else []))
    if not falta:
        return "ya completo (100 %)", ""
    if not aplicar:
        return "completar", falta

    # Semilla propia por estudiante: no mueve las respuestas de los demás.
    rng = random.Random(SEMILLA * 100 + d.n)
    ultima = u.updated_at
    disclaimers = dict(u.test_disclaimers or {})
    for i, test_id in enumerate(tests):
        hecho = ultima - timedelta(hours=2 * (len(tests) - i) + 1)
        respuestas = _respuestas(get_test_by_id(test_id), d, rng)
        db.add(VocationalTestResult(user_id=u.id, test_id=test_id, answers=respuestas,
                                    scores=_puntajes(test_id, respuestas), source="internal",
                                    created_at=hecho, updated_at=hecho))
        disclaimers[test_id] = {"accepted_at": hecho.isoformat(), "version": DISCLAIMER_VERSION}

    cambios: Dict[Any, Any] = {User.test_disclaimers: disclaimers, User.updated_at: ultima}
    if ingles:
        fila = db.query(EnglishTestResult).filter(EnglishTestResult.user_id == u.id).first()
        if fila is None:
            respuestas = _respuestas_ingles(DECIDIDOS[d.n], rng)
            r = calculate_score(respuestas)
            hecho = ultima - timedelta(minutes=50)
            fila = EnglishTestResult(user_id=u.id, answers=respuestas, score=r["score"],
                                     total_questions=r["total_questions"], cefr_level=r["cefr_level"],
                                     section_scores=r["section_scores"], created_at=hecho, updated_at=hecho)
            db.add(fila)
        # La marca del usuario es lo que lee el avance (y lo que pone el endpoint).
        cambios[User.english_test_completed] = True
        cambios[User.english_cefr_level] = fila.cefr_level

    if sin_ruta:
        # La ruta normalmente la genera la IA en el journey; aquí va con texto
        # fijo coherente con su código RIASEC, igual que las de la primera siembra.
        sesion = db.query(JourneySession).filter(JourneySession.user_id == u.id).first()
        if sesion is None:
            sesion = JourneySession(user_id=u.id, current_step="routes", answers={}, completed_steps=[],
                                    selected_routes=[], created_at=ultima, updated_at=ultima)
            db.add(sesion)
            db.flush()
        clave_ruta, nombre = CARRERAS[d.riasec[0]][0]
        db.add(Route(session_id=sesion.id, key=clave_ruta, name=nombre,
                     why=f"Tus resultados muestran que te gusta {INTERES[d.riasec[0]]}.",
                     what_it_looks_like="Una carrera de 4 a 5 años; puedes estudiarla en Colombia o en el exterior.",
                     next_step="Habla con tu orientadora y visita la feria universitaria del colegio.",
                     evidence={"fuente": "demo", "riasec": d.riasec}, is_generic=False, is_primary=True,
                     created_at=ultima, updated_at=ultima))

    db.flush()
    # Con `updated_at` explícito en el SET, el `onupdate` no lo pisa.
    db.query(User).filter(User.id == u.id).update(cambios, synchronize_session=False)
    db.flush()
    db.refresh(u)
    return "completar", falta


def _licencia(db: Any, colegio: Any, ahora: datetime, *, aplicar: bool) -> Tuple[str, str]:
    """La licencia vigente del colegio de demo, como la crea la agencia."""
    from app.db.models import License, LicenseStatus
    from app.services.license_service import licencia_vigente

    desc = f"{LICENCIA['tier'].upper()} · {LICENCIA['seats']} cupos · vence en {LICENCIA['dias']} días"
    propia = db.query(License).filter(License.school_id == colegio.id,
                                      License.notes == LICENCIA["notes"]).first()
    if propia is not None:
        return "ya existe (no se toca)", desc
    if licencia_vigente(db, colegio.id) is not None:
        # Si alguien le puso una licencia de verdad, esa manda: no se duplica.
        return "no se crea (ya tiene una vigente)", desc
    if aplicar:
        vence = ahora + timedelta(days=LICENCIA["dias"])
        db.add(License(school_id=colegio.id, tier=LICENCIA["tier"], seats=LICENCIA["seats"],
                       starts_at=ahora, expires_at=vence, status=LicenseStatus.ACTIVE.value,
                       notes=LICENCIA["notes"], created_at=ahora, updated_at=ahora))
        # El espejo que también escribe `POST /schools/{id}/licenses`.
        colegio.license_active = True
        colegio.license_expires_at = vence
    return "crear", desc


def _curso(db: Any, colegio: Any, grado: int, *, aplicar: bool) -> Tuple[Optional[Any], str]:
    from app.db.models import Cohort

    clave, etiqueta = CURSOS[grado]
    c = db.query(Cohort).filter(Cohort.school_id == colegio.id, Cohort.key == clave).first()
    if c is not None:
        return c, "ya existe (no se toca)"
    if not aplicar:
        return None, "crear"
    c = Cohort(school_id=colegio.id, key=clave, label=etiqueta, grade=str(grado),
               academic_year=ANIO, color=COLOR_CURSO[grado], is_active=True)
    db.add(c)
    db.flush()
    return c, "crear"


def _asignar(db: Any, curso: Any, estudiante: Any, admin: Optional[Any]) -> None:
    from app.db.models import StudentCohortAssignment

    ya = (
        db.query(StudentCohortAssignment)
        .filter(StudentCohortAssignment.cohort_id == curso.id,
                StudentCohortAssignment.student_user_id == estudiante.id)
        .first()
    )
    if ya is None:
        db.add(StudentCohortAssignment(cohort_id=curso.id, student_user_id=estudiante.id,
                                       assigned_by=admin.id if admin else None))


def sembrar(
    db: Any,
    *,
    aplicar: bool,
    clave_desde_entorno: bool = False,
    ahora: Optional[datetime] = None,
    hasher=None,
) -> List[Dict[str, str]]:
    """Siembra lo que falte · devuelve qué pasó con cada cosa.

    `hasher` existe para los tests (bcrypt tarda ~0,3 s por cuenta).
    """
    from app.db.models import (
        CaseIntervention,
        ClinicalAlert,
        CohortPsychologistAssignment,
        School,
        SchoolEvent,
        SchoolEventRSVP,
        SchoolLegalDocument,
        SchoolLegalSignature,
        StudentCaseFollowup,
        User,
    )

    if hasher is None:
        from app.api.v1.auth import get_password_hash as hasher
    ahora = ahora or datetime.utcnow()
    informe: List[Dict[str, str]] = []

    colegio = db.query(School).filter(School.slug == SLUG).first()
    if colegio is None:
        return [{"quien": SLUG, "accion": "no existe", "descripcion": "corre antes sembrar_staff_de_prueba.py"}]

    def _u(email):
        return db.query(User).filter(User.email == email).first()

    admin, psicologa = _u(ADMIN), _u(PSICOLOGA)
    rng = random.Random(SEMILLA)

    # Los cursos, uno por grado, con la psicóloga a cargo.
    cursos: Dict[int, Any] = {}
    for g in (9, 10, 11, 12):
        c, accion = _curso(db, colegio, g, aplicar=aplicar)
        cursos[g] = c
        informe.append({"quien": f"curso {CURSOS[g][1]}", "accion": accion, "descripcion": CURSOS[g][0]})
        if aplicar and psicologa is not None:
            ya = (
                db.query(CohortPsychologistAssignment)
                .filter(CohortPsychologistAssignment.cohort_id == c.id,
                        CohortPsychologistAssignment.psychologist_user_id == psicologa.id)
                .first()
            )
            if ya is None:
                db.add(CohortPsychologistAssignment(cohort_id=c.id, psychologist_user_id=psicologa.id,
                                                    assigned_by=admin.id if admin else None))

    clave_comun = _clave(True) if (aplicar and clave_desde_entorno) else None
    estudiantes: Dict[int, Any] = {}
    for d in ESTUDIANTES:
        # Cada estudiante consume la semilla aunque ya exista: así un faltante
        # recreado sale con las mismas respuestas que habría tenido.
        sub = random.Random(rng.random())
        u = _u(d.email)
        desc = f"{d.grado}° · {d.estado.replace('_', ' ')}" + (f" · {d.tests} tests" if d.tests else "")
        if u is not None:
            informe.append({"quien": d.email, "accion": "ya existe (no se toca)", "descripcion": desc})
        else:
            informe.append({"quien": d.email, "accion": "crear", "descripcion": desc})
            if aplicar:
                u = _crear_estudiante(db, d, colegio, ahora, sub, hasher, clave_comun or _clave(False))
        if u is not None:
            estudiantes[d.n] = u
            if aplicar:
                _asignar(db, cursos[d.grado], u, admin)

    # Los decididos: lo que les falte para el 100 % (también si ya existían).
    for n in DECIDIDOS:
        d = next(x for x in ESTUDIANTES if x.n == n)
        u = estudiantes.get(n)
        if u is None:
            informe.append({"quien": f"decidido {d.email}", "accion": "completar (al crearlo)", "descripcion": ""})
            continue
        accion, falta = _completar_proceso(db, u, d, aplicar=aplicar)
        informe.append({"quien": f"decidido {d.email}", "accion": accion, "descripcion": falta})

    accion, desc = _licencia(db, colegio, ahora, aplicar=aplicar)
    informe.append({"quien": "licencia del colegio", "accion": accion, "descripcion": desc})

    # El estudiante de prueba que ya existía (11°) también va a su curso.
    prueba = _u(ESTUDIANTE_PRUEBA)
    if aplicar and prueba is not None and prueba.school_id == colegio.id:
        _asignar(db, cursos[11], prueba, admin)

    # Alerta de bienestar · severidad media, sin lenguaje alarmista.
    est = estudiantes.get(ALERTA["n"])
    ya = est and db.query(ClinicalAlert).filter(ClinicalAlert.student_user_id == est.id,
                                               ClinicalAlert.pattern_type == ALERTA["pattern_type"]).first()
    informe.append({"quien": "alerta de bienestar", "accion": "ya existe (no se toca)" if ya else "crear",
                    "descripcion": f"{ALERTA['pattern_type']} · demo.{ALERTA['n']}"})
    if aplicar and est is not None and not ya:
        db.add(ClinicalAlert(student_user_id=est.id, school_id=colegio.id, severity=ALERTA["severity"],
                             pattern_type=ALERTA["pattern_type"], summary=ALERTA["summary"],
                             source="demo", created_at=_hace(ahora, 1, 15)))

    # Caso abierto de la psicóloga, con sus intervenciones.
    est = estudiantes.get(CASO["n"])
    ya = est and db.query(StudentCaseFollowup).filter(StudentCaseFollowup.student_user_id == est.id,
                                                     StudentCaseFollowup.title == CASO["title"]).first()
    informe.append({"quien": "caso de la psicóloga", "accion": "ya existe (no se toca)" if ya else "crear",
                    "descripcion": f"{CASO['title']} · demo.{CASO['n']}"})
    if aplicar and est is not None and not ya:
        abierto = _hace(ahora, CASO["intervenciones"][0][0], 9)
        caso = StudentCaseFollowup(
            student_user_id=est.id, school_id=colegio.id,
            opened_by_user_id=psicologa.id if psicologa else None,
            case_type=CASO["case_type"], status=CASO["status"], title=CASO["title"],
            description=CASO["description"], created_at=abierto,
            updated_at=_hace(ahora, CASO["intervenciones"][-1][0], 11),
        )
        db.add(caso)
        db.flush()
        for dias, accion, texto in CASO["intervenciones"]:
            db.add(CaseIntervention(case_id=caso.id, author_user_id=psicologa.id if psicologa else None,
                                    action=accion, content=texto, created_at=_hace(ahora, dias, 11)))

    # La feria universitaria, en 10 días, con confirmaciones de estudiantes.
    evento = (
        db.query(SchoolEvent)
        .filter(SchoolEvent.school_id == colegio.id, SchoolEvent.title == EVENTO_TITULO,
                SchoolEvent.description == EVENTO_DESCRIPCION)
        .first()
    )
    informe.append({"quien": "evento", "accion": "ya existe (no se toca)" if evento else "crear",
                    "descripcion": EVENTO_TITULO})
    if aplicar and evento is None:
        # 8:00 a. m. en Colombia = 13:00 UTC. No va por `_hace`, que es para el pasado.
        inicio = (ahora + timedelta(days=10)).replace(hour=13, minute=0, second=0, microsecond=0)
        evento = SchoolEvent(school_id=colegio.id, title=EVENTO_TITULO, description=EVENTO_DESCRIPCION,
                             starts_at=inicio, ends_at=inicio + timedelta(hours=4),
                             location="Coliseo del colegio", audience="both",
                             created_by=admin.id if admin else None, created_at=_hace(ahora, 9, 8))
        db.add(evento)
        db.flush()
    if aplicar and evento is not None:
        for d in ESTUDIANTES:
            u = estudiantes.get(d.n)
            if u is None or d.estado != "completo" or d.grado < 10:
                continue
            ya = db.query(SchoolEventRSVP).filter(SchoolEventRSVP.event_id == evento.id,
                                                  SchoolEventRSVP.user_id == u.id).first()
            if ya is None:
                db.add(SchoolEventRSVP(event_id=evento.id, user_id=u.id,
                                       status="going" if d.n % 4 else "maybe",
                                       responded_at=_hace(ahora, min(d.dias, 8), 17)))

    # El consentimiento parental del colegio y las firmas de los acudientes.
    # La firma no lleva usuario (los acudientes de demo no tienen cuenta): solo
    # nombre y un correo del dominio de prueba, que nadie usa para escribir.
    documento = (
        db.query(SchoolLegalDocument)
        .filter(SchoolLegalDocument.school_id == colegio.id, SchoolLegalDocument.type == DOCUMENTO_TIPO,
                SchoolLegalDocument.content == DOCUMENTO_TEXTO)
        .first()
    )
    firmados = [d for d in ESTUDIANTES if d.consentimiento]
    informe.append({"quien": "consentimiento parental", "accion": "ya existe (no se toca)" if documento else "crear",
                    "descripcion": f"{len(firmados)} firmados · {len(ESTUDIANTES) - len(firmados)} pendientes"})
    if aplicar and documento is None:
        documento = SchoolLegalDocument(school_id=colegio.id, type=DOCUMENTO_TIPO, version=DOCUMENTO_VERSION,
                                        content=DOCUMENTO_TEXTO, effective_at=ahora - timedelta(days=60),
                                        created_at=ahora - timedelta(days=60))
        db.add(documento)
        db.flush()
    if aplicar and documento is not None:
        for d in firmados:
            u = estudiantes.get(d.n)
            correo = f"demo.{d.n}.acudiente@{DOMINIO}"
            ya = db.query(SchoolLegalSignature).filter(SchoolLegalSignature.document_id == documento.id,
                                                       SchoolLegalSignature.signer_email == correo).first()
            if ya is None and u is not None:
                db.add(SchoolLegalSignature(document_id=documento.id, signer_user_id=None,
                                            signer_name=d.acudiente, signer_email=correo,
                                            signed_at=u.consent_parental_at or ahora, ip_address=None,
                                            user_agent="demo"))

    if aplicar:
        db.commit()
    return informe


# ---------------------------------------------------------------------------
# Borrar · solo lo sembrado
# ---------------------------------------------------------------------------


def borrar(db: Any, *, aplicar: bool) -> List[Dict[str, str]]:
    from app.db.models import (
        CaseIntervention,
        ClinicalAlert,
        Cohort,
        CohortPsychologistAssignment,
        License,
        School,
        SchoolEvent,
        SchoolEventRSVP,
        SchoolLegalDocument,
        SchoolLegalSignature,
        StudentCaseFollowup,
        StudentCohortAssignment,
        User,
    )

    informe: List[Dict[str, str]] = []
    colegio = db.query(School).filter(School.slug == SLUG).first()
    if colegio is None:
        return [{"quien": SLUG, "accion": "no existe", "descripcion": ""}]

    emails = [d.email for d in ESTUDIANTES]
    demos = db.query(User).filter(User.email.in_(emails)).all()
    ids = [u.id for u in demos]
    for u in demos:
        informe.append({"quien": u.email, "accion": "borrar", "descripcion": u.name or ""})

    if ids:
        casos = [c.id for c in db.query(StudentCaseFollowup.id).filter(StudentCaseFollowup.student_user_id.in_(ids))]
        if aplicar:
            if casos:
                db.query(ClinicalAlert).filter(ClinicalAlert.case_id.in_(casos)).update(
                    {ClinicalAlert.case_id: None}, synchronize_session=False)
                db.query(CaseIntervention).filter(CaseIntervention.case_id.in_(casos)).delete(synchronize_session=False)
                db.query(StudentCaseFollowup).filter(StudentCaseFollowup.id.in_(casos)).delete(synchronize_session=False)
            db.query(ClinicalAlert).filter(ClinicalAlert.student_user_id.in_(ids)).delete(synchronize_session=False)
            db.query(SchoolEventRSVP).filter(SchoolEventRSVP.user_id.in_(ids)).delete(synchronize_session=False)
            db.query(StudentCohortAssignment).filter(
                StudentCohortAssignment.student_user_id.in_(ids)).delete(synchronize_session=False)

    firmas = db.query(SchoolLegalSignature).filter(
        SchoolLegalSignature.signer_email.like(f"demo.%.acudiente@{DOMINIO}"))
    informe.append({"quien": "firmas de acudientes demo", "accion": f"borrar {firmas.count()}", "descripcion": ""})
    if aplicar:
        firmas.delete(synchronize_session=False)

    # Lo compartido solo se va si quedó sin nada ajeno colgando: si alguien de
    # verdad confirmó la feria o firmó el documento, se deja (y se avisa).
    evento = (
        db.query(SchoolEvent)
        .filter(SchoolEvent.school_id == colegio.id, SchoolEvent.title == EVENTO_TITULO,
                SchoolEvent.description == EVENTO_DESCRIPCION)
        .first()
    )
    if evento is not None:
        # Sin demos, toda confirmación es ajena (y `NOT IN ()` con NULL no cuenta nada).
        q = db.query(SchoolEventRSVP).filter(SchoolEventRSVP.event_id == evento.id)
        ajenas = (q.filter(~SchoolEventRSVP.user_id.in_(ids)) if ids else q).count()
        informe.append({"quien": "evento", "accion": "dejar (tiene confirmaciones ajenas)" if ajenas else "borrar",
                        "descripcion": EVENTO_TITULO})
        if aplicar and not ajenas:
            db.query(SchoolEventRSVP).filter(SchoolEventRSVP.event_id == evento.id).delete(synchronize_session=False)
            db.delete(evento)

    documento = (
        db.query(SchoolLegalDocument)
        .filter(SchoolLegalDocument.school_id == colegio.id, SchoolLegalDocument.type == DOCUMENTO_TIPO,
                SchoolLegalDocument.content == DOCUMENTO_TEXTO)
        .first()
    )
    if documento is not None:
        ajenas = db.query(SchoolLegalSignature).filter(
            SchoolLegalSignature.document_id == documento.id,
            ~SchoolLegalSignature.signer_email.like(f"demo.%.acudiente@{DOMINIO}")).count()
        informe.append({"quien": "consentimiento parental",
                        "accion": "dejar (tiene firmas ajenas)" if ajenas else "borrar", "descripcion": ""})
        if aplicar and not ajenas:
            db.delete(documento)

    licencia = db.query(License).filter(License.school_id == colegio.id,
                                        License.notes == LICENCIA["notes"]).first()
    if licencia is not None:
        informe.append({"quien": "licencia del colegio", "accion": "borrar", "descripcion": LICENCIA["tier"]})
        if aplicar:
            db.delete(licencia)
            db.flush()
            # El espejo vuelve a reflejar lo que quede (o nada, como antes de la demo).
            from app.services.license_service import licencia_vigente

            otra = licencia_vigente(db, colegio.id)
            colegio.license_expires_at = otra.expires_at if otra else None

    for g in (9, 10, 11, 12):
        clave, etiqueta = CURSOS[g]
        curso = db.query(Cohort).filter(Cohort.school_id == colegio.id, Cohort.key == clave,
                                        Cohort.label == etiqueta).first()
        if curso is None:
            continue
        # El estudiante de prueba de 11° lo asignó este script; nadie más.
        ajenos = (
            db.query(StudentCohortAssignment)
            .join(User, User.id == StudentCohortAssignment.student_user_id)
            .filter(StudentCohortAssignment.cohort_id == curso.id,
                    ~User.email.in_(emails + [ESTUDIANTE_PRUEBA]))
            .count()
        )
        informe.append({"quien": f"curso {etiqueta}", "accion": "dejar (tiene estudiantes ajenos)" if ajenos else "borrar",
                        "descripcion": clave})
        if aplicar and not ajenos:
            db.query(StudentCohortAssignment).filter(
                StudentCohortAssignment.cohort_id == curso.id).delete(synchronize_session=False)
            db.query(CohortPsychologistAssignment).filter(
                CohortPsychologistAssignment.cohort_id == curso.id).delete(synchronize_session=False)
            db.delete(curso)

    if aplicar:
        # Por el ORM: se llevan sus sesiones (rutas, bitácora) y sus tests.
        for u in demos:
            db.delete(u)
        db.commit()
    return informe


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--aplicar", action="store_true", help="escribir en la base (si no, solo muestra)")
    parser.add_argument("--borrar", action="store_true", help="quitar SOLO lo que sembró este script")
    parser.add_argument("--clave-desde-entorno", action="store_true",
                        help=f"usar la clave de la variable {VAR_CLAVE} para las cuentas nuevas (no se imprime)")
    args = parser.parse_args()

    from app.db.database import SessionLocal

    db = SessionLocal()
    try:
        if args.borrar:
            informe = borrar(db, aplicar=args.aplicar)
        else:
            informe = sembrar(db, aplicar=args.aplicar, clave_desde_entorno=args.clave_desde_entorno)
    finally:
        db.close()

    modo = "APLICADO" if args.aplicar else "SIMULACIÓN (nada se escribió · usa --aplicar)"
    print(f"\nColegio de demo · {'borrar' if args.borrar else 'sembrar'} · {modo}\n")
    for fila in informe:
        print(f"  {fila['accion']:<36} {fila['quien']:<34} {fila['descripcion']}")
    print()


if __name__ == "__main__":
    main()
