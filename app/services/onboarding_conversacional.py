"""El onboarding de la plataforma, como conversación en vez de formulario.

Verónica, reunión 21-07: *"No podemos llevar la IA a ser como un formulario"* ·
*"con ocho preguntas fui capaz de entender a Sebastián; con trece ni lo entendí"*.

El formulario tiene 14 pasos y en el flujo "quiero estudiar en el exterior" —el de
su propio hijo— se recorren 13. Esto lo reemplaza: un turno de conversación puede
resolver varios hechos a la vez, y los cinco pasos de voz se vuelven simplemente
lo que la persona cuenta.

## Qué se reusa y qué no

El **extractor de hechos** es el mismo del bot comercial, parametrizado por
catálogo (`fact_extractor.extraer(..., catalogo=onboarding_hechos)`). Ahí vive el
riesgo real —escribir en el perfil un valor que la persona nunca dijo— y su
blindaje (tool use forzado, validación contra el vocabulario canónico de la
plataforma, umbral de confianza) tiene que ser idéntico en las dos
conversaciones. Duplicarlo garantizaría que una copia se quedara atrás.

El **motor de turno** no se reusa: el del perfilador arrastra su propio cierre
comercial (contraoferta de destinos, score del lead) que aquí no aplica.

## El contrato con el resto del producto

`a_onboarding_answers()` produce **exactamente** el diccionario que producía el
formulario, con las mismas claves y los mismos códigos. El recomendador, el gate
de menores, `seed_session_from_onboarding` y los prompts de IA siguen leyendo lo
que leían: no saben que la pantalla cambió.
"""
from __future__ import annotations

import logging
import re
from datetime import date
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.orm import Session as DBSession

from app.config import get_settings
from app.core.ai_client import call_claude_chat, load_prompt, partir_prompt
from app.data import onboarding_hechos as catalogo
from app.services.ai_usage_service import record_ai_usage
# Se importa en vez de duplicarse · es una función pura sobre listas y está
# probada contra el modelo real: pedirle en el prompt que no repita una pregunta
# mejora el tono pero no alcanza. Sin esto, el onboarding preguntó el presupuesto
# dos turnos seguidos mientras la persona le daba etapa, fecha y destino — el
# "formulario con burbujas" que esto vino a reemplazar.
from app.services.conversation_engine import _rotar_si_no_respondieron
from app.services.fact_extractor import extraer

logger = logging.getLogger(__name__)

PROMPT_NAME = "onboarding_conversacional"
PROMPT_VERSION = "onboarding_conversacional_v1"
FEATURE = "onboarding_conversacion"

# Cuántos mensajes previos se le pasan al modelo.
#
# S5-01 · Sprint 5 (2026-11-26). Eran 16 (8 idas y vueltas) y el onboarding real
# dura bastante más: la conversación de Sandra pasó de 30 mensajes. Pasada la
# mitad, el modelo ya no veía el principio y volvió a preguntarle por la materia
# que le gusta y por "qué te piden tus amigos", que ya había contestado — *"ya te
# había contestado que me gustan las matemáticas"*. Los mensajes son cortos; 60
# cubre una conversación entera sin que el prompt crezca sin control.
MAX_HISTORIAL = 60

# S5-01 · el grado dice la etapa. Si alguien está en 11°, está en el colegio:
# no es una deducción ambigua como la edad, es lo mismo dicho de otra forma.
# Sin esto, "Colegio" no se guardaba (el catálogo distingue 9°-10° de 11° y la
# respuesta no alcanza para elegir), y mientras faltara la etapa el grado y el
# año de nacimiento se descartaban. El bot los volvía a pedir.
ETAPA_POR_GRADO = {
    "9": "high_school_early",
    "10": "high_school_early",
    "11": "high_school",
    "12": "high_school",
}

# Etapas de colegio · un grado explícito puede corregir cuál de las dos es,
# pero nunca convierte en colegial a quien dijo que está en la universidad.
_ETAPAS_COLEGIO = ("high_school_early", "high_school", None, "")


def _etapa_desde_grado(hechos: Dict[str, Any]) -> Dict[str, Any]:
    """Completa (o corrige) la etapa de colegio a partir del grado · dict NUEVO."""
    etapa = ETAPA_POR_GRADO.get(str(hechos.get("grade") or "").strip())
    if etapa and hechos.get("life_stage") in _ETAPAS_COLEGIO:
        return {**hechos, "life_stage": etapa}
    return hechos


# S5-08 · también en inglés ("I'm in high school"), para el estudiante de
# intercambio. "School" a secas no: en Estados Unidos también es la universidad.
_COLEGIO = re.compile(
    r"\b(colegio|bachillerato|bachiller|high[\s-]?school|secondary school)\b",
    re.IGNORECASE,
)
# "Ya terminé el colegio", "me gradué del colegio", "salí del colegio" dicen otra
# etapa (`school_grad`): esos los resuelve el extractor, no esta regla. Ídem en
# inglés: "I finished / graduated from / I'm done with high school".
_YA_NO = re.compile(r"\b(termin|gradu|sal[ií]|acab|finish|done with)", re.IGNORECASE)


def _dice_colegio(mensaje: str) -> bool:
    """¿Dijo que está en el colegio, sin decir que ya terminó?"""
    return bool(_COLEGIO.search(mensaje or "")) and not _YA_NO.search(mensaje or "")


def _ultima_pregunta_del_bot(historial: List[Dict[str, str]]) -> Optional[str]:
    """Lo último que dijo Hopper · el extractor lo necesita para leer "11" o "2009"."""
    for t in reversed(historial or []):
        if t.get("role") == "assistant" and (t.get("content") or "").strip():
            return t["content"]
    return None


# ---------------------------------------------------------------------------
# S5-08 · el estudiante que escribe en otro idioma
# ---------------------------------------------------------------------------
# JP, 26-11: un estudiante extranjero de intercambio le escribe en inglés y el
# bot *"arranca a decir no sé hablar inglés o arranca responder bobadas"*. La
# causa estaba en el prompt: "Español neutro, de tú" era la única regla de
# idioma, y el modelo la leía como "solo hablo español".
#
# DECISIÓN (2026-11-28): el producto es en español, pero Hopper **entiende
# cualquier idioma** y, si el estudiante escribe en otro de forma SOSTENIDA (sus
# dos últimos mensajes con idioma reconocible), **le contesta en ese idioma**.
# Un mensaje suelto en inglés no cambia el idioma: se entiende y se sigue en
# español sencillo (puede ser un colombiano que contestó "yes"). Se eligió
# contestar en su idioma y no quedarse en español porque cuesta poco —es una
# instrucción por turno, el resto del flujo no cambia— y porque a quien apenas
# está aprendiendo español una conversación vocacional en español lo deja
# fuera de lo único que vino a hacer. Lo fijo del producto (el saludo, el
# fallback, la pantalla) sigue en español.
#
# La regla general va en el prompt (cualquier idioma). Esto refuerza el caso
# que sí se puede detectar barato en código —el inglés—, porque "pedirlo en el
# prompt mejora el tono pero no alcanza" (la lección de este repo): el turno le
# dice en qué idioma contestar, en vez de dejar que lo deduzca.
_PALABRAS_EN = frozenset(
    "i i'm im my the and is am are was to of in on at it this that with for you "
    "your what like love enjoy want would be have has do don't dont grade school "
    "yes yeah not but about good really math friends because when".split()
)
# Solo palabras que no existen en inglés: "a", "no", "me" o "son" están en los
# dos y no deciden nada.
_PALABRAS_ES = frozenset(
    "el la los las de del que y en yo mi mis es estoy soy un una por con para "
    "pero muy gusta gustan colegio grado tengo quiero sé creo también cuando "
    "porque amigos mucho".split()
)
_TOKEN = re.compile(r"[a-záéíóúñü']+", re.IGNORECASE)
_TILDES = re.compile(r"[áéíóúñ¿¡]", re.IGNORECASE)

