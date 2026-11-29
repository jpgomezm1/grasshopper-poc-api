"""P1-1 · Lectura narrativa del resultado de UN test, generada por IA.

Responde el reclamo #1 de la clienta (A1, 2026-07-28):

    "Cuando entro al resultado de los tests, le da muy poca información sobre su
    resultado al estudiante... la idea es que cada test pueda darle más información
    sobre él al estudiante Y SU FAMILIA."

Y en la reunión del 21-07:

    "Le salen como unas siglas y ya, pero no le explica: mira, eres analítico,
    entonces por eso te gustan estas cosas. Hay que darle qué significa ese test
    que hizo y qué significa eso para ti EN TU VIDA."

Qué NO es esto: el bloque que ya se pinta en la pantalla de resultados (P0-4) son
descripciones estáticas que ya vivían en el repo. Esto es una lectura del resultado
CONCRETO de esta persona, con sus puntajes y sus tensiones.

Caché: se guarda en `vocational_test_results.interpretation` junto con el hash de
los scores que la originaron. Si el estudiante repite el test, el hash deja de
coincidir y se regenera — si no, seguiría leyendo la lectura del resultado anterior.
"""
from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session as DBSession

from app.core.ai_client import call_claude_with_meta, load_prompt
from app.core.ai_json import parse_ai_json
from app.db.models import User, VocationalTestResult
from app.services.ai_usage_service import record_ai_usage
from app.data.habilidades_blandas import HABILIDAD_INFO
from app.data.rechequeo import RECHEQUEO_INFO, TEST_ID as RECHEQUEO_TEST_ID
from app.services.habilidades_blandas_service import (
    PERFIL_INSUFICIENTE,
    PERFIL_PAREJO,
    TEST_ID as HABILIDADES_BLANDAS_TEST_ID,
)
from app.services.scoring_service import (
    ISTRONG_BIS_INFO,
    ISTRONG_GOT_INFO,
    MOTIVADOR_INFO,
    VARK_INFO,
)

logger = logging.getLogger(__name__)

# v2 · A1 · El bloque de puntajes ahora incluye el RESULTADO interpretado (`_extras`)
# y el prompt trata las dimensiones bipolares como tales. Subir la versión invalida
# las lecturas cacheadas: las de MBTI, iStrong, VARK y Motivadores se escribieron sin
# ver el resultado del test, así que hay que regenerarlas.
#
# v3 · A1 · versión subida · 2026-09-08. El mismo defecto reapareció por la puerta
# de los tests SUBIDOS en PDF: como no traen puntajes numéricos, el bloque salía
# "(sin puntajes numéricos)" y el modelo escribía la lectura sin ver el código
# Holland, el tipo MBTI ni el orden de preferencia. Subir la versión regenera esas
# lecturas · el hash de caché la incluye (`scores_hash`).
# v4 (recorridos Sprint 4, 2026-11-02): regla de no asumir el género. Subir la versión
# invalida la caché, así que las lecturas viejas en femenino se regeneran al abrirlas.
PROMPT_VERSION = "interpret_test_v4"


class TestInterpretationUnavailable(Exception):
    """La interpretación no se pudo generar. El resultado del test se muestra igual."""


# ---------------------------------------------------------------------------
# Etiquetas legibles por dimensión
#
# ⚠️ DUPLICACIÓN CONOCIDA · Holland, Big Five, Valores y Anclas tienen sus etiquetas
# en el FRONT (`src/lib/types/vocationalTests.ts`) y no existían en el backend. El
# prompt se arma acá, así que hacen falta de este lado. Si alguien cambia una
# etiqueta allá, esto queda desfasado: hay un test que compara ambos conjuntos de
# claves para que la deriva se note. Unificarlo (una sola fuente servida por API)
# es trabajo aparte.
# ---------------------------------------------------------------------------

_HOLLAND = {
    "R": ("Realista", "Práctico, manual, orientado a hacer cosas concretas."),
    "I": ("Investigador", "Analítico, curioso, le gusta entender por qué."),
    "A": ("Artístico", "Creativo, expresivo, original."),
    "S": ("Social", "Colaborativo, disfruta ayudar y enseñar."),
    "E": ("Emprendedor", "Persuasivo, toma la iniciativa, orientado a resultados."),
    "C": ("Convencional", "Organizado, sistemático, atento al detalle."),
}

