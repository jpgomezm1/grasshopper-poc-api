"""El nombre de una carrera para mostrar (29-11-2026) · ver `app/data/nombres_de_carreras.py`."""
from app.data.nombres_de_carreras import nombre_de_carrera, nombre_desde_llave


def test_sin_nombres_guardados_reconstruye_tildes_y_enes():
    assert nombre_desde_llave("psicologia") == "Psicología"
    assert nombre_desde_llave("diseno_grafico") == "Diseño Gráfico"
    assert nombre_desde_llave("ingenieria_biomedica") == "Ingeniería Biomédica"
    assert nombre_desde_llave("administracion_de_empresas") == "Administración de Empresas"
    assert nombre_desde_llave("contaduria-publica") == "Contaduría Pública"
    assert nombre_desde_llave("arquitectura") == "Arquitectura"


def test_gana_el_nombre_que_vieron_los_estudiantes():
    assert nombre_de_carrera("psicologia", ["Psicología", "Psicología clínica", "Psicología"]) == "Psicología"
    # A igualdad, orden alfabético: la etiqueta no baila entre recargas.
    assert nombre_de_carrera("x", ["B", "A"]) == "A"
    assert nombre_de_carrera("diseno_grafico", [None, "  "]) == "Diseño Gráfico"