IDIOMA_INGLES = "en"
IDIOMA_ESPANOL = "es"


def idioma_del_mensaje(texto: str) -> Optional[str]:
    """`en`, `es` o None si no se puede saber ("2009", "Canada", "ok")."""
    palabras = [w.lower() for w in _TOKEN.findall(texto or "")]
    en = sum(1 for w in palabras if w in _PALABRAS_EN)
    es = sum(1 for w in palabras if w in _PALABRAS_ES) + (2 if _TILDES.search(texto or "") else 0)
    if en > es:
        return IDIOMA_INGLES
    if es > en:
        return IDIOMA_ESPANOL
    return None


def idioma_sostenido(historial: List[Dict[str, str]], mensaje: str) -> Optional[str]:
    """En qué idioma le escribe la persona, si lo sostiene · None = el de siempre.

    Mira sus dos últimos mensajes con idioma reconocible (el de este turno
    incluido): los neutros ("11", "2009", "Canada") no cuentan ni a favor ni en
    contra, así que un "11th grade" seguido de "2009" sigue siendo inglés.
    """
    suyos = [t.get("content") or "" for t in (historial or []) if t.get("role") == "user"]
    reconocidos = [i for i in (idioma_del_mensaje(m) for m in suyos + [mensaje]) if i]
    ultimos = reconocidos[-2:]
    if len(ultimos) == 2 and ultimos[0] == ultimos[1] == IDIOMA_INGLES:
        return IDIOMA_INGLES
    return None


def _bloque_idioma(historial: List[Dict[str, str]], mensaje: str) -> str:
    """La instrucción de idioma de ESTE turno · vacía si sigue en español."""
    if idioma_sostenido(historial, mensaje) == IDIOMA_INGLES:
        return (
            "## En qué idioma le contestas\n\n"
            "**Te está escribiendo en inglés.** Contéstale en inglés —sencillo y "
            "claro—, con el mismo tono y las mismas reglas de arriba, y sigue con lo "
            "que toca. Si vuelve a escribirte en español, vuelve al español."
        )
    if idioma_del_mensaje(mensaje) == IDIOMA_INGLES:
        return (
            "## En qué idioma le contestas\n\n"
            "Su último mensaje vino en inglés. Entiéndelo igual y úsalo como "
            "cualquier respuesta; contéstale en español sencillo. Nunca le digas "
            "que no hablas inglés."
        )
    return ""

# Si el modelo no responde, la conversación no puede quedarse muda: la persona
# está en el primer minuto del producto y un silencio se lee como que se rompió.
MENSAJE_FALLBACK = (
    "Perdona, se me enredó la respuesta. ¿Me lo cuentas otra vez?"
)

# AH, reunión 24-08, sobre la versión anterior de este saludo:
# *"como primera retroalimentacion sobran los de opciones, solamente antes de,
# o sea quiero hacerte unas preguntas para conocerte mejor y poder
# orientarte"*. Mencionar "opciones" en la primera frase encuadra mal el
# producto: quien llega a Mentoring no viene buscando opciones, viene
# buscando quién lo guíe (AH, 02:18).
#
# Y pidió que lo primero sea la etapa, no la pasión — *"primero que todo
# queremos conocerte, pero mas que que te apasiona, pues como en que estas, o
# sea hoy estas en noveno, estas en decimo, estas en once, estas en doce,
# eres un profesional"* (AH, 03:53). Esto ya coincide con el motor: en
# `ORDEN_CONVERSACION` (`onboarding_hechos.py`) `life_stage` es el primer
# hecho, así que lo que preguntaba el saludo (la pasión) y lo que el motor
# preguntaba de verdad en el turno siguiente (la etapa) se contradecían. Este
# texto ahora abre con lo mismo que el motor va a pedir primero.
# C-2 · Sprint 4 (2026-10-29) · Verónica: *"ESTÁ MUY ROBÓTICO… no es necesario
# saludar porque en el punto anterior estaba saludándome"*. La pantalla de
# bienvenida (C-1) ya presenta a Hopper, así que este primer mensaje entra
# directo a la pregunta, con su redacción literal. No nombra a los
# universitarios porque ella no lo hizo; si alguien contesta "estoy en la
# universidad", el motor lo clasifica igual. Los saludos de RETOMA y COMPLETO
# sí saludan: quien vuelve a una conversación a medias no ve la bienvenida.
SALUDO = (
    "Para empezar, cuéntame en qué etapa estás: ¿estás en el colegio o eres "
    "profesional?\n\n"
    "Si estás en el colegio, cuéntame en qué grado estás y cuánto te falta "
    "para graduarte. Si eres profesional, cuéntame cuántos años de "
    "experiencia tienes."
)


def _bloque_recolectado(
    recolectados: Dict[str, Any], nuevos: Optional[set] = None,
) -> str:
    # C-4 · Sprint 4 · `nuevos` son los que llegaron en ESTE mensaje. Sin la
    # marca, el modelo los veía en "Lo que ya sabes" y respondía "eso ya lo
    # tenía" a algo que la persona acababa de contarle por primera vez (probado
    # con llamadas reales). Falso y cortante.
    nuevos = nuevos or set()
    marca_nuevo = "  ← NUEVO: te lo acaba de contar"
    con_valor = {k: v for k, v in recolectados.items() if v not in (None, "", [], {})}
    if not con_valor:
        return "(nada todavía · es el primer mensaje)"
    lineas = []
    for k, v in con_valor.items():
        h = catalogo.get_hecho(k)
        etiqueta = h.pregunta_typeform if h else k

        # La edad se le da calculada · probándolo, el modelo vio "2009" y cerró
        # con "tienes 15 años" cuando eran 16. El dato guardado estaba bien; el
        # error era suyo al hacer la cuenta. Un estudiante que lee mal su propia
        # edad deja de creerle al resto de la conversación, y la aritmética es
        # justo lo que no hay que delegarle a un modelo pudiendo dársela hecha.
        #
        # Se calcula desde el 31 de diciembre, igual que se guarda: da la edad
        # MÍNIMA posible, que es la dirección segura para el gate de menores.
        if k == "birthdate":
            try:
                from datetime import date
                anio = int(str(v)[:4])
                hoy = date.today()
                edad = hoy.year - anio - (0 if (hoy.month, hoy.day) >= (12, 31) else 1)
                marca = marca_nuevo if k in nuevos else ""
                # QA 2026-12-21 #15 · solo se sabe el año: decirle "14 años" a quien ya
                # cumplió 15 lo hacía corregir, y el modelo movía el año y llegaba a 16.
                # Se le dan las dos edades posibles y no se le pide escoger.
                lineas.append(
                    f"- Edad → {edad} o {edad + 1} años, según si ya cumplió este año (nació en {anio}). "
                    f"No le digas una edad exacta{marca}"
                )
                continue
            except (TypeError, ValueError):
                pass  # sin año usable se muestra crudo, como cualquier otro
        # Se le muestra la etiqueta legible y no el código: si ve `high_school`,
        # tiende a repetírselo a la persona tal cual.
        if h and h.opciones and isinstance(v, str):
            v = h.opciones.get(v, v)
        elif h and h.opciones and isinstance(v, list):
            v = ", ".join(h.opciones.get(x, x) for x in v)
        lineas.append(f"- {etiqueta} → {v}{marca_nuevo if k in nuevos else ''}")
    return "\n".join(lineas)