_BIGFIVE = {
    "O": ("Apertura", "Curiosidad e interés por ideas y experiencias nuevas."),
    "C": ("Responsabilidad", "Organización, disciplina y orientación a metas."),
    "E": ("Extraversión", "De dónde saca energía: de la gente o de la reflexión."),
    "A": ("Amabilidad", "Cooperación, empatía y consideración con otros."),
    # P0-3 · Reencuadre deliberado: no es un defecto ni un diagnóstico.
    "N": ("Sensibilidad emocional", "Con cuánta intensidad vive y registra las emociones."),
}

_VALUES = {
    "logro": ("Logro", "Alcanzar metas y ver resultados de lo que hace."),
    "independencia": ("Independencia", "Autonomía para decidir cómo trabajar."),
    "reconocimiento": ("Reconocimiento", "Que su aporte se note y se valore."),
    "relaciones": ("Relaciones", "Vínculos y trabajo con otras personas."),
    "apoyo": ("Apoyo", "Contar con guía y respaldo en el camino."),
    "condiciones": ("Condiciones", "Estabilidad y buenas condiciones de trabajo."),
}

_ANCHORS = {
    "TF": ("Competencia técnica", "Ser experto en un campo concreto."),
    "GM": ("Gestión general", "Coordinar personas y proyectos."),
    "AU": ("Autonomía", "Decidir cómo y cuándo trabajar."),
    "SE": ("Seguridad y estabilidad", "Previsibilidad y continuidad."),
    "EC": ("Creatividad emprendedora", "Crear algo propio."),
    # SD y PC: los mismos códigos del banco (vocational_tests.py). Estaban como
    # SV/CH y la IA recibía estas dos anclas sin nombre.
    "SD": ("Servicio a una causa", "Trabajar por algo que importa."),
    "PC": ("Puro desafío", "Resolver lo que parece imposible."),
    "LS": ("Estilo de vida", "Que el trabajo encaje con la vida que quiere."),
}

_MBTI_DIM = {
    "EI": ("Extraversión / Introversión", "De dónde saca la energía."),
    "SN": ("Sensorial / Intuitivo", "En qué se fija: hechos concretos o patrones."),
    "TF": ("Racional / Emocional", "Cómo decide: por lógica o por impacto en la gente."),
    "JP": ("Estructurado / Flexible", "Cómo organiza: cerrando o dejando abierto."),
}


def _label_map(test_id: str) -> Dict[str, tuple]:
    # Un test subido en PDF se guarda con el test_id del tipo de reporte
    # ("riasec", "big5"), no con el del test interno equivalente. Sin estos alias
    # el mapa venía vacío y al modelo le llegaban las claves crudas.
    if test_id in ("holland", "riasec"):
        return _HOLLAND
    if test_id in ("bigfive", "big5"):
        return _BIGFIVE
    if test_id == "values":
        return _VALUES
    if test_id == "career-anchors":
        return _ANCHORS
    if test_id == "mbti":
        return _MBTI_DIM
    if test_id == "istrong":
        combinado = {k: (v["name"], v["description"]) for k, v in ISTRONG_GOT_INFO.items()}
        combinado.update({k: (v["name"], "") for k, v in ISTRONG_BIS_INFO.items()})
        return combinado
    if test_id == "vark":
        return {k: (v.get("name", k), v.get("description", "")) for k, v in VARK_INFO.items()}
    if test_id == "motivadores":
        return {
            k: (v.get("name", k), v.get("description", "")) for k, v in MOTIVADOR_INFO.items()
        }
    if test_id == HABILIDADES_BLANDAS_TEST_ID:
        return {
            k: (v.get("name", k), v.get("description", ""))
            for k, v in HABILIDAD_INFO.items()
        }
    if test_id == RECHEQUEO_TEST_ID:
        return {k: (v["name"], v["description"]) for k, v in RECHEQUEO_INFO.items()}
    return {}


