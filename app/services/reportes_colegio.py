"""Los archivos que descarga el colegio · rectoría, consejo por grupo y detenidos.

Todo sale de lo que hay HOY: la base guarda el estado actual de cada estudiante,
no el de meses pasados, así que estos archivos llevan la fecha en que se sacaron
y no comparan periodos.

PDF con fpdf2 (Python puro) y no con WeasyPrint: son tablas, no piezas de marca,
y así se generan y se prueban igual en cualquier máquina.
"""
from __future__ import annotations

import io
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence, Tuple
from uuid import UUID

from fpdf import FPDF
from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter
from sqlalchemy.orm import Session as DBSession

from app.core.hora_colombia import en_colombia
from app.db.models import School, User, UserRole
from app.services import avance_service, brand, school_admin_service, school_panel_service

PDF = "application/pdf"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

ESTADOS = {
    "no_iniciado": "Sin empezar",
    "en_progreso": "En proceso",
    "completado": "Completo",
    "perdido": "Detenido",
}


def generar(
    db: DBSession, school: School, kind: str, cohort_id: Optional[UUID] = None
) -> Tuple[bytes, str, str]:
    filas = _estudiantes(db, school, cohort_id)
    if kind == "detenidos":
        return _detenidos(filas), XLSX, "xlsx"
    grupos = [
        g
        for g in school_admin_service.list_cohorts(db, school.id)
        if cohort_id is None or g["id"] == cohort_id
    ]
    if kind == "grupos":
        return _por_grupo(school, filas, grupos), PDF, "pdf"
    return _rectoria(school, filas, grupos), PDF, "pdf"


def _estudiantes(db: DBSession, school: School, cohort_id: Optional[UUID]) -> List[Dict[str, Any]]:
    users = (
        db.query(User)
        .filter(User.school_id == school.id, User.role == UserRole.STUDENT, User.is_active.is_(True))
        .order_by(User.name)
        .all()
    )
    grupos = school_panel_service.grupo_de(db, school.id, [u.id for u in users])
    if cohort_id is not None:
        users = [u for u in users if grupos.get(u.id, (None, None))[0] == cohort_id]
    avances = avance_service.avances_de(db, users) if users else {}
    salida = []
    for u in users:
        pct = int(avances[u.id].porcentaje)
        salida.append(
            {
                "nombre": u.name or u.email,
                "correo": u.email,
                "grado": u.grade,
                "grupo_id": grupos.get(u.id, (None, None))[0],
                "grupo": grupos.get(u.id, (None, None))[1],
                "avance": pct,
                "estado": school_panel_service.classify_journey(
                    completion_pct=pct, last_active_at=u.updated_at
                ),
                "ultima": u.updated_at,
            }
        )
    return salida


# ---------------------------------------------------------------------------
# Excel · estudiantes detenidos
# ---------------------------------------------------------------------------