_MESES = (
    "enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
    "septiembre", "octubre", "noviembre", "diciembre",
)


def _anios_que_le_quedan(recolectados: Dict[str, Any]) -> Optional[Tuple[int, int]]:
    """Cuántos años de colegio le quedan, incluido el que cursa · (mínimo, máximo).

    Es un rango y no un número porque depende de hasta qué grado llega su
    colegio, que no siempre sabemos: alguien de 11° termina este año si el
    colegio llega a once, y el próximo si llega a doce. Con el dato, el rango
    se cierra en un solo número. `None` si no está en colegio o falta el grado,
    o si los datos se contradicen (11° en un colegio que "llega a once" es
    válido; 12° en uno que llega a once no lo es, y no se adivina cuál está mal).
    """
    try:
        grado = int(str(recolectados.get("grade") or "").strip())
    except ValueError:
        return None
    if grado not in (9, 10, 11, 12):
        return None
    ultimo = str(recolectados.get("school_last_grade") or "").strip()
    if ultimo in ("11", "12"):
        if grado > int(ultimo):
            return None
        n = int(ultimo) - grado + 1
        return (n, n)
    # Sin saber hasta dónde llega el colegio: entre terminar en once y en doce.
    return (max(11 - grado + 1, 1), 12 - grado + 1)


def _bloque_momento(recolectados: Dict[str, Any], hoy: Optional[date] = None) -> str:
    """La fecha de hoy y lo que le queda de colegio, calculados en código.

    C-3 · Sprint 4 · En una prueba, el modelo escribió *"Con 16 años y
    graduándote en 2026 — perdón, en junio de 2028 — tienes tiempo real…"*. No
    sabía en qué fecha estaba (este bloque no existía) y hacía la cuenta de
    cabeza, a la vista. Es el mismo error que ya se corrigió con la edad (ver
    `_bloque_recolectado`): la aritmética de fechas se le da hecha.

    El AÑO de graduación NO se calcula: depende del calendario del colegio
    (A termina en noviembre, B en junio), que no preguntamos — sería otra
    pregunta más y la clienta ya se queja de que son muchas. Por eso se le dan
    los años escolares que le quedan, que sí se saben, y el prompt le prohíbe
    inventar un año o un mes que la persona no haya dicho.
    """
    hoy = hoy or date.today()
    lineas = [f"- Hoy es {hoy.day} de {_MESES[hoy.month - 1]} de {hoy.year}."]
    rango = _anios_que_le_quedan(recolectados)
    if rango is not None:
        minimo, maximo = rango
        if minimo == maximo:
            texto = "el que cursa ahora es el último" if minimo == 1 else (
                f"{minimo} años escolares, incluido el que cursa ahora"
            )
        else:
            texto = (
                f"entre {minimo} y {maximo} años escolares, incluido el que cursa "
                "ahora (depende de si su colegio llega a once o a doce, que no sabemos)"
            )
        lineas.append(f"- Años de colegio que le quedan → {texto}.")
    return "\n".join(lineas)


def _rotar_dentro_del_tramo(
    antes: List[str], ahora: List[str], recolectados: Optional[Dict[str, Any]] = None,
) -> List[str]:
    """Baja la pregunta sin responder, **pero sólo detrás de sus iguales**.

    La versión del bot comercial la mandaba al final de toda la cola, y aquí eso
    abre una trampa que apareció probándolo con JP: a *"¿qué quieres resolver?"*
    respondió *"saber si puedo vivir de esto"*, el extractor se abstuvo con razón
    (no mapeaba a ninguna opción), y `main_goal` —que es **obligatorio**— se fue
    al final detrás de diez preguntas opcionales.

    Consecuencia: la conversación **no podía cerrar nunca**. Seguía preguntando
    hasta agotar los 14 datos, que es exactamente el formulario que esto vino a
    reemplazar, y sin salida visible para la persona.

    Rotando dentro del tramo, un obligatorio cede el turno a otro obligatorio y
    nunca a uno opcional. Si es el único que queda en su tramo, se queda al
    frente y se vuelve a preguntar —reformulado, porque el modelo reacciona a lo
    que la persona acaba de decir—, que es mucho mejor que no terminar jamás.

    `recolectados` es opcional y sólo importa para `grade`: es obligatorio
    SOLO para un estudiante de colegio (`catalogo.OBLIGATORIO_SI_PERFIL`), y
    sin pasarle el perfil actual `catalogo.es_obligatorio` no tiene cómo
    saberlo — se degrada a mirar sólo `catalogo.OBLIGATORIOS`, que es
    exactamente el comportamiento de antes de que existiera la malla de 5
    rutas.
    """
    if not (antes and ahora and antes[0] == ahora[0]):
        return ahora

    cabeza = ahora[0]
    contexto = recolectados or {}
    obligatorio = catalogo.es_obligatorio(cabeza, contexto)
    tramo = [x for x in ahora[1:] if catalogo.es_obligatorio(x, contexto) == obligatorio]
    if not tramo:
        return ahora  # es el único de su tramo · insistir es lo correcto

    resto = [x for x in ahora[1:] if x not in tramo]
    return tramo + [cabeza] + resto


def _bloque_faltantes(pendientes: List[str]) -> str:
    """Lo que falta · **una sola pregunta destacada**, el resto como contexto.

    La primera versión le mostraba al modelo una lista numerada de seis
    pendientes, y probándolo con JP agrupó dos hechos en un mismo mensaje dos
    veces en seis turnos: *"¿cómo te gustaría estudiar? ¿te ves yéndote a otro
    país?"*. Es razonable — al ver seis preguntas trata de ser eficiente.

    Pedirlo en el prompt no basta: ya dice "una sola pregunta por mensaje" y aun
    así lo hizo. Es el mismo aprendizaje que dejó la repetición de preguntas en
    el bot comercial ("mejora el tono pero no alcanza").

    **No puede agrupar lo que no ve.** Se destaca una, y las demás van marcadas
    como "todavía no": le sirven para no cerrar antes de tiempo, no para
    preguntarlas.
    """
    if not pendientes:
        return "(nada · ya tienes todo lo necesario)"

    h = catalogo.get_hecho(pendientes[0])
    if h is None:
        return "(nada · ya tienes todo lo necesario)"

    marca = " · esto se pregunta, no se deduce" if pendientes[0] in catalogo.DUROS else ""
    lineas = [
        f"**Lo único que quieres averiguar ahora:** "
        f"{catalogo.que_averiguar(pendientes[0])}{marca}",
        "",
        # Antes iba aquí el texto literal de la pregunta del formulario, y el
        # modelo lo repetía tal cual: la conversación sonaba idéntica siempre,
        # sin importar lo que la persona hubiera contado. Eran las mismas
        # catorce frases en otro envase.
        "Formula tú la pregunta a partir de lo que acaba de contarte. Nada de "
        "frases prefabricadas: a quien te habló de dibujar se le pregunta por "
        "sus fortalezas de otra forma que a quien te habló de fútbol.",
        "",
        "Una sola pregunta. Si metes dos en el mismo mensaje, esto vuelve a ser "
        "un formulario.",
    ]

    despues = [catalogo.que_averiguar(x) for x in pendientes[1:4]]
    if despues:
        lineas += ["", "Queda para más adelante — **no lo preguntes todavía**:"]
        lineas += [f"- {x}" for x in despues]
    return "\n".join(lineas)