def format_scores_block(test_id: str, scores: Dict[str, Any]) -> str:
    """Dimensiones ordenadas de mayor a menor, con nombre legible.

    Nunca se le pasa al modelo una sigla cruda: si no hay etiqueta conocida, se usa
    la clave tal cual pero queda registrado en el log — es señal de que falta un
    mapeo, no algo que deba llegarle al estudiante.
    """
    labels = _label_map(test_id)
    numericos = {
        k: v
        for k, v in (scores or {}).items()
        if isinstance(v, (int, float)) and not isinstance(v, bool) and not k.startswith("_")
    }

    # A1 · versión subida. Salir aquí cuando no hay números dejaba al modelo con
    # "(sin puntajes numéricos)" y nada más para un test subido en PDF: ni el
    # código Holland, ni el tipo MBTI, ni el orden de preferencia. Escribía la
    # lectura a ciegas — el mismo defecto que la auditoría del 29-07 corrigió para
    # los tests internos, reapareciendo por la puerta de las subidas.
    extra = _resultado_block(test_id, scores or {})
    if not numericos:
        return extra or "(sin puntajes numéricos)"

    filas: List[str] = []
    desconocidas: List[str] = []
    for clave, valor in sorted(numericos.items(), key=lambda kv: kv[1], reverse=True):
        etiqueta, descripcion = labels.get(clave, (clave, ""))
        if clave not in labels:
            desconocidas.append(clave)
        linea = f"- {etiqueta}: {round(float(valor))}"
        if descripcion:
            linea += f" · {descripcion}"
        filas.append(linea)

    if desconocidas:
        logger.warning(
            "Dimensiones sin etiqueta legible en interpret_test",
            extra={"test_id": test_id, "dimensiones": desconocidas},
        )

    if extra:
        return "\n".join(filas) + "\n\n" + extra
    return "\n".join(filas)


def _textos(v: Any) -> List[str]:
    if isinstance(v, list):
        return [str(x).strip() for x in v if x is not None and str(x).strip()]
    if isinstance(v, str) and v.strip():
        return [v.strip()]
    return []


def _bloque_test_subido(test_id: str, scores: Dict[str, Any]) -> str:
    """El resultado de un test que el estudiante SUBIÓ en PDF, en prosa para la IA.

    Los reportes oficiales (iStartStrong, MBTI Career Report) no publican escalas
    numéricas: publican el orden de preferencia de los seis temas, o el tipo de
    cuatro letras con su índice de claridad. `format_scores_block` filtraba a
    valores numéricos, no encontraba ninguno y devolvía "(sin puntajes numéricos)"
    · eso era literalmente todo lo que veía el modelo al escribir la lectura de
    ese test para el estudiante y su familia.

    Lo cualitativo vive bajo `_meta` desde `external_test_normalizer`. Las subidas
    confirmadas ANTES de ese normalizador guardaron el payload del parser plano;
    se leen igual desde la raíz para que una lectura vieja tampoco salga a ciegas.
    """
    meta = scores.get("_meta")
    meta = meta if isinstance(meta, dict) else None
    fuente: Dict[str, Any] = meta or scores

    codigo = scores.get("holland_code")
    tipo = scores.get("type_code")
    ranking = fuente.get("theme_ranking")
    intereses = _textos(fuente.get("top_basic_interests"))
    carreras = _textos(fuente.get("suggested_careers"))
    fortalezas = _textos(fuente.get("strengths"))
    pci = fuente.get("pci") if isinstance(fuente.get("pci"), dict) else {}

    # Si no hay ni titular ni nada cualitativo, esto no es un test subido.
    if not any([codigo, tipo, ranking, intereses, carreras, fortalezas]):
        return ""

    etiquetas = _label_map(test_id)
    filas: List[str] = []

    if isinstance(codigo, str) and codigo.strip():
        letras = [c for c in codigo.strip().upper() if c in _HOLLAND]
        nombres = [_HOLLAND[c][0] for c in letras]
        if nombres:
            filas.append("ÁREAS DOMINANTES: " + " · ".join(nombres))

    if isinstance(ranking, list) and ranking:
        orden = []
        for i, x in enumerate(ranking, start=1):
            letra = str(x).strip().upper()[:1]
            if letra in _HOLLAND:
                orden.append(f"{i}º {_HOLLAND[letra][0]}")
        if orden:
            filas.append("ORDEN DE PREFERENCIA COMPLETO: " + " · ".join(orden))
            filas.append(
                "OJO: este reporte NO publica puntajes numéricos · publica este orden. "
                "No inventes porcentajes ni digas que a la persona le faltan datos: "
                "el orden es el resultado, y es suficiente para leerlo."
            )

    if isinstance(tipo, str) and tipo.strip():
        filas.append(f"TIPO: {tipo.strip().upper()}")
        letras_tipo = tipo.strip().upper()
        for par, valor in pci.items():
            etiqueta = etiquetas.get(par, (par, ""))[0]
            letra = next((c for c in par if c in letras_tipo), "")
            linea = f"- {etiqueta} → se inclina a «{letra}»" if letra else f"- {etiqueta}"
            if isinstance(valor, (int, float)):
                # El pci mide qué tan CLARA fue la preferencia (0-30) · no cuánta.
                linea += f" (claridad {round(float(valor))} de 30)"
            filas.append(linea)
        if not pci:
            filas.append(
                "El reporte da el tipo pero no publica puntajes por dimensión · "
                "lee el tipo, no inventes intensidades."
            )

    if intereses:
        filas.append("INTERESES CONCRETOS MÁS ALTOS: " + " · ".join(intereses[:8]))
    if fortalezas:
        filas.append("FORTALEZAS QUE SEÑALA EL REPORTE: " + " · ".join(fortalezas[:8]))
    if carreras:
        filas.append("CARRERAS QUE SUGIERE EL REPORTE: " + " · ".join(carreras[:10]))

    filas.append(
        "Este resultado lo trajo el estudiante de un reporte externo que ya le "
        "habían aplicado · trátalo con el mismo peso que un test hecho aquí."
    )
    return "\n".join(filas)


