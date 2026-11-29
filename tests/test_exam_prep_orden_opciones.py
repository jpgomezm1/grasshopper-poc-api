"""Orden de las opciones en la práctica de exámenes · auditoría UI/UX 2026-11-29.

El hallazgo: en los 350 ejercicios (SAT, IELTS, Saber 11) la respuesta correcta
era siempre la primera opción. Ver "En qué orden se muestran las opciones" en
`app/data/exam_prep.py`.

Lo que se prueba aquí es lo que importa al estudiante: que la correcta cambie
de lugar, que el orden no baile entre peticiones, que corregir siga
funcionando, y que las explicaciones que dicen "la segunda opción" sigan
apuntando a la opción de la que hablan después de mezclar.
"""
from __future__ import annotations

import re
from collections import Counter

import pytest

from app.data import exam_prep as banco
from app.services import exam_prep_service as servicio

ORDINALES = ("primera", "segunda", "tercera", "cuarta")


@pytest.mark.parametrize("exam_id", banco.EXAMENES_IDS)
def test_la_correcta_no_queda_siempre_en_el_mismo_lugar(exam_id):
    posiciones = Counter(
        i["options"].index(i["correct"]) for i in banco.items(exam_id=exam_id)
    )
    total = sum(posiciones.values())
    # Ninguna posición se queda con más de la mitad, y la primera deja de ser
    # la casa de la respuesta: antes tenía el 100%.
    assert max(posiciones.values()) < total / 2, posiciones
    assert posiciones[0] < total / 2, posiciones
    # Y en ejercicios de cuatro opciones aparecen las cuatro posiciones.
    assert set(posiciones) >= {0, 1, 2, 3}, posiciones


def test_el_orden_es_determinista_entre_imports():
    """El mismo ejercicio sale igual siempre: no depende de `random` ni del
    `PYTHONHASHSEED` del proceso, así que tampoco cambia entre despliegues."""
    import importlib
    import subprocess
    import sys

    antes = {i["id"]: i["options"] for i in banco.items()}
    importlib.reload(banco)
    despues = {i["id"]: i["options"] for i in banco.items()}
    assert antes == despues

    # Otro proceso con otra semilla de hash · el orden no puede depender de ella.
    codigo = (
        "import json; from app.data import exam_prep as b; "
        "print(json.dumps({i['id']: i['options'] for i in b.items()}))"
    )
    import json
    import os

    salida = subprocess.run(
        [sys.executable, "-c", codigo],
        capture_output=True,
        check=True,
        env={**os.environ, "PYTHONHASHSEED": "12345", "PYTHONIOENCODING": "utf-8"},
    ).stdout
    assert json.loads(salida) == antes


def test_corregir_sigue_funcionando_con_las_opciones_mezcladas():
    for exam_id in banco.EXAMENES_IDS:
        items = banco.items(exam_id=exam_id)
        bien = servicio.evaluar(exam_id, {i["id"]: i["correct"] for i in items})
        assert bien["correct"] == len(items)
        mal = servicio.evaluar(
            exam_id,
            {i["id"]: next(o for o in i["options"] if o != i["correct"]) for i in items},
        )
        assert mal["correct"] == 0
        assert all(r["correctAnswer"] in banco.get_item(r["id"])["options"] for r in mal["results"])


def test_lo_que_ve_el_front_es_el_mismo_orden_que_el_banco():
    for item in banco.items():
        assert banco.item_publico(item)["options"] == item["options"]


def test_los_conjuntos_con_orden_natural_no_se_mezclan():
    tfng = [i for i in banco.items() if set(i["options"]) == {"True", "False", "Not Given"}]
    assert tfng, "el banco de IELTS tiene preguntas True/False/Not Given"
    for item in tfng:
        assert item["options"] == ["True", "False", "Not Given"], item["id"]
    # Y aun así la correcta varía, porque depende de la respuesta.
    assert len({i["options"].index(i["correct"]) for i in tfng}) > 1

    for item in banco.items():
        if all(re.fullmatch(r"(?:After s|S)entence \d", o) for o in item["options"]):
            numeros = [int(o[-1]) for o in item["options"]]
            assert numeros == sorted(numeros), item["id"]


def test_ninguna_explicacion_queda_con_un_marcador_sin_traducir():
    for item in banco.items():
        assert "{op:" not in item["explanation"], item["id"]


def test_la_explicacion_sigue_apuntando_a_la_opcion_de_la_que_habla():
    """sat-exp-21: la explicación habla de la opción que dice "every
    high-school student" (la que exagera). Esté donde esté tras mezclar, la
    explicación tiene que nombrar SU lugar."""
    item = banco.get_item("sat-exp-21")
    exagerada = next(o for o in item["options"] if "every high-school student" in o)
    lugar = ORDINALES[item["options"].index(exagerada)]
    assert f"La {lugar} opción da el hallazgo" in item["explanation"]


def test_nombrar_una_opcion_por_su_lugar_a_mano_revienta_al_construir():
    with pytest.raises(ValueError, match="op:N"):
        banco._item(
            "prueba-1",
            habilidad="sat_gramatica",
            nivel=banco.NIVEL_FUNDAMENTOS,
            question="?",
            options=["a", "b", "c"],
            correct="a",
            explanation="La segunda opción está mal.",
        )


def test_un_marcador_fuera_de_rango_revienta_al_construir():
    with pytest.raises(ValueError, match="no existe"):
        banco._item(
            "prueba-2",
            habilidad="sat_gramatica",
            nivel=banco.NIVEL_FUNDAMENTOS,
            question="?",
            options=["a", "b", "c"],
            correct="a",
            explanation="La {op:4} opción está mal.",
        )