# S5-04 · Sprint 5 (2026-11-26) · sugerirle carreras temprano.
#
# Antes el onboarding no sugería nada: recogía el perfil y mandaba a los tests.
# Las carreras que Sandra vio en la validación del 26-11 (en el turno ~20) las
# improvisó el modelo. JP: *"Empezar a dar recomendaciones de carrera más
# rápido"*. Sandra: *"en el bot anterior sí me recomendó algunas cosas en ese
# perfilamiento antes de hacer estos test"*. Verónica también lo pidió.
#
# Con dos de estos cuatro datos ya hay con qué decir algo con sentido, siempre
# como primera idea que los tests afinan. Pedir más es volver al interrogatorio
# del que se quejan; pedir menos es adivinar.
VOCACIONALES = ("voice_passion", "voice_strengths", "voice_hobbies", "voice_experience")
MIN_VOCACIONALES_PARA_SUGERIR = 2
# Respaldo · probándolo, en una de tres conversaciones el extractor guardó un
# solo dato vocacional (el resto quedó en respuestas que no mapeaban limpio) y
# la sugerencia nunca llegó. Si la persona ya respondió esto y hay al menos un
# dato vocacional, se sugiere igual: esperar más es lo que se reportó.
RESPUESTAS_PARA_SUGERIR_IGUAL = 5

_QUE_SUGERIR_POR_RUTA = {
    # 9°: tiene 13-15 años y la clienta pide "nada de presión". Áreas antes que
    # nombres de carrera, para no sonar a que tiene que decidir ya.
    catalogo.RUTA_GRADO_9: "2 o 3 áreas o tipos de carrera (no hace falta el nombre exacto de una carrera)",
    catalogo.RUTA_PROFESIONAL: "2 a 4 caminos concretos: carreras, especializaciones o roles",
}
_QUE_SUGERIR_DEFAULT = "2 a 4 carreras concretas, con el nombre con que se estudian en una universidad"


def _hay_para_sugerir(recolectados: Dict[str, Any], respuestas: int) -> bool:
    """¿Ya hay con qué sugerir carreras? · `respuestas` = mensajes de la persona."""
    conocidos = [k for k in VOCACIONALES if recolectados.get(k) not in (None, "", [], {})]
    return len(conocidos) >= MIN_VOCACIONALES_PARA_SUGERIR or (
        bool(conocidos) and respuestas >= RESPUESTAS_PARA_SUGERIR_IGUAL
    )


def toca_sugerir(antes: Dict[str, Any], ahora: Dict[str, Any], respuestas: int) -> bool:
    """¿Este es EL turno de sugerir carreras? · una sola vez, cuando se cruza el umbral.

    La primera versión dejaba el bloque activo todos los turnos con un "si
    todavía no le sugeriste…" y que el modelo decidiera. Probándolo, lo ignoraba:
    "Lo que sigue" le pedía al mismo tiempo el objetivo o el año, y elegía eso.
    En el último turno además chocaba con "cierra sin preguntas" y terminaba
    haciendo una pregunta cualquiera. El momento lo decide el código: el turno en
    que se junta lo suficiente por primera vez, y ese turno no lleva otra pregunta.
    """
    return _hay_para_sugerir(ahora, respuestas) and not _hay_para_sugerir(antes, respuestas - 1)


def _bloque_sugerencia(recolectados: Dict[str, Any]) -> str:
    """La instrucción de sugerir carreras en ESTE mensaje."""
    que = _QUE_SUGERIR_POR_RUTA.get(catalogo.ruta(recolectados), _QUE_SUGERIR_DEFAULT)
    return (
        "## En este mensaje le sugieres carreras\n\n"
        "Ya sabes lo suficiente de lo que le gusta y en qué es bueno. **En este "
        f"mensaje, sugiérele {que}** que conecten con lo que te contó, cada una con "
        "media frase de por qué encaja con algo que te dijo. Dile que es una primera "
        "idea y que los tests la van a afinar. Termina preguntándole cuál le llama la "
        "atención o cuál descartaría: esa es tu única pregunta. Este mensaje puede ser "
        "más largo que los demás."
    )


# S5-05 · tope de la conversación. Si un dato blando (lo que le gusta, en qué es
# bueno) no termina de quedar registrado —el extractor se abstiene ante la duda,
# a propósito—, el obligatorio no se llena y la conversación no cerraba nunca:
# probándolo, se fue a 18 mensajes charlando de carreras. Con los datos duros
# completos, lo blando ya está en la conversación; insistir es el interrogatorio
# del que se queja el cliente.
MAX_RESPUESTAS = 14
_DUROS_PARA_TOPE = ("life_stage", "grade", "birthdate")


def _listo(recolectados: Dict[str, Any], respuestas: int) -> bool:
    """¿Se puede cerrar? · lo del catálogo, o el tope con los datos duros completos."""
    if catalogo.listo_para_cerrar(recolectados):
        return True
    duros = [k for k in _DUROS_PARA_TOPE if catalogo.aplica(k, recolectados)]
    return respuestas >= MAX_RESPUESTAS and bool(recolectados.get("life_stage")) and all(
        recolectados.get(k) not in (None, "", [], {}) for k in duros
    )


def _bloque_cierre(recolectados: Dict[str, Any], pendientes: List[str], listo: bool = False) -> str:
    if not (listo or catalogo.listo_para_cerrar(recolectados)):
        return ""
    return (
        "## Ya puedes cerrar\n\n"
        "Tienes lo necesario. Cierra en tu próximo mensaje: dile en una o dos "
        "frases lo que entendiste de él —con sus palabras, no con etiquetas, y sin "
        "arrancar con \"Entiendo\" ni \"Perfecto\"—, "
        # S5-04 · el cierre no puede irse sin carreras: es lo que vino a buscar.
        "recuérdale las carreras que le sugeriste (las que le llamaron la atención, "
        "si te dijo) o, si todavía no le sugeriste ninguna, sugiérele 2 o 3 ahora "
        "como primera idea, y dile que el siguiente paso son los tests para "
        "afinarlas. No hagas más preguntas."
    )