def _resultado_block(test_id: str, scores: Dict[str, Any]) -> str:
    """El RESULTADO ya interpretado del test · lo que vive en `_extras`.

    A1 · `format_scores_block` filtraba `scores` a valores numéricos, así que
    `_extras` se descartaba entero. El modelo escribía la lectura de MBTI, iStrong,
    VARK y Motivadores **sin ver el resultado del test**: nunca supo el tipo de 4
    letras, ni el código de iStrong, ni la Regla de Oro Multimodal de VARK.

    El caso más visible era VARK: la regla multimodal se evalúa sobre conteos, pero
    al prompt solo llegaban porcentajes, así que la IA podía narrar un estilo único
    dominante en la misma pantalla donde el sistema muestra "Perfil Multimodal".

    Y en MBTI, las dimensiones son **bipolares**: pedirle al modelo "las 3 más
    altas" sobre EI/SN/TF/JP no significa nada — un introvertido marcado (EI=15)
    recibía como pilares las dimensiones donde MENOS se define. Por eso aquí cada
    dimensión se expresa como su preferencia, no como un número suelto.
    """
    subido = _bloque_test_subido(test_id, scores)
    if subido:
        return subido

    extras = scores.get("_extras")
    if not isinstance(extras, dict):
        return ""

    etiquetas = _label_map(test_id)
    filas: List[str] = []

    if test_id == "mbti":
        tipo = extras.get("type")
        info = extras.get("type_info") or {}
        if tipo:
            nombre = info.get("name")
            filas.append(f"TIPO: {tipo}" + (f" · {nombre}" if nombre else ""))
        if info.get("summary"):
            filas.append(f"Qué caracteriza a este tipo: {info['summary']}")
        dims = extras.get("dimensions") or {}
        for clave, dato in dims.items():
            if not isinstance(dato, dict):
                continue
            etiqueta = etiquetas.get(clave, (clave, ""))[0]
            letra = dato.get("letter", "")
            fuerza = dato.get("preference")
            # La "preferencia" es lo que importa: la distancia al punto medio.
            filas.append(
                f"- {etiqueta} → se inclina a «{letra}»"
                + (f" (intensidad {fuerza})" if fuerza is not None else "")
            )

    elif test_id == "istrong":
        gots = [
            extras.get("primary_got"),
            extras.get("secondary_got"),
            extras.get("tertiary_got"),
        ]
        nombres = [etiquetas[g][0] for g in gots if g and g in etiquetas]
        if nombres:
            filas.append("ÁREAS DOMINANTES: " + " · ".join(nombres))
        bis = [b for b in (extras.get("top_bis") or []) if b in etiquetas]
        if bis:
            filas.append(
                "INTERESES CONCRETOS MÁS ALTOS: "
                + " · ".join(etiquetas[b][0] for b in bis)
            )

    elif test_id == "vark":
        if extras.get("label"):
            filas.append(f"RESULTADO: {extras['label']}")
        if extras.get("multimodal"):
            # Explícito para que el modelo no narre un estilo único dominante.
            filas.append(
                "Es un perfil MULTIMODAL: combina varios canales y NO tiene un solo "
                "estilo dominante. No lo describas como si tuviera uno."
            )
        estilos = [e for e in (extras.get("styles") or []) if e in etiquetas]
        if estilos:
            filas.append(
                "Canales que combina: " + " · ".join(etiquetas[e][0] for e in estilos)
            )
        if extras.get("headline"):
            filas.append(f"Lectura del sistema: {extras['headline']}")

    elif test_id == "motivadores":
        if extras.get("label"):
            filas.append(f"RESULTADO: {extras['label']}")
        if extras.get("fusion"):
            filas.append(
                "Los dos motivadores están empatados: descríbelo como una fusión, "
                "no como uno solo."
            )
        for papel, clave in (("primario", "primary"), ("secundario", "secondary")):
            valor = extras.get(clave)
            if valor and valor in etiquetas:
                filas.append(f"Motivador {papel}: {etiquetas[valor][0]}")
        if extras.get("headline"):
            filas.append(f"Lectura del sistema: {extras['headline']}")

    elif test_id == HABILIDADES_BLANDAS_TEST_ID:
        # Este es el único instrumento propio del banco: no está normado. Si al
        # modelo sólo le llegaran los porcentajes, escribiría "eres un líder nato"
        # — que es justo la afirmación que este mapeo no puede sostener. Por eso
        # las restricciones viajan con el dato, no sólo en el prompt base.
        if extras.get("label"):
            filas.append(f"RESULTADO: {extras['label']}")
        filas.append(
            "Este NO es un test psicométrico: es un mapeo propio sobre nueve "
            "situaciones. Habla de TENDENCIAS de respuesta ('te inclinas a…'), "
            "nunca de rasgos ('eres…'), y no lo presentes como un diagnóstico."
        )
        perfil = extras.get("perfil")
        if perfil == PERFIL_INSUFICIENTE:
            filas.append(
                "Respondió muy pocos retos: NO nombres una tendencia. Invítalo a "
                "completar el mapeo."
            )
        elif perfil == PERFIL_PAREJO:
            filas.append(
                "Respondió parejo en las tres habilidades: no hay una dominante. "
                "No inventes una, y aclara que parejo no significa flojo."
            )
        tendencias = [t for t in (extras.get("tendencias") or []) if t in etiquetas]
        if tendencias:
            filas.append(
                "Habilidades que más eligió: "
                + " · ".join(etiquetas[t][0] for t in tendencias)
            )
        if not extras.get("completo") and perfil != PERFIL_INSUFICIENTE:
            filas.append(
                f"Mapeo parcial: respondió {extras.get('respondidas')} de "
                f"{extras.get('total_retos')} retos. Dilo."
            )
        if extras.get("headline"):
            filas.append(f"Lectura del sistema: {extras['headline']}")

    elif test_id == RECHEQUEO_TEST_ID:
        # E-4 · como el mapeo de habilidades, es propio y no está normado: la
        # restricción viaja con el dato. Lo útil para alguien de 12° no es una
        # nota, es saber qué le falta para decidir.
        if extras.get("label"):
            filas.append(f"RESULTADO: {extras['label']}")
        filas.append(
            "Es un chequeo propio de 8 afirmaciones, no un test psicométrico. NO des "
            "una nota ni un porcentaje global de 'confianza'. Empieza por lo que le "
            "FALTA para decidir y qué puede hacer este año para cerrarlo; después, "
            "dónde está firme."
        )
        for papel, clave in (("Le falta", "falta"), ("Está firme en", "firme")):
            dims = [d for d in (extras.get(clave) or []) if d in etiquetas]
            if dims:
                filas.append(f"{papel}: " + " · ".join(etiquetas[d][0] for d in dims))

    return "\n".join(filas)


