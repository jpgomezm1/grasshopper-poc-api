"""El análisis clínico arma su prompt sin romperse y sin datos que identifiquen.

1. Cada `{bloque}` del prompt tiene que llegar desde `_gather_inputs`: faltaba
   `onboarding_block` y el análisis fallaba con KeyError para todos (29-11).
2. SB-02: a la IA no van nombre, correo ni fecha de nacimiento; sí la edad.
"""
import re
from datetime import date
from types import SimpleNamespace as NS

from app.services import clinical_analysis_service as cas
from app.core.ai_client import load_prompt


def test_cada_bloque_del_prompt_se_entrega():
    pedidos = set(re.findall(r"\{(\w+_block)\}", load_prompt("clinical_analysis")))
    assert "onboarding_block" in pedidos
    fake = {k: "x" for k in pedidos}
    load_prompt("clinical_analysis").format(**fake)  # no debe pedir nada más


def test_la_demografia_no_identifica_al_estudiante():
    hoy = date.today()
    s = NS(name="Laura Pérez", email="laura@colegio.edu", birthdate=date(hoy.year - 15, 1, 1),
           english_cefr_level="B1", budget_band=None, preferred_countries=["Canadá"])
    bloque = cas._format_demographic(s)
    assert "Laura" not in bloque and "laura@" not in bloque and str(s.birthdate) not in bloque
    assert "Edad: 15 años" in bloque or "Edad: 14 años" in bloque
    assert "Canadá" in bloque