#: Con qué abre cuando ya sabemos algo de la persona.
#
# Antes NO existía: `primer_mensaje()` devolvía siempre `SALUDO`, que pregunta
# la etapa, aunque `GET /onboarding-chat/inicio` **acabara de calcular** que ya
# la sabía. El endpoint leía los hechos conocidos y los ignoraba para el saludo:
# el defecto #1 del `backend/CLAUDE.md`, con el dato a dos líneas de distancia.
#
# A quién le pasaba: a cualquiera que dejara la conversación a medias y volviera
# —que es lo normal en un chico de 16 años— y a quien venía del formulario
# viejo. Hopper abría preguntándole algo que ya le había contestado, que es la
# forma más rápida de que alguien deje de creer que lo estás escuchando.
SALUDO_RETOMA = (
    "¡Hola de nuevo! Soy Hopper. Ya tengo parte de lo que me contaste, así que "
    "no te voy a repetir lo mismo.\n\n{pregunta}"
)

#: Y cuando ya no falta nada · no se inventa una pregunta por llenar el turno.
SALUDO_COMPLETO = (
    "¡Hola de nuevo! Soy Hopper. Ya tengo lo que necesitaba para orientarte. "
    "Si quieres contarme algo más, dímelo; si no, sigamos."
)


# B-7 · Sprint 4 · quien llega del bot gratuito ya contó algunas cosas, pero
# todavía no ha conversado con Hopper: acaba de ver la bienvenida (C-1), así que
# no se le saluda otra vez ni se le dice "de nuevo". Solo se le reconoce lo que
# ya dijo y se sigue con lo que falta.
SALUDO_DESDE_BOT = (
    "Ya me contaste algunas cosas en el perfil gratis, así que no te las voy a "
    "repetir.\n\n{pregunta}"
)

# 2026-12-15 · JP, con el cliente: el chat debe venir precargado con el
# entregable inicial. Dice lo que ya sabe y para qué sigue la conversación;
# antes solo avisaba que no iba a repetir.
SALUDO_CON_PERFIL = (
    "Esto es lo que ya sé de ti por tu perfil gratis: te llama la atención {zona} "
    "y te importa {motor}.{meta}\n\n"
    "Ahora vamos a afinarlo conversando. Cuando termine, te digo qué test te "
    "conviene hacer primero.\n\n{pregunta}"
)

# A quien llegó por el enlace de su papá o mamá. Lo de la familia es una opinión
# sobre él: se le dice de dónde salió y que lo que manda es lo que él cuente.
SALUDO_DE_FAMILIA = (
    "Tu familia hizo la primera parte y me contó cómo te ve: cree que te llama la "
    "atención {zona}. Pero esto se trata de ti, así que quiero oírlo con tus "
    "palabras. Si lo ves distinto, dímelo.\n\n{pregunta}"
)

#: Con qué se abre a quien ya trae el perfil gratis: algo suyo, no un dato de
#: ficha. Antes lo primero que leía era "¿En qué año naciste?".
_PRIMERO_CON_PERFIL = ("voice_passion", "voice_strengths")


def _saludo_con_perfil(perfil: Dict[str, Any], pregunta: str) -> Optional[str]:
    """El saludo sobre el perfil gratis · None si trae un código que no conocemos."""
    from app.services.bot_gratuito_traspaso import NOMBRE_META, NOMBRE_MOTOR, NOMBRE_ZONA

    zona, motor = NOMBRE_ZONA.get(perfil.get("spark")), NOMBRE_MOTOR.get(perfil.get("motor"))
    if not zona or not motor:
        return None
    if perfil.get("de") == "familia":
        return SALUDO_DE_FAMILIA.format(zona=zona, pregunta=pregunta)
    meta = NOMBRE_META.get(perfil.get("meta"))
    extra = f" Y viniste a {meta}." if meta else ""
    # Lo que escribió, en sus palabras. Sin esto, quien acababa de escribir
    # "biología y química" leía enseguida "¿qué te interesa? Puede ser una materia".
    materias = " ".join(str(perfil.get("materias") or "").split())[:120]
    if materias:
        extra += f" También me dijiste que te gusta: {materias}."
        # La frase del catálogo queda entera: el extractor la reconoce por ella.
        if pregunta.startswith("¿Qué te gusta"):
            pregunta = "Además de lo que ya me contaste, ¿q" + pregunta[2:]
    return SALUDO_CON_PERFIL.format(zona=zona, motor=motor, meta=extra, pregunta=pregunta)


def _bloque_perfil_gratis(perfil: Optional[Dict[str, Any]]) -> str:
    """Lo que eligió antes de conversar · para afinarlo, no para repetirlo."""
    from app.services.bot_gratuito_traspaso import (
        NOMBRE_BUSCA, NOMBRE_META, NOMBRE_MOTOR, NOMBRE_ZONA,
    )

    if not perfil:
        return ""
    zona, motor = NOMBRE_ZONA.get(perfil.get("spark")), NOMBRE_MOTOR.get(perfil.get("motor"))
    if perfil.get("de") == "familia":
        datos = [f"su familia cree que le llama la atención {zona}" if zona else None,
                 f"y que le importa {motor}" if motor else None]
        regla = (
            "Es la opinión de su familia, no la suya: no la des por cierta. Si lo que te "
            "cuenta es distinto, vale lo que te cuente."
        )
    else:
        datos = [
            f"le llama la atención {zona}" if zona else None,
            f"le importa {motor}" if motor else None,
            f"vino a {NOMBRE_META[perfil['meta']]}" if perfil.get("meta") in NOMBRE_META else None,
            NOMBRE_BUSCA.get(perfil.get("busca")),
        ]
        regla = (
            "Ya lo vio en pantalla y tú se lo recordaste al abrir: no se lo repitas ni se lo "
            "vuelvas a preguntar. Úsalo para que tus preguntas lo afinen."
        )
    lista = "; ".join(d for d in datos if d)
    if not lista:
        return ""
    return f"\n\n**Antes de conversar contigo hizo un perfil corto:** {lista}. {regla}"


def primer_mensaje(
    recolectados: Optional[Dict[str, Any]] = None, *, desde_bot: bool = False,
    perfil: Optional[Dict[str, Any]] = None,
) -> str:
    """Con qué abre la conversación · no lo genera el modelo.

    Es la primera frase que un estudiante lee del producto, y dejarla al modelo
    la volvería distinta en cada sesión y difícil de revisar por la clienta, que
    revisa la copy. Por eso las tres variantes son texto fijo y la pregunta sale
    del catálogo, no de una generación.

    `recolectados` es lo que ya sabemos de la persona. Sin él se comporta como
    siempre —abre pidiendo la etapa— y por eso el parámetro es opcional: los
    call-sites viejos siguen funcionando igual.
    """
    conocidos = {k: v for k, v in (recolectados or {}).items()
                 if v not in (None, "", [], {})}
    if not conocidos:
        return SALUDO

    pendientes = catalogo.faltantes(conocidos)
    if not pendientes:
        return SALUDO_COMPLETO

    con_perfil = desde_bot and bool(perfil)
    siguiente = pendientes[0]
    if con_perfil:
        siguiente = next((i for i in _PRIMERO_CON_PERFIL if i in pendientes), siguiente)
    h = catalogo.get_hecho(siguiente)
    pregunta = h.pregunta_typeform if h else catalogo.que_averiguar(siguiente)
    if con_perfil:
        saludo = _saludo_con_perfil(perfil, pregunta)
        if saludo:
            return saludo
    if desde_bot:
        return SALUDO_DESDE_BOT.format(pregunta=pregunta)
    return SALUDO_RETOMA.format(pregunta=pregunta)