def _student_context(user: Optional[User]) -> str:
    """Lo que la persona contó de sí misma, para aterrizar los ejemplos.

    Reutiliza el mismo bloque que ya reciben los demás prompts (P1-3) en vez de
    armar otro formato distinto.
    """
    if user is None:
        return "(sin contexto adicional)"
    from app.services.ai_service import format_onboarding_context

    return format_onboarding_context(user.onboarding_answers)


SIN_TESTS = "(esta persona todavía no ha hecho ningún test)"


def format_tests_for_prompt(db: DBSession, user_id: Optional[Any]) -> str:
    """Todos los tests de una persona, legibles para un prompt.

    **Por qué existe.** `generate_routes` construía la "hoja de ruta" —el
    entregable que la clienta llama así— **sin mirar un solo test**. Su tesis en
    la reunión del 21-07 era la contraria:

        "el test verdaderamente va a ser el que más nos va a generar información"

    Reusa :func:`format_scores_block`, que es donde ya vive el saber de cómo se
    le lee un test a un modelo: dimensiones ordenadas **con nombre legible** más
    el bloque `_extras` con el resultado ya interpretado. Es el arreglo A1 ("la
    IA VE el resultado, no sólo los números") — pasarle `json.dumps(scores)`
    sería reintroducir el defecto que ese arreglo quitó.

    Suma dos cosas que ningún otro bloque trae juntas:

    - **El autoanálisis (A6)**: el top-3 de carreras que la persona declaró
      DESPUÉS de ver cada resultado. Deja que la ruta contraste lo que *cree*
      con lo que el test *mide*, que es exactamente lo que ella pidió.
    - **El nivel de inglés medido**, no el declarado en el journey.

    Sin tests devuelve un texto explícito y nunca vacío: un hueco mudo en un
    prompt es una invitación a que el modelo se invente el perfil.
    """
    if user_id is None:
        return SIN_TESTS

    from app.data.vocational_tests import get_test_by_id

    resultados: List[VocationalTestResult] = (
        db.query(VocationalTestResult)
        .filter(VocationalTestResult.user_id == user_id)
        .order_by(VocationalTestResult.test_id.asc())
        .all()
    )

    bloques: List[str] = []
    for r in resultados:
        test = get_test_by_id(r.test_id) or {}
        nombre = test.get("name") or r.test_id
        partes = [f"### {nombre}", format_scores_block(r.test_id, r.scores or {})]

        declaradas = None
        if isinstance(r.self_assessment, dict):
            declaradas = r.self_assessment.get("careers") or None
        if declaradas:
            enumeradas = "; ".join(
                f"{i}. {c}" for i, c in enumerate(declaradas, start=1)
            )
            partes.append(
                "Carreras que ELLA MISMA cree que le encajan tras este test "
                f"(1 = la que más): {enumeradas}"
            )
        bloques.append("\n".join(partes))

    # El inglés no es un test de orientación pero condiciona toda ruta al
    # exterior · va aquí para que el modelo no tenga que adivinarlo.
    #
    # ⚠️ Si NO hay tests de orientación, el bloque arranca igual con `SIN_TESTS`.
    # Devolver sólo el nivel de inglés haría que el prompt creyera que ya hay
    # perfil psicométrico y dejara de pedir tests — que es exactamente la
    # información que falta. Lo encontró un test propio.
    user = db.query(User).filter(User.id == user_id).first()
    ingles = None
    if user is not None and user.english_cefr_level:
        ingles = f"### Inglés\nNivel medido con el examen: {user.english_cefr_level}"

    if not bloques:
        return f"{SIN_TESTS}\n\n{ingles}" if ingles else SIN_TESTS
    if ingles:
        bloques.append(ingles)
    return "\n\n".join(bloques)


