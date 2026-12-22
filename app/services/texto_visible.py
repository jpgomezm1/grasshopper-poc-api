"""Textos del catálogo tal como los ve el estudiante · auditoría UI/UX 2026-11-29.

El catálogo viene del Excel de la agencia y de un importador del POC, y trae
tres cosas que no deben llegar a la pantalla:

  * **La marca vieja.** Las 2.508 descripciones generadas por
    `scripts/build_programs_from_catalog.py` dicen "institución del catálogo
    oficial de Grasshopper en Spain" y "se confirman con tu advisor".
  * **El país en inglés** ("Spain", "USA", "UK", "International").
  * **El tipo de programa en inglés** al inicio del nombre compuesto
    ("Undergraduate · Wilson College", "High School · …").

No se reescribe la base: el dato es del cliente y se vuelve a importar. Se
limpia en la capa que lo presenta (`/ofertas`, las rutas y las
recomendaciones guardadas), con la misma función para todas, para que una
pantalla no diga "Reino Unido" y la de al lado "UK".
"""
from __future__ import annotations

import re
from typing import Iterable, List, Optional

from app.services.lugares import pais_canonico

# Lo que hay en la columna de país y no es un país (ver `lugares.py`).
_NO_PAISES = {
    "international": "Varios destinos",
    "internacional": "Varios destinos",
    "varios destinos": "Varios destinos",
    "asia": "Asia",
}


def pais_visible(pais: Optional[str]) -> str:
    """El nombre en español de un país del catálogo, o el texto tal cual."""
    texto = (pais or "").strip()
    if not texto:
        return ""
    canonico = pais_canonico(texto)
    if canonico:
        return canonico.nombre
    return _NO_PAISES.get(texto.lower(), texto)


def paises_visibles(paises: Optional[Iterable[str]]) -> List[str]:
    vistos: List[str] = []
    for p in paises or []:
        v = pais_visible(p)
        if v and v not in vistos:
            vistos.append(v)
    return vistos


# Prefijos del nombre compuesto que llegan en inglés. Solo los genéricos: los
# nombres propios de un programa ("Foundation Certificate", "Pathway") se dejan,
# porque así los vende la agencia y así aparecen en la web de la institución.
_PREFIJOS = {
    "undergraduate": "Pregrado",
    "bachelor": "Pregrado",
    "high school": "Bachillerato",
    "high school (bachillerato)": "Bachillerato",
    "high school aged 14+": "Bachillerato (desde los 14 años)",
    "graduate degrees": "Posgrado",
    "graduate programs": "Posgrado",
    "undergraduate and graduate programs": "Pregrado y posgrado",
    "internships": "Prácticas",
}
# "Todos los programas · X" no dice nada: el nombre queda solo con la institución.
_PREFIJOS_VACIOS = {"todos los programas"}


def nombre_de_programa(nombre: Optional[str]) -> str:
    """Nombre visible de una oferta: sin saltos de línea ni prefijos en inglés."""
    texto = (nombre or "").strip()
    if not texto:
        return texto
    # Hay celdas del Excel con viñetas y saltos ("Pasantías\n- Ciclo Formativo…").
    texto = re.sub(r"\s*\n\s*-\s*", ", ", texto)
    texto = re.sub(r"\s*\n\s*", " ", texto)
    if " · " in texto:
        prefijo, resto = texto.split(" · ", 1)
        clave = prefijo.strip().lower()
        if clave in _PREFIJOS_VACIOS and resto.strip():
            return resto.strip()
        if clave in _PREFIJOS:
            return f"{_PREFIJOS[clave]} · {resto.strip()}"
    return texto


_DESCRIPCION_GENERADA = re.compile(
    r"^(?P<inst>.+?) es una institución del catálogo oficial de Grasshopper en "
    r"(?P<lugar>.*?)\. Programas disponibles: (?P<progs>.*?)\. "
    r"El precio y la duración exactos se confirman con tu advisor según el "
    r"programa y la fecha de inicio\.\s*$",
    re.DOTALL,
)


def _lugar_visible(lugar: str) -> str:
    partes = [p.strip() for p in lugar.split(",")]
    if not partes:
        return lugar
    partes[-1] = pais_visible(partes[-1]) or partes[-1]
    return ", ".join(p for p in partes if p)