_SIN_DINERO = (
    "\n\n**No le preguntas por dinero.** No lo sabe y no le corresponde: eso lo "
    "hablan sus papás con el asesor. Si él lo menciona, lo recibes sin ahondar."
)

# Las 5 rutas de la malla completa (Cimientos, migración 067). Antes esto eran
# dos bloques —colegio y profesional—; la malla le pide cosas distintas a un
# chico de 9° que a uno de 12°, y meterlos en el mismo "colegio" era perder
# justo la diferencia que el cliente pidió: un chico de 13 años necesita un
# tono sin presión, uno de 12° necesita acompañamiento de ejecución.
#
# Cada bloque es SOBRE TODO tono — de qué se habla y de qué no — no una lista
# de preguntas: cuáles preguntas se activan ya lo decide `SOLO_SI_RUTA` en el
# catálogo, esto es cómo *se siente* hablar con cada uno.
_BLOQUE_POR_RUTA = {
    catalogo.RUTA_GRADO_9: (
        "Está en noveno, tiene entre 13 y 15 años, y esto es apenas el arranque "
        "de la conversación sobre su futuro — no el final. **Nada de presión "
        "por decidir.** Tu tono es curioso y ligero: se trata de que se conozca, "
        "no de que resuelva su carrera hoy.\n\n"
        # S5-05 · "qué haría si nadie le calificara" era otra pregunta abstracta
        # para un chico de 13 años; se cambia por algo de su día a día.
        "Pregúntale por lo que le gusta del colegio, a quién admira, qué hace "
        "los fines de semana. Todavía no tiene sentido hablarle de "
        "universidades ni de aplicaciones — eso está a años, y mencionarlo "
        "ahora es la misma prisa que un formulario de admisión." + _SIN_DINERO
    ),
    catalogo.RUTA_GRADO_10: (
        "Está en décimo, empezando a sentir que se acerca el momento de elegir "
        "— sin estar ahí todavía. Es un tono intermedio: ya puedes preguntarle "
        "qué materias le gustaría profundizar o qué le pone nervioso de la "
        "decisión, pero sigue siendo exploración, no plan de acción.\n\n"
        "Si te cuenta que le da ansiedad no saber qué quiere, no lo apures a "
        "resolverlo — acompáñalo a nombrarlo." + _SIN_DINERO
    ),
    catalogo.RUTA_GRADO_11: (
        "Está en once. En un colegio de calendario colombiano estándar este es "
        "su último año; en uno bilingüe, IB o americano puede quedarle uno más "
        "— tú no lo sabes todavía, así que no des por hecho cuál de los dos es. "
        "Aquí sí empieza lo concreto: carreras que tiene en mente, si ya "
        "presentó PSAT o SAT, si ha visitado universidades. Puedes hablar de "
        "aplicar y de plazos, pero **nunca prometas que algo va a pasar** — "
        "no sabes cupos ni fechas de nadie." + _SIN_DINERO
    ),
    catalogo.RUTA_GRADO_12: (
        "Está en doce — el último año de un colegio que llega hasta ahí (IB, "
        "americano, bilingüe). Ya no es exploración: es **ejecución**. Puede "
        "estar aplicando ahora mismo o a punto de hacerlo, con fechas límite "
        "reales encima. Pregúntale si ya aplicó y con qué puntajes cuenta, y "
        "trátalo como a alguien que está EN la decisión, no acercándose a "
        "ella.\n\n"
        "El acompañamiento aquí es distinto: menos '¿qué te gustaría?' y más "
        "'¿cómo vas?'. Sigue sin ser quien paga, así que el dinero se recibe si "
        "lo menciona, no se pregunta." + _SIN_DINERO
    ),
    catalogo.RUTA_PROFESIONAL: (
        "Ya está en la universidad o ya pasó por ella: puede estar cursando "
        "una carrera, recién graduado, trabajando, o buscando cambiar de "
        "rumbo. No está decidiendo por primera vez — trae recorrido, y a "
        "veces desencanto con lo que eligió.\n\n"
        "Pregúntale por lo que ya vivió, no por lo que imagina: qué ha "
        "estudiado o trabajado, qué le sirvió de eso y qué no. Tratarlo como "
        "a un chico de 16 es la forma más rápida de perderlo.\n\n"
        "**Con él el dinero sí se habla.** Es quien decide y por lo general "
        "quien paga, así que puedes preguntarle por su presupuesto con "
        "naturalidad. Si no lo tiene claro, lo recibes y sigues."
    ),
}

# Fallback genérico cuando se sabe el perfil (colegio) pero todavía no el
# grado — o cuando ni siquiera se sabe el perfil. Es el mismo bloque de dos
# vías que existía antes de la malla de 5 rutas: sigue siendo lo correcto
# mientras la ruta exacta no se pueda derivar, por el mismo criterio
# conservador que usa `ruta()` — ruta desconocida no se adivina.
_BLOQUE_COLEGIO_GENERICO = (
    "Es un estudiante de colegio, de 9° en adelante, y está frente a la "
    "decisión más grande que ha tomado. Todavía no sabes en qué grado exacto "
    "está, así que no le des un tono de urgencia ni de años por delante: "
    "pregúntaselo pronto, porque de eso depende cómo seguir la conversación."
    + _SIN_DINERO
)

_BLOQUE_SIN_ETAPA = (
    "Todavía no sabes en qué etapa está: puede ser un estudiante de colegio "
    "o alguien que ya pasó por la universidad. Hasta saberlo no des por "
    "hecha su edad ni su experiencia, y no le preguntes por dinero."
)


def _bloque_perfil(recolectados: Dict[str, Any]) -> str:
    """Con quién está hablando · el prompt ya no lo da por hecho.

    Venía clavado en el prompt que la persona tenía "entre 15 y 19 años". Para
    un profesional que ya se graduó eso no es un matiz de tono: le hace hablar
    como si estuviera decidiendo por primera vez, y le prohibe tocar el dinero
    —que en su caso sí le corresponde, porque es quien paga—.

    Ahora hay 5 rutas (malla completa, Cimientos) en vez de 2 perfiles: un
    chico de 9° (tono amigable, sin presión) no recibe el mismo trato que uno
    de 12° (ejecución, fechas límite) ni que un adulto. Mientras la ruta no se
    pueda derivar —porque falta `life_stage`, o porque es colegio pero falta
    `grade`— el bloque lo dice en vez de inventarlo: adivinar sale más caro
    que preguntar.
    """
    r = catalogo.ruta(recolectados)
    if r is not None:
        return _BLOQUE_POR_RUTA[r]

    if catalogo.perfil(recolectados) == catalogo.PERFIL_COLEGIO:
        return _BLOQUE_COLEGIO_GENERICO

    return _BLOQUE_SIN_ETAPA


