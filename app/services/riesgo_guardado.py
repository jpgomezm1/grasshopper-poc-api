"""Riesgo crítico ya detectado · solo lo LEE, para marcarlo en listas.

El análisis clínico (`clinical_analysis_service`) ya marca `riesgo_critico` y
lo deja guardado en el estudiante, pero solo se veía al abrir su ficha. Esto no
genera nada, no llama a la IA y no decide qué hacer: dice si el último análisis
guardado trae la marca.

A propósito NO mira la caducidad del análisis: que un texto tenga más de unos
días no hace que una alerta de riesgo deje de importar.

Dato clínico: quien llame debe haber comprobado antes el rol.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional
from uuid import UUID

from app.db.models import User


def critico(student: User) -> Optional[Dict[str, Any]]:
    if not student.clinical_analysis_cached_at:
        return None
    crudo = getattr(student, "clinical_analysis_cache_enc", None) or student.clinical_analysis_cache
    if not isinstance(crudo, dict):
        return None
    for p in crudo.get("behavioral_patterns") or []:
        if isinstance(p, dict) and p.get("pattern") == "riesgo_critico":
            return {
                "student_user_id": student.id,
                "name": student.name,
                "severity": p.get("severity") or "high",
                "generated_at": student.clinical_analysis_cached_at,
            }
    return None


def criticos(students: Iterable[User]) -> List[Dict[str, Any]]:
    return [c for c in (critico(s) for s in students) if c]


def ids_criticos(students: Iterable[User]) -> set[UUID]:
    return {c["student_user_id"] for c in criticos(students)}
