"""El nombre de una carrera para mostrar, a partir de la llave de su ruta (29-11-2026).

## Por qué existe

Cada ruta del journey (`Route`) guarda dos cosas: la `key` interna
(`psicologia`, `diseno_grafico`) y el `name` que vio el estudiante
("Psicología", "Diseño Gráfico"). El tablero del colegio agrupa por la llave
—dos estudiantes con la misma carrera deben contar juntos— y armaba la
etiqueta con `key.replace("_", " ").title()`: "Psicologia", "Diseno Grafico".
Sin tildes ni eñes, frente a un rector, se lee como un sistema descuidado.

La regla, en un solo lugar:

1. Si hay nombres guardados para esa llave, se muestra **el más común** (es el
   que vieron los estudiantes; si la IA lo escribió de dos formas, gana la
   mayoría y, a igualdad, el primero en orden alfabético para que no baile).
2. Si no hay ninguno, se reconstruye desde la llave con un diccionario de las
   palabras que en las llaves pierden la tilde o la eñe.

Si aparece una llave con otra palabra mal escrita, agrégala a `_PALABRAS`.
"""
from __future__ import annotations

from collections import Counter
from typing import Iterable, Optional

# Palabras que una llave sin tildes deja mal escritas · minúsculas, sin tilde → bien escrita.
_PALABRAS = {
    "administracion": "Administración",
    "agronomia": "Agronomía",
    "antropologia": "Antropología",
    "aeronautica": "Aeronáutica",
    "biologia": "Biología",
    "biomedica": "Biomédica",
    "ciencias": "Ciencias",
    "comunicacion": "Comunicación",
    "contaduria": "Contaduría",
    "diseno": "Diseño",
    "economia": "Economía",
    "educacion": "Educación",
    "electronica": "Electrónica",
    "electrica": "Eléctrica",
    "farmacia": "Farmacia",
    "filosofia": "Filosofía",
    "fisica": "Física",
    "fisioterapia": "Fisioterapia",
    "fonoaudiologia": "Fonoaudiología",
    "geologia": "Geología",
    "grafico": "Gráfico",
    "grafica": "Gráfica",
    "gastronomia": "Gastronomía",
    "historia": "Historia",
    "informatica": "Informática",
    "ingenieria": "Ingeniería",
    "matematicas": "Matemáticas",
    "mecanica": "Mecánica",
    "mecatronica": "Mecatrónica",
    "musica": "Música",
    "nutricion": "Nutrición",
    "odontologia": "Odontología",
    "optometria": "Optometría",
    "pedagogia": "Pedagogía",
    "periodismo": "Periodismo",
    "politica": "Política",
    "politicas": "Políticas",
    "psicologia": "Psicología",
    "publica": "Pública",
    "publicidad": "Publicidad",
    "quimica": "Química",
    "sociologia": "Sociología",
    "tecnologia": "Tecnología",
    "zootecnia": "Zootecnia",
}
# Conectores que van en minúscula en un nombre de carrera ("Ciencia de Datos").
_MINUSCULAS = {"de", "del", "la", "las", "los", "y", "e", "en", "para", "con", "a"}


def nombre_desde_llave(llave: str) -> str:
    """'diseno_grafico' → 'Diseño Gráfico' · sin datos guardados, solo la llave."""
    palabras = [p for p in str(llave or "").replace("-", "_").split("_") if p]
    salida = []
    for i, p in enumerate(palabras):
        baja = p.lower()
        if i > 0 and baja in _MINUSCULAS:
            salida.append(baja)
        else:
            salida.append(_PALABRAS.get(baja, baja[:1].upper() + baja[1:]))
    return " ".join(salida)


def nombre_de_carrera(llave: str, nombres_guardados: Optional[Iterable[Optional[str]]] = None) -> str:
    """El nombre bonito de la carrera de una ruta · ver la regla en el docstring del módulo."""
    conteo = Counter(n.strip() for n in (nombres_guardados or ()) if n and n.strip())
    if conteo:
        return min(conteo.items(), key=lambda kv: (-kv[1], kv[0]))[0]
    return nombre_desde_llave(llave)