# S5-04 · red de seguridad contra el voseo.
#
# El prompt ya lo prohíbe ("nunca dibujás, resolvés, querés") y aun así, probando
# S5-04 con el modelo real, salió en 2 de 13 conversaciones ("¿Qué hacés con
# números…?", "me contás", "de vos"). El producto es para Colombia; el cliente ya
# lo había marcado. Pedirlo más fuerte en el prompt "mejora el tono pero no
# alcanza" (la lección de este repo), así que se revisa la salida.
#
# Lista de formas conocidas y no una regla general: "estás", "además", "inglés"
# terminan igual y son correctas. Ante una de estas, se pide reescribir al tú.
_VOSEO = re.compile(
    r"\b(vos|querés|tenés|podés|sabés|hacés|decís|sentís|contás|usás|encontrás|"
    r"esperás|pensás|imaginás|preferís|elegís|venís|salís|vivís|escribís|"
    r"necesitás|buscás|llamás|trabajás|estudiás|disfrutás|gustás|ayudás|"
    r"contame|decime|mirá|fijate|pensá|imaginate|sentite)\b",
    re.IGNORECASE,
)


def _sin_voseo(texto: str, *, session_id: str, db: Optional[DBSession]) -> str:
    """Si el texto trae voseo, lo reescribe al tú · ante cualquier fallo, el original."""
    if not texto or not _VOSEO.search(texto):
        return texto
    corregido, meta = call_claude_chat(
        [{"role": "user", "content": (
            "Reescribe este mensaje cambiando el voseo por tuteo de español neutro "
            "(\"querés\" → \"quieres\", \"vos\" → \"tú\", \"contame\" → \"cuéntame\"). "
            "No cambies nada más: ni el contenido, ni el formato, ni el largo. "
            "Responde solo con el mensaje reescrito.\n\n" + texto
        )}],
        system="Corriges textos al español neutro con tuteo, sin cambiar nada más.",
        session_id=session_id, feature=FEATURE,
        # Costos · cambiar formas verbales es mecánico: modelo de extracción.
        model=get_settings().ai_model_extraccion,
    )
    if db is not None:
        record_ai_usage(
            db, provider="anthropic", model=meta.get("model"), feature=FEATURE,
            tokens_input=meta.get("tokens_input"), tokens_output=meta.get("tokens_output"),
            latency_ms=meta.get("latency_ms"),
        )
    if not corregido or _VOSEO.search(corregido):
        logger.warning("onboarding · no se pudo quitar el voseo", extra={"session_id": session_id})
        return corregido or texto
    return corregido


def responder(
    mensaje: str,
    historial: List[Dict[str, str]],
    recolectados: Dict[str, Any],
    *,
    session_id: str,
    db: Optional[DBSession] = None,
    perfil_gratis: Optional[Dict[str, Any]] = None,
) -> Tuple[str, Dict[str, Any], bool]:
    """Procesa un turno.

    Returns:
        (respuesta, recolectados_actualizados, listo_para_cerrar).
        `recolectados_actualizados` es un dict NUEVO · quien llama decide si lo
        persiste, y así un fallo a mitad de turno no deja el estado a medias.
    """
    # 1 · Qué dijo · lo nuevo pisa lo viejo, que es cómo funcionan las
    # correcciones ("no, en realidad estoy en décimo").
    nuevos, descartados = extraer(
        mensaje, recolectados, session_id=session_id, db=db, catalogo=catalogo,
        pregunta_previa=_ultima_pregunta_del_bot(historial),
    )
    # Costos (2026-11-27) · "Colegio" a secas. El catálogo distingue 9°-10° de
    # 11° y la respuesta no alcanza para elegir: Sonnet a veces lo guardaba,
    # Haiku (el extractor ahora) se abstiene. Sin etapa, Hopper la volvía a
    # preguntar — lo mismo que arregló S5-01. Se guarda provisional como colegio
    # y el grado la corrige después (`_etapa_desde_grado`), que es obligatorio
    # para colegio y se pregunta enseguida.
    if not recolectados.get("life_stage") and "life_stage" not in nuevos and _dice_colegio(mensaje):
        nuevos["life_stage"] = "high_school_early"

    # S5-01 · si llegó el grado, la etapa sale de él (ver `ETAPA_POR_GRADO`).
    # Se calcula ANTES del filtro de abajo: con la etapa ya puesta, el grado y
    # el año de nacimiento dejan de verse como "datos que no le aplican".
    combinados = _etapa_desde_grado({**recolectados, **nuevos})
    if combinados.get("life_stage") != recolectados.get("life_stage"):
        nuevos["life_stage"] = combinados["life_stage"]

    # C-4 · Sprint 4 · un dato que no corresponde a su etapa no se guarda: con
    # una estudiante de 11°, "me gustan la biología y la química" terminaba como
    # `g9_materias_favoritas`, un hecho que solo existe para 9° y que nadie lee
    # para 11°. Mismo criterio de `aplica()` con el que no se le pregunta.
    #
    # S5-01 · pero SÓLO cuando ya se sabe la etapa. Con la etapa desconocida,
    # `aplica()` devuelve False para todo lo de colegio, y este filtro tiraba el
    # año de nacimiento que la persona acababa de dar: se le volvía a preguntar
    # (a Sandra, tres veces). "No sé si le aplica" no es "no le aplica".
    def _descartar(k: str) -> bool:
        if k in catalogo.SOLO_PERFIL and catalogo.perfil(combinados) is None:
            return False
        return not catalogo.aplica(k, combinados)

    no_aplican = [k for k in list(nuevos) if _descartar(k)]
    for k in no_aplican:
        nuevos.pop(k, None)
    if no_aplican:
        descartados = list(descartados or []) + no_aplican
    actualizados = {**recolectados, **nuevos}

    if descartados:
        logger.info(
            "onboarding · hechos descartados por el extractor",
            extra={"session_id": session_id, "descartados": descartados},
        )

    # Qué falta, y si el bot ya preguntó por lo primero sin obtener respuesta,
    # eso baja: se retoma más adelante, cuando la conversación dé pie.
    #
    # La condición es que la persona **ya haya hablado antes**, no que exista
    # historial: el historial arranca con el saludo, que pregunta por lo que le
    # apasiona. Contándolo, en el primer turno el código creía que ya se había
    # preguntado por la etapa de vida sin obtener respuesta, y la mandaba al
    # final — así que el campo más importante para filtrar (`life_stage`, que
    # decide si se le ofrecen maestrías a alguien de 11°) quedaba postergado
    # SIEMPRE, en toda conversación.
    ya_hablo = any(t.get("role") == "user" for t in (historial or []))
    pendientes = _rotar_dentro_del_tramo(
        catalogo.faltantes(recolectados) if ya_hablo else [],
        catalogo.faltantes(actualizados),
        actualizados,
    )

    # S5-04 · quién manda en este turno: el cierre, la sugerencia o "Lo que sigue".
    # Nunca dos a la vez: con órdenes que chocan, el modelo elige mal.
    respuestas = sum(1 for t in (historial or []) if t.get("role") == "user") + 1
    listo = _listo(actualizados, respuestas)
    sugerir = not listo and toca_sugerir(recolectados, actualizados, respuestas)

    # Costos (2026-11-27) · las reglas de Hopper (arriba de la marca del prompt)
    # son idénticas en cada turno y van cacheadas; abajo va lo de este turno.
    system_fijo, plantilla = partir_prompt(load_prompt(PROMPT_NAME))
    system = (
        plantilla.replace(
            "{perfil}", _bloque_perfil(actualizados) + _bloque_perfil_gratis(perfil_gratis))
        .replace("{momento}", _bloque_momento(actualizados))
        .replace("{recolectado}", _bloque_recolectado(actualizados, set(nuevos)))
        # S5-04 · con todo lo necesario, "Lo que sigue" se vacía. Antes convivía
        # con "Ya puedes cerrar · No hagas más preguntas" y le marcaba un dato
        # opcional para preguntar: probándolo, Hopper elegía preguntar y la
        # conversación no cerraba (ni retomaba las carreras sugeridas).
        .replace("{faltantes}", (
            "(en este mensaje no preguntas nada de esta lista · ver \"En este mensaje "
            "le sugieres carreras\", más abajo)"
        ) if sugerir else _bloque_faltantes([] if listo else pendientes))
        .replace("{sugerencia}", _bloque_sugerencia(actualizados) if sugerir else "")
        .replace("{cierre}", _bloque_cierre(actualizados, pendientes, listo))
        # S5-08 · en qué idioma contestar este turno (ver `idioma_sostenido`).
        .replace("{idioma}", _bloque_idioma(historial, mensaje))
    )

    recortado = list(historial or [])[-MAX_HISTORIAL:]
    mensajes = [{"role": t["role"], "content": t["content"]} for t in recortado]
    # S5-04 · en los dos turnos que deciden la conversación, la orden se repite
    # pegada al último mensaje. Probándolo, aun con el momento decidido en código,
    # el modelo a veces seguía de largo: la instrucción vivía al final de un
    # system prompt largo y otras partes la tapaban (preguntó el año de nacimiento
    # en el turno de sugerir; cerró con una pregunta). Esta nota va SÓLO en la
    # copia que se le manda al modelo: el historial que guarda el front, y que la
    # persona ve, lleva su mensaje tal cual lo escribió.
    nota = ""
    if listo:
        nota = ("Este es tu mensaje de cierre: sigue \"Ya puedes cerrar\". Sin "
                "preguntas.")
    elif sugerir:
        nota = ("En este mensaje le sugieres carreras: sigue \"En este mensaje le "
                "sugieres carreras\". No preguntes ningún otro dato.")
    contenido = mensaje if not nota else (
        f"{mensaje}\n\n[Nota del sistema para ti, no la menciones ni la cites: {nota}]"
    )
    mensajes.append({"role": "user", "content": contenido})

    respuesta, meta = call_claude_chat(
        mensajes, system=system, system_fijo=system_fijo,
        session_id=session_id, feature=FEATURE,
    )

    if db is not None:
        record_ai_usage(
            db,
            provider="anthropic",
            model=meta.get("model"),
            feature=FEATURE,
            tokens_input=meta.get("tokens_input"),
            tokens_output=meta.get("tokens_output"),
            latency_ms=meta.get("latency_ms"),
        )

    if not respuesta:
        # Los hechos extraídos SÍ se conservan aunque la respuesta falle: la
        # persona ya dijo lo que dijo y perderlo la obliga a repetirse.
        logger.warning(
            "onboarding conversacional sin respuesta del modelo",
            extra={"session_id": session_id,
                   "error_kind": meta.get("error_kind")},
        )
        return MENSAJE_FALLBACK, actualizados, listo

    respuesta = _sin_voseo(respuesta, session_id=session_id, db=db)

    # S5-21 · las carreras que sugirió quedan guardadas. Antes solo vivían en el
    # texto del chat (cuyo historial está en el navegador): el inicio no podía
    # mostrarlas y el estudiante —gratis sobre todo— perdía lo único de valor
    # que se llevó. Son los nombres que Hopper pone en negrita al sugerir
    # (el prompt lo pide así); con menos de dos no se toma como sugerencia.
    if sugerir or listo:
        carreras = carreras_en_negrita(respuesta)
        if len(carreras) >= 2 or (carreras and recolectados.get(CLAVE_CARRERAS)):
            actualizados = {**actualizados, CLAVE_CARRERAS: carreras}
    return respuesta, actualizados, listo