def celda(valor: Any) -> Any:
    """Un nombre que empiece por = + - @ se abriría como fórmula en Excel."""
    if isinstance(valor, str) and valor[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + valor
    return valor


def _detenidos(filas: List[Dict[str, Any]]) -> bytes:
    libro = Workbook()
    hoja = libro.active
    hoja.title = "Detenidos"
    hoja.append(["Estudiante", "Correo", "Grado", "Grupo", "Avance (%)", "Última actividad"])
    for c in hoja[1]:
        c.font = Font(bold=True)
    quietos = sorted((f for f in filas if f["estado"] == "perdido"), key=lambda f: f["ultima"])
    for f in quietos:
        hoja.append(
            [
                celda(f["nombre"]),
                celda(f["correo"]),
                f["grado"],
                celda(f["grupo"]),
                f["avance"],
                en_colombia(f["ultima"]).strftime("%d/%m/%Y") if f["ultima"] else None,
            ]
        )
    for i, ancho in enumerate((32, 34, 8, 18, 12, 18), start=1):
        hoja.column_dimensions[get_column_letter(i)].width = ancho
    hoja.freeze_panes = "A2"
    salida = io.BytesIO()
    libro.save(salida)
    return salida.getvalue()


# ---------------------------------------------------------------------------
# PDF
# ---------------------------------------------------------------------------


def _rgb(hexa: str) -> Tuple[int, int, int]:
    return tuple(int(hexa[i : i + 2], 16) for i in (1, 3, 5))  # type: ignore[return-value]


def _t(texto: Any) -> str:
    """Las fuentes base del PDF son latin-1: tildes y ñ sí, emojis no."""
    s = str(texto).replace("–", "-").replace("—", "-").replace("“", '"').replace("”", '"').replace("’", "'")
    return s.encode("latin-1", "replace").decode("latin-1")


class _Hoja(FPDF):
    def footer(self) -> None:
        self.set_y(-14)
        self.set_font("Helvetica", size=8)
        self.set_text_color(*_rgb(brand.GRIS))
        self.cell(0, 6, _t(f"Mentoring by grasshopper · página {self.page_no()}"), align="C")


def _abrir(school: School, titulo: str) -> _Hoja:
    pdf = _Hoja()
    pdf.set_auto_page_break(True, margin=18)
    pdf.add_page()
    pdf.set_text_color(*_rgb(brand.INDIGO))
    pdf.set_font("Helvetica", "B", 18)
    pdf.multi_cell(0, 9, _t(titulo), new_x="LMARGIN", new_y="NEXT")
    pdf.set_text_color(*_rgb(brand.GRIS))
    pdf.set_font("Helvetica", size=10)
    pdf.multi_cell(
        0, 6, _t(f"{school.name} · datos del {en_colombia(datetime.utcnow()):%d/%m/%Y}"),
        new_x="LMARGIN", new_y="NEXT",
    )
    pdf.ln(4)
    return pdf


def _subtitulo(pdf: FPDF, texto: str) -> None:
    pdf.ln(2)
    pdf.set_text_color(*_rgb(brand.INDIGO))
    pdf.set_font("Helvetica", "B", 13)
    pdf.multi_cell(0, 8, _t(texto), new_x="LMARGIN", new_y="NEXT")


def _parrafo(pdf: FPDF, texto: str) -> None:
    pdf.set_text_color(*_rgb(brand.TINTA))
    pdf.set_font("Helvetica", size=10)
    pdf.multi_cell(0, 6, _t(texto), new_x="LMARGIN", new_y="NEXT")


def _tabla(pdf: FPDF, titulos: Sequence[str], filas: Sequence[Sequence[Any]], anchos: Sequence[int]) -> None:
    pdf.set_text_color(*_rgb(brand.TINTA))
    pdf.set_draw_color(*_rgb(brand.BORDE))
    pdf.set_font("Helvetica", size=9)
    with pdf.table(col_widths=tuple(anchos), line_height=6, text_align="LEFT") as t:
        t.row([_t(x) for x in titulos])
        for f in filas:
            t.row(["-" if x is None else _t(x) for x in f])
    pdf.ln(3)


def _conteo(filas: List[Dict[str, Any]]) -> Dict[str, int]:
    return {e: sum(1 for f in filas if f["estado"] == e) for e in ESTADOS}


def _promedio(filas: List[Dict[str, Any]]) -> str:
    return f"{round(sum(f['avance'] for f in filas) / len(filas))} %" if filas else "-"


def _rectoria(school: School, filas: List[Dict[str, Any]], grupos: List[Dict[str, Any]]) -> bytes:
    """Solo totales: este es el que se proyecta en una reunión."""
    pdf = _abrir(school, "Resumen para rectoría")
    if not filas:
        _parrafo(pdf, "Todavía no hay estudiantes con cuenta activa.")
        return bytes(pdf.output())
    conteo = _conteo(filas)
    _subtitulo(pdf, "Cómo van")
    _tabla(
        pdf,
        ("Estado", "Estudiantes"),
        [(ESTADOS[e], n) for e, n in conteo.items()] + [("Total", len(filas))],
        (70, 30),
    )
    _parrafo(
        pdf,
        "Detenido quiere decir que empezó, no ha terminado y lleva 21 días o más sin actividad.",
    )
    _subtitulo(pdf, "Por grado")
    grados = sorted({f["grado"] for f in filas if f["grado"] is not None})
    renglones = []
    for g in [*grados, None]:
        suyos = [f for f in filas if f["grado"] == g]
        if suyos:
            renglones.append(
                (f"{g}°" if g is not None else "Sin grado", len(suyos), _promedio(suyos), _conteo(suyos)["perdido"])
            )
    _tabla(pdf, ("Grado", "Estudiantes", "Avance promedio", "Detenidos"), renglones, (30, 25, 30, 25))
    if grupos:
        _subtitulo(pdf, "Por grupo")
        _tabla(
            pdf,
            ("Grupo", "Estudiantes", "Avance promedio", "Quién acompaña"),
            [
                (
                    g["label"],
                    g["students_count"],
                    f"{g['avg_progress_pct']} %" if g["avg_progress_pct"] is not None else None,
                    ", ".join(p["name"] for p in g["psychologists"]) or "Sin asignar",
                )
                for g in grupos
            ],
            (32, 22, 28, 48),
        )
    return bytes(pdf.output())


def _por_grupo(school: School, filas: List[Dict[str, Any]], grupos: List[Dict[str, Any]]) -> bytes:
    """Para el consejo: estudiante por estudiante, sin resultados de tests ni notas."""
    pdf = _abrir(school, "Consejo por grupo")
    secciones = [(g["label"], [f for f in filas if f["grupo_id"] == g["id"]]) for g in grupos]
    sin_grupo = [f for f in filas if f["grupo_id"] is None]
    if sin_grupo:
        secciones.append(("Sin grupo", sin_grupo))
    if not secciones:
        _parrafo(pdf, "Todavía no hay grupos ni estudiantes.")
    for rotulo, suyos in secciones:
        _subtitulo(pdf, rotulo)
        if not suyos:
            _parrafo(pdf, "Sin estudiantes.")
            continue
        _parrafo(pdf, f"{len(suyos)} estudiantes · avance promedio {_promedio(suyos)}")
        pdf.ln(1)
        _tabla(
            pdf,
            ("Estudiante", "Grado", "Estado", "Avance", "Última actividad"),
            [
                (
                    f["nombre"],
                    f["grado"],
                    ESTADOS[f["estado"]],
                    f"{f['avance']} %",
                    en_colombia(f["ultima"]).strftime("%d/%m/%Y") if f["ultima"] else None,
                )
                for f in suyos
            ],
            (55, 18, 28, 20, 30),
        )
    return bytes(pdf.output())