def scores_hash(scores: Dict[str, Any]) -> str:
    canonical = json.dumps(scores or {}, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(f"{PROMPT_VERSION}|{canonical}".encode("utf-8")).hexdigest()


def get_cached(result: VocationalTestResult) -> Optional[Dict[str, Any]]:
    """Interpretación vigente, o None si no hay o quedó obsoleta.

    Obsoleta = el estudiante repitió el test y los scores cambiaron.
    """
    if not result.interpretation or not result.interpretation_hash:
        return None
    if result.interpretation_hash != scores_hash(result.scores):
        return None
    return result.interpretation


def generate(
    db: DBSession,
    result: VocationalTestResult,
    test_name: str,
    test_description: str,
    user: Optional[User] = None,
    force: bool = False,
) -> Dict[str, Any]:
    """Genera (o devuelve de caché) la lectura del resultado."""
    if not force:
        cacheada = get_cached(result)
        if cacheada is not None:
            return cacheada

    prompt = load_prompt("interpret_test").format(
        test_name=test_name,
        test_description=test_description or "(sin descripción)",
        scores_block=format_scores_block(result.test_id, result.scores),
        student_context=_student_context(user),
    )

    try:
        raw, meta = call_claude_with_meta(
            prompt,
            session_id=str(result.user_id),
            feature="test_interpretation",
            max_tokens=2000,
            temperature=0.4,
            prompt_version=PROMPT_VERSION,
        )
    except Exception as exc:
        logger.warning(
            "Interpretación de test no disponible",
            extra={"test_id": result.test_id, "error": str(exc)[:200]},
        )
        raise TestInterpretationUnavailable(str(exc)) from exc

    try:
        data = parse_ai_json(raw)
    except Exception as exc:
        logger.warning(
            "Interpretación de test con JSON inválido",
            extra={"test_id": result.test_id, "error": str(exc)[:200]},
        )
        raise TestInterpretationUnavailable("Respuesta con formato inesperado.") from exc

    if not isinstance(data, dict) or not data.get("summary"):
        raise TestInterpretationUnavailable("Respuesta incompleta.")

    result.interpretation = data
    result.interpretation_hash = scores_hash(result.scores)
    result.interpretation_generated_at = datetime.utcnow()
    db.commit()

    # M-001 · el tracking de costos nunca puede tumbar la respuesta.
    try:
        record_ai_usage(
            db,
            provider="anthropic",
            model=meta.get("model"),
            feature="test_interpretation",
            tokens_input=meta.get("tokens_input"),
            tokens_output=meta.get("tokens_output"),
            latency_ms=meta.get("latency_ms"),
            user_id=result.user_id,
        )
    except Exception:
        pass

    return data


# ---------------------------------------------------------------------------
# S5-15 · Sprint 5 · la lectura se genera en segundo plano
# ---------------------------------------------------------------------------
#
# Validación del 26-11: Sandra terminó el iStrong y no vio "ningún resumen de su
# personalidad". En producción su lectura SÍ se generó, pero 33 s después de
# guardar el test; las lecturas tardan 27–33 s y Heroku corta toda petición a los
# 30 s. El navegador recibió el corte y mostró "Todavía no pude preparar la
# lectura" mientras el servidor terminaba y la guardaba.
#
# Ahora se empieza a generar al ENVIAR el test (para cuando carga la página de
# resultados ya va adelantada) y la pantalla consulta cada pocos segundos. Mismo
# patrón que el informe en PDF (`report_service.generar_en_segundo_plano`).
#
# `_EN_CURSO` evita generar dos veces a la vez (envío + primera consulta), y
# `_FALLO` evita reintentar en CADA consulta si el modelo está fallando: sin eso,
# la pantalla que consulta cada 4 s sería un bucle de llamadas pagas. Son de
# proceso (Heroku corre un dyno); con varios, lo peor es una lectura repetida.

import time as _time

_EN_CURSO: set = set()
_FALLO: Dict[str, float] = {}
ESPERA_TRAS_FALLO_S = 600


def _clave(user_id: Any, test_id: str) -> str:
    return f"{user_id}:{test_id}"


def en_curso(user_id: Any, test_id: str) -> bool:
    return _clave(user_id, test_id) in _EN_CURSO


def fallo_reciente(user_id: Any, test_id: str) -> bool:
    cuando = _FALLO.get(_clave(user_id, test_id))
    return cuando is not None and _time.time() - cuando < ESPERA_TRAS_FALLO_S


def generar_en_segundo_plano(user_id: Any, test_id: str, *, force: bool = False) -> None:
    """Genera y guarda la lectura con su propia sesión de base · para BackgroundTasks."""
    from app.data.vocational_tests import get_test_by_id
    from app.db.database import SessionLocal

    clave = _clave(user_id, test_id)
    if clave in _EN_CURSO:
        return
    _EN_CURSO.add(clave)
    db = SessionLocal()
    try:
        result = (
            db.query(VocationalTestResult)
            .filter(VocationalTestResult.user_id == user_id, VocationalTestResult.test_id == test_id)
            .first()
        )
        if result is None:
            return
        user = db.query(User).filter(User.id == user_id).first()
        test = get_test_by_id(test_id) or {}
        generate(
            db, result,
            test_name=test.get("name") or test_id,
            test_description=test.get("description") or "",
            user=user, force=force,
        )
        _FALLO.pop(clave, None)
    except TestInterpretationUnavailable:
        _FALLO[clave] = _time.time()
    except Exception:  # pragma: no cover · un fallo aquí no puede tumbar el worker
        _FALLO[clave] = _time.time()
        logger.warning("lectura en segundo plano falló", exc_info=True, extra={"clave": clave})
    finally:
        _EN_CURSO.discard(clave)
        db.close()
