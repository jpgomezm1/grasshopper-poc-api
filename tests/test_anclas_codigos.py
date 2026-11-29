"""Las anclas de carrera que nombra la lectura por IA deben ser las mismas del banco.

Si un código del banco no está en `_ANCHORS`, la IA recibe esa ancla sin nombre
(pasó con SD y PC, guardadas como SV y CH; hallazgo de SB-06, 28-11).
"""
from app.data.vocational_tests import VOCATIONAL_TESTS
from app.services.test_interpretation_service import _ANCHORS


def test_todas_las_anclas_del_banco_tienen_nombre():
    test = next(t for t in VOCATIONAL_TESTS if t["id"] == "career-anchors")
    assert {q["category"] for q in test["questions"]} == set(_ANCHORS)
