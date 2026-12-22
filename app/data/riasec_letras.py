"""Qué significa cada letra del código de intereses (RIASEC), en palabras de Mentoring.

Lo leen otras herramientas de Grasshopper por `GET /asesoria/riasec/areas` (la app de
leads y su "Diagnóstico de futuro"), para que el texto que ve una familia allá diga lo
mismo que la plataforma.

⚠️ Es una copia a propósito de `HOLLAND_CODES` (journey-compass/src/lib/types/
vocationalTests.ts) y de `LE_ATRAE` (journey-compass/src/lib/lecturaDelResultado.ts).
Si cambias el nombre, la descripción, las carreras o el verbo de una letra allá,
cámbialo aquí también: `tests/test_riasec_areas.py` compara los dos lados.
"""

RIASEC_LETRAS = {
    "R": {"nombre": "Realista", "verbo": "construir",
          "descripcion": "Práctico, mecánico, trabajos manuales",
          "carreras": ["Ingeniería", "Arquitectura", "Agricultura", "Mecánica", "Construcción"]},
    "I": {"nombre": "Investigador", "verbo": "investigar",
          "descripcion": "Analítico, intelectual, científico",
          "carreras": ["Ciencias", "Investigación", "Medicina", "Matemáticas", "Tecnología"]},
    "A": {"nombre": "Artístico", "verbo": "crear",
          "descripcion": "Creativo, expresivo, imaginativo",
          "carreras": ["Arte", "Diseño", "Música", "Escritura", "Publicidad"]},
    "S": {"nombre": "Social", "verbo": "ayudar",
          "descripcion": "Cooperativo, ayuda a otros",
          "carreras": ["Educación", "Salud", "Trabajo Social", "Psicología", "Enfermería"]},
    "E": {"nombre": "Emprendedor", "verbo": "liderar",
          "descripcion": "Liderazgo, persuasión, negocios",
          "carreras": ["Negocios", "Ventas", "Derecho", "Política", "Marketing"]},
    "C": {"nombre": "Convencional", "verbo": "organizar",
          "descripcion": "Organizado, detallista, sistemático",
          "carreras": ["Contabilidad", "Administración", "Finanzas", "Logística", "Banca"]},
}