CLAVE_CARRERAS = "carreras_sugeridas"
# El nombre empieza con letra: sin eso, en "**A**: x **Economía**" se tomaba
# como "nombre" el pedazo ENTRE dos negritas (": x") — lo atrapó la prueba.
_NEGRITA = re.compile(r"\*\*([A-Za-zÁÉÍÓÚÑÜáéíóúñü][^*\n]{2,59})\*\*")


def carreras_en_negrita(texto: str, maximo: int = 6) -> List[str]:
    """Los nombres en **negrita** de un mensaje de Hopper, sin repetir, en orden."""
    vistas: List[str] = []
    for m in _NEGRITA.finditer(texto or ""):
        nombre = m.group(1).strip().rstrip(":").strip()
        if nombre and nombre.lower() not in (v.lower() for v in vistas):
            vistas.append(nombre)
    return vistas[:maximo]


def a_onboarding_answers(recolectados: Dict[str, Any]) -> Dict[str, Any]:
    """Lo recolectado, en el formato que guarda `PUT /me/onboarding`.

    **El año de nacimiento se convierte a `YYYY-12-31`**, igual que hacía el
    formulario, y esa fecha no es un detalle: el 31 de diciembre da la edad
    mínima posible para ese año, así que ante la duda la persona se clasifica
    como **menor** y se le pide consentimiento parental. Nunca al revés. Usar
    enero 1 invertiría exactamente esa garantía.

    PENDIENTE fuera del alcance de este archivo: esto deja `grade`,
    `school_reported_last_grade` y `school_reported_accreditation` en
    `User.onboarding_answers` (JSON) — que es lo que ya leen `cv_pdf_service`,
    `pdf_service` y `dossier_service` (leían de un campo que nadie escribía;
    ahora sí lo escribe). Falta el otro lado: copiar esos mismos valores a las
    columnas TIPADAS `User.grade` (int) / `User.school_reported_last_grade` /
    `User.school_reported_accreditation` que trajo Cimientos (migración 067).
    Eso vive en `_persistir()` (`app/api/v1/onboarding_chat.py`) y
    `_sync_onboarding_to_user_columns()` (`app/api/v1/auth.py`) — archivos que
    no son de este agente; mismo patrón que ya hace ese código con
    `birthdate` → `user.birthdate`.
    """
    fuera = catalogo.a_onboarding_answers(recolectados)
    # S5-21 · no es un hecho del catálogo (no se le pregunta): viaja aparte.
    if recolectados.get(CLAVE_CARRERAS):
        fuera[CLAVE_CARRERAS] = list(recolectados[CLAVE_CARRERAS])

    anio = fuera.get("birthdate")
    if isinstance(anio, int):
        fuera["birthdate"] = f"{anio:04d}-12-31"
    elif isinstance(anio, str) and anio.isdigit() and len(anio) == 4:
        fuera["birthdate"] = f"{anio}-12-31"

    return fuera