def descripcion_de_programa(texto: Optional[str]) -> Optional[str]:
    """Descripción visible: con la marca Mentoring, el país en español y "asesor"."""
    if not texto:
        return texto
    m = _DESCRIPCION_GENERADA.match(texto.strip())
    if m:
        progs = re.sub(r"\s*\n\s*-\s*", ", ", m.group("progs"))
        progs = re.sub(r"\s*\n\s*", " ", progs).replace(
            "Consultar con tu advisor", "Consultar con tu asesor"
        )
        return (
            f"{m.group('inst')} es una institución del catálogo de Mentoring en "
            f"{_lugar_visible(m.group('lugar'))}. Programas disponibles: {progs}. "
            "El precio y la duración exactos los confirma tu asesor según el "
            "programa y la fecha de inicio."
        )
    # Texto escrito a mano: solo lo que es seguro cambiar sin leerlo.
    return (
        texto.replace("catálogo oficial de Grasshopper", "catálogo de Mentoring")
        .replace("con tu advisor", "con tu asesor")
    )


_TIER_VISIBLE = {
    "low": "económico",
    "bajo": "económico",
    "medium": "moderado",
    "medio": "moderado",
    "high": "alto",
    "alto": "alto",
    "premium": "alto",
}


def presupuesto_visible(tier: Optional[str]) -> Optional[str]:
    return _TIER_VISIBLE.get((tier or "").strip().lower())


# Las lecturas ya guardadas (escritas por la IA) dicen "en UK", "Pregrado en
# USA", "destino UK". No se regeneran (cuesta y cambia el texto que ya leyó el
# estudiante): solo se nombra el país en español. El prompt ya lo pide para las
# nuevas (`recommend_programs.txt`, regla 11).
_SIGLAS_DE_PAIS = [
    (re.compile(r"\ben (el )?UK\b"), "en el Reino Unido"),
    (re.compile(r"\ben (los )?USA\b"), "en Estados Unidos"),
    (re.compile(r"\bUK\b"), "Reino Unido"),
    (re.compile(r"\bUSA\b"), "Estados Unidos"),
]


def sin_siglas_de_pais(texto: Optional[str]) -> Optional[str]:
    if not texto:
        return texto
    for patron, reemplazo in _SIGLAS_DE_PAIS:
        texto = patron.sub(reemplazo, texto)
    return texto

# QA 2026-12-21 #46 · la duración del catálogo llega como la escribió la fuente:
# "1/2-2 years", "3 years". Se dice en español; lo que no se reconoce queda igual.
_UNIDADES_EN = (
    (r"\byears?\b", lambda m: "años" if m.group(0).lower().endswith("s") else "año"),
    (r"\bmonths?\b", lambda m: "meses" if m.group(0).lower().endswith("s") else "mes"),
    (r"\bweeks?\b", lambda m: "semanas" if m.group(0).lower().endswith("s") else "semana"),
    (r"\bsemesters?\b", lambda m: "semestres" if m.group(0).lower().endswith("s") else "semestre"),
)


# QA 2026-12-22 · el catálogo trae más inglés que las unidades: "3 or 4 years",
# "Full time", "37 hours", "120 credits", "5 week blocks". Se traducen las
# palabras sueltas que aparecen en la columna; lo raro queda como venía.
_FRASES_EN = (
    (r"\b(\d+)[\s-]*weeks?\s+blocks?\b", r"bloques de \1 semanas"),
    (r"\bfull[\s-]*time\b", "tiempo completo"),
    (r"\bpart[\s-]*time\b", "medio tiempo"),
    (r"\bscheduled breaks?\b", "de descansos programados"),
    (r"\bup to\b", "hasta"),
    (r"\bper\b", "por"),
    (r"\bor\b", "o"),
    (r"\band\b", "y"),
    (r"\bstudy\b", "de estudio"),
    (r"\bhours?\b", lambda m: "horas" if m.group(0).lower().endswith("s") else "hora"),
    (r"\bdays?\b", lambda m: "días" if m.group(0).lower().endswith("s") else "día"),
    (r"\bcredits?\b", lambda m: "créditos" if m.group(0).lower().endswith("s") else "crédito"),
    (r"\bunits?\b", lambda m: "unidades" if m.group(0).lower().endswith("s") else "unidad"),
    (r"\bblocks?\b", lambda m: "bloques" if m.group(0).lower().endswith("s") else "bloque"),
)

def duracion_visible(texto: Optional[str]) -> Optional[str]:
    if not texto:
        return texto
    t = texto.strip()
    t = re.sub(r"\b1/2\b", "½", t)
    t = re.sub(r"(?<=[\d½])\s*-\s*(?=\d)", " a ", t)
    for patron, cambio in _FRASES_EN:
        t = re.sub(patron, cambio, t, flags=re.IGNORECASE)
    for patron, cambio in _UNIDADES_EN:
        t = re.sub(patron, cambio, t, flags=re.IGNORECASE)
    # "1 años" → "1 año" cuando el número es exactamente uno.
    t = re.sub(r"(?<![\d½,.])\b1 años\b", "1 año", t)
    # "Full time 3 años" → "Tiempo completo 3 años": la primera letra en mayúscula.
    return t[:1].upper() + t[1:] if t else t
