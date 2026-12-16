"""School panel service · GH-S9-BE-01/02/03/04/05.

Centralizes the cohort-level logic exposed by `/school/me/*`:

    - `classify_journey(user, ...)`       · journey_status decision (GH-S9-BE-04)
    - el avance (0-100) · NO se calcula aquí: es `avance_service`, la misma
      cifra que ven el estudiante y su acudiente (29-11-2026)
    - `build_dashboard_kpis(school)`      · cached 5 min per school
    - `build_cohort_reports(school)`      · cohort distributions
    - `students_query(school)`            · filter + paginate scaffold

Caching:
    Dashboard + reports are cached in-process (TTL 5 min, per school_id).
    Same pattern used in `app/api/v1/admin.py`. Bypassable via `refresh=True`.

Isolation:
    All queries take a `school_id: UUID` and filter `User.school_id == school_id`.
    Callers (routers) MUST validate that the requested school matches the
    caller's `school_id` (or that the caller is super_admin).
"""
from __future__ import annotations

import logging
import time
from collections import Counter
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple
from uuid import UUID

from sqlalchemy import func, or_
from sqlalchemy.orm import Session as DBSession

from app.db.models import (
    Cohort,
    ConsolidatedProfileCache,
    JournalEntry,
    JournalEntryType,
    OnboardingStatus,
    Report,
    Route,
    SavedOferta,
    School,
    Session as JourneySession,
    StudentCohortAssignment,
    User,
    UserRole,
    VocationalTestResult,
)
from app.schemas.school_panel import (
    CohortBucket,
    InteresDelColegio,
    CohortReportsResponse,
    JournalEntrySummary,
    LicenseSnapshot,
    RecommendationSummary,
    SchoolDashboardKpis,
    StudentDetailResponse,
    StudentRow,
    TestSummary,
    TopProgramHit,
)
from app.services.license_service import _current_active_license
from app.services.psychometrics_service import _mbti_type
from app.services.tablero_anonimo_service import NOMBRE_RIASEC, _letra_dominante
from app.data.nombres_de_carreras import nombre_de_carrera


logger = logging.getLogger(__name__)


# In-process cache: {school_id_str: (timestamp, payload)}
_DASHBOARD_CACHE: Dict[str, Tuple[float, SchoolDashboardKpis]] = {}
_REPORTS_CACHE: Dict[str, Tuple[float, CohortReportsResponse]] = {}
_TTL_SECONDS = 300  # 5 minutes


# ============================================================================
# Classification logic · GH-S9-BE-04
# ============================================================================

# 29-11-2026 · el avance ya no tiene fórmula propia aquí. Antes era
# onboarding 20 + 12 por test + perfil IA 12 + oferta guardada 4 + reporte 4, y
# el mismo estudiante salía 20 % aquí, 30 % para su acudiente y 17 % en su
# Journey. Ahora `completion_pct` ES `avance_service` (pasos hechos / pasos de
# su grado) y los umbrales se leen sobre esa cifra:
LOST_INACTIVE_DAYS = 21  # if last activity > 21d AND not completed → "perdido"
# "Completado" = hizo TODOS los pasos de su proceso. Con la fórmula vieja 80
# era "casi todo"; con pasos de igual peso, 80 dejaría "completado" a quien aún
# no tiene rutas (5 de 6), y eso no se le puede explicar a un rector.
DECIDED_MIN_PCT = 100
# "En progreso" = ya hizo al menos un paso. El 15 viejo dejaba "no iniciado" a
# quien solo terminó el onboarding si su grado tiene 7 pasos (1/7 = 14 %).
PROGRESS_MIN_PCT = 1


def classify_journey(
    *,
    completion_pct: int,
    last_active_at: Optional[datetime],
    now: Optional[datetime] = None,
) -> str:
    """Classify a student into one of: no_iniciado · en_progreso · completado · perdido.

    Rules (in order):
        1. completion_pct >= DECIDED_MIN_PCT → completado
        2. last_active_at older than LOST_INACTIVE_DAYS AND completion < DECIDED_MIN_PCT
           AND completion > 0 → perdido (i.e. started but ghosted)
        3. completion_pct >= PROGRESS_MIN_PCT → en_progreso
        4. else → no_iniciado
    """
    now = now or datetime.utcnow()
    if completion_pct >= DECIDED_MIN_PCT:
        return "completado"
    if (
        last_active_at is not None
        and (now - last_active_at) >= timedelta(days=LOST_INACTIVE_DAYS)
        and completion_pct < DECIDED_MIN_PCT
        and completion_pct > 0
    ):
        return "perdido"
    if completion_pct >= PROGRESS_MIN_PCT:
        return "en_progreso"
    return "no_iniciado"


# ============================================================================
# Per-student aggregator · used by list + detail
# ============================================================================


def _student_signal(db: DBSession, user: User) -> Dict[str, Any]:
    """Pull all signals required to compute completion_pct + journey_status.

    Optimized for one-shot aggregation; for the list endpoint we batch this
    via SQL group-by and pass through a different code path · see
    `_batch_student_signals`.
    """
    tests_count = (
        db.query(func.count(VocationalTestResult.id))
        .filter(VocationalTestResult.user_id == user.id)
        .scalar()
        or 0
    )
    has_profile = (
        db.query(ConsolidatedProfileCache.id)
        .filter(
            ConsolidatedProfileCache.user_id == user.id,
            ConsolidatedProfileCache.invalidated_at.is_(None),
        )
        .first()
        is not None
    )
    has_saved = (
        db.query(SavedOferta.id).filter(SavedOferta.user_id == user.id).first()
        is not None
    )
    has_report = (
        db.query(Report.id).filter(Report.user_id == user.id).first() is not None
    )

    from app.services import avance_service

    avance = avance_service.avance_de(db, user)
    completion_pct = avance.porcentaje

    last_active_at = user.updated_at  # proxy: any mutation bumps updated_at

    return {
        "tests_completed_count": int(tests_count),
        "has_consolidated_profile": has_profile,
        "has_saved": has_saved,
        "has_report": has_report,
        "completion_pct": completion_pct,
        "avance": avance,
        "journey_status": classify_journey(
            completion_pct=completion_pct,
            last_active_at=last_active_at,
        ),
        "last_active_at": last_active_at,
    }


def _batch_student_signals(
    db: DBSession,
    school_id: UUID,
    user_ids: List[UUID],
    users: Optional[List[User]] = None,
) -> Dict[UUID, Dict[str, Any]]:
    """Batched signals for cohort listing.

    Returns {user_id: {tests_count, has_profile, has_saved, has_report}}.
    Skips per-user N+1 queries that the single-row helper would issue.
    """
    if not user_ids:
        return {}

    # tests count by user
    tests_rows = (
        db.query(VocationalTestResult.user_id, func.count(VocationalTestResult.id))
        .filter(VocationalTestResult.user_id.in_(user_ids))
        .group_by(VocationalTestResult.user_id)
        .all()
    )
    tests_map = {r[0]: int(r[1]) for r in tests_rows}

    # consolidated profile flag
    profile_rows = (
        db.query(ConsolidatedProfileCache.user_id)
        .filter(
            ConsolidatedProfileCache.user_id.in_(user_ids),
            ConsolidatedProfileCache.invalidated_at.is_(None),
        )
        .all()
    )
    profile_set = {r[0] for r in profile_rows}

    saved_rows = (
        db.query(SavedOferta.user_id)
        .filter(SavedOferta.user_id.in_(user_ids))
        .distinct()
        .all()
    )
    saved_set = {r[0] for r in saved_rows}

    report_rows = (
        db.query(Report.user_id)
        .filter(Report.user_id.in_(user_ids))
        .distinct()
        .all()
    )
    report_set = {r[0] for r in report_rows}

    # El avance · la misma cifra que ve el estudiante (`avance_service`).
    from app.services import avance_service

    if users is None:
        users = db.query(User).filter(User.id.in_(user_ids)).all()
    avances = avance_service.avances_de(db, users)

    return {
        uid: {
            "avance": avances.get(uid),
            "tests_completed_count": int(tests_map.get(uid, 0)),
            "has_consolidated_profile": uid in profile_set,
            "has_saved": uid in saved_set,
            "has_report": uid in report_set,
        }
        for uid in user_ids
    }


def _pct(sig: Dict[str, Any]) -> int:
    """El avance de una fila de señales · 0 si no se calculó (sin estudiante)."""
    avance = sig.get("avance")
    return int(avance.porcentaje) if avance is not None else 0


# ============================================================================
# Dashboard KPIs · GH-S9-BE-01
# ============================================================================


def build_dashboard_kpis(
    db: DBSession, school: School, refresh: bool = False, cohort_id: Optional[UUID] = None
) -> SchoolDashboardKpis:
    """KPIs of the school. Cached 5 min in-process per school_id."""
    from app.services.school_admin_service import del_grupo

    key = f"{school.id}:{cohort_id or ''}"
    now_t = time.time()
    if not refresh:
        hit = _DASHBOARD_CACHE.get(key)
        if hit and (now_t - hit[0]) < _TTL_SECONDS:
            return hit[1]

    now = datetime.utcnow()

    students = (
        db.query(User)
        .filter(User.school_id == school.id, User.role == UserRole.STUDENT, *del_grupo(cohort_id))
        .all()
    )
    student_ids = [u.id for u in students]
    signals = _batch_student_signals(db, school.id, student_ids, students)

    buckets = Counter()
    completed_journey = 0
    tests_total = 0
    pcts: List[int] = []
    for u in students:
        sig = signals.get(u.id, {})
        completion_pct = _pct(sig)
        status = classify_journey(
            completion_pct=completion_pct,
            last_active_at=u.updated_at,
            now=now,
        )
        buckets[status] += 1
        if status == "completado":
            completed_journey += 1
        tests_total += sig.get("tests_completed_count", 0)
        pcts.append(completion_pct)

    total_students = len(students)
    avg_tests = (tests_total / total_students) if total_students else 0.0

    reports_30d = (
        db.query(func.count(Report.id))
        .join(User, User.id == Report.user_id)
        .filter(
            User.school_id == school.id,
            Report.created_at >= now - timedelta(days=30),
            *del_grupo(cohort_id),
        )
        .scalar()
        or 0
    )

    # license snapshot (reuses the same predicate as license_service)
    lic = _current_active_license(db, school.id)
    seats_used = (
        db.query(func.count(User.id))
        .filter(
            User.school_id == school.id,
            User.role == UserRole.STUDENT,
            User.is_active.is_(True),
        )
        .scalar()
        or 0
    )
    license_snapshot = LicenseSnapshot(
        tier=lic.tier if lic else None,
        seats_total=lic.seats if lic else 0,
        seats_used=int(seats_used),
        expires_at=lic.expires_at if lic else school.license_expires_at,
        is_expired=bool(lic and lic.expires_at and lic.expires_at <= now),
    )

    # holland codes & recommended paths · best-effort from VocationalTestResult JSON.
    holland_counter: Counter = Counter()
    paths_counter: Counter = Counter()
    path_names: Dict[str, List[Optional[str]]] = {}
    if student_ids:
        riasec_rows = (
            db.query(VocationalTestResult.scores)
            .filter(
                VocationalTestResult.user_id.in_(student_ids),
                VocationalTestResult.test_id.in_(["riasec", "holland", "istrong"]),
            )
            .all()
        )
        for (scores,) in riasec_rows:
            if isinstance(scores, dict):
                # take top-2 letters as the "code" proxy
                # accepts either {"R": 12, "I": 10, ...} or {"holland_code": "RIA"}
                if isinstance(scores.get("holland_code"), str):
                    code = scores["holland_code"][:3].upper()
                    if code:
                        holland_counter[code] += 1
                else:
                    letters = [
                        k for k in ("R", "I", "A", "S", "E", "C") if k in scores
                    ]
                    if letters:
                        ranked = sorted(letters, key=lambda k: -float(scores.get(k, 0)))
                        code = "".join(ranked[:3])
                        if code:
                            holland_counter[code] += 1

        # recommended paths · top routes selected per session (proxy).
        # Se cuenta por la llave (misma carrera = mismo grupo) pero se guardan
        # también los nombres que vio el estudiante: la etiqueta sale de ahí,
        # con tildes, y no de `key.title()` ("Psicologia", "Diseno Grafico").
        path_rows = (
            db.query(Route.key, Route.name)
            .join(JourneySession, JourneySession.id == Route.session_id)
            .filter(JourneySession.user_id.in_(student_ids))
            .all()
        )
        for key_, name_ in path_rows:
            paths_counter[key_] += 1
            path_names.setdefault(key_, []).append(name_)

    top_holland = [
        CohortBucket(code=code, label=code, count=cnt)
        for code, cnt in holland_counter.most_common(5)
    ]
    top_paths = [
        CohortBucket(code=k, label=nombre_de_carrera(k, path_names.get(k)), count=v)
        for k, v in paths_counter.most_common(5)
    ]

    payload = SchoolDashboardKpis(
        school_id=school.id,
        school_name=school.name,
        total_students=total_students,
        students_no_iniciado=int(buckets.get("no_iniciado", 0)),
        students_en_progreso=int(buckets.get("en_progreso", 0)),
        students_completado=int(buckets.get("completado", 0)),
        students_perdido=int(buckets.get("perdido", 0)),
        students_with_completed_journey=completed_journey,
        avg_tests_per_student=round(avg_tests, 2),
        tests_completed_total=int(tests_total),
        reports_generated_30d=int(reports_30d),
        active_license=license_snapshot,
        top_holland_codes_in_cohort=top_holland,
        top_recommended_paths=top_paths,
        cached_at=now,
    )
    _DASHBOARD_CACHE[key] = (now_t, payload)
    return payload


# ============================================================================
# Cohort reports · GH-S9-BE-05
# ============================================================================


def build_cohort_reports(
    db: DBSession, school: School, refresh: bool = False, cohort_id: Optional[UUID] = None
) -> CohortReportsResponse:
    from app.services.school_admin_service import del_grupo

    key = f"{school.id}:{cohort_id or ''}"
    now_t = time.time()
    if not refresh:
        hit = _REPORTS_CACHE.get(key)
        if hit and (now_t - hit[0]) < _TTL_SECONDS:
            return hit[1]

    now = datetime.utcnow()
    students = (
        db.query(User)
        .filter(User.school_id == school.id, User.role == UserRole.STUDENT, *del_grupo(cohort_id))
        .all()
    )
    student_ids = [u.id for u in students]
    signals = _batch_student_signals(db, school.id, student_ids, students)

    journey_counter: Counter = Counter()
    holland_counter: Counter = Counter()
    mbti_counter: Counter = Counter()
    pcts: List[int] = []
    rows_perdido: List[StudentRow] = []

    for u in students:
        sig = signals.get(u.id, {})
        completion_pct = _pct(sig)
        status = classify_journey(
            completion_pct=completion_pct,
            last_active_at=u.updated_at,
            now=now,
        )
        journey_counter[status] += 1
        pcts.append(completion_pct)

        if status == "perdido":
            rows_perdido.append(
                StudentRow(
                    id=u.id,
                    email=u.email,
                    name=u.name,
                    journey_status=status,
                    completion_pct=completion_pct,
                    tests_completed_count=sig.get("tests_completed_count", 0),
                    has_consolidated_profile=sig.get("has_consolidated_profile", False),
                    last_active_at=u.updated_at,
                    invited_at=u.created_at,
                    created_at=u.created_at,
                )
            )

    letra_de: Dict[UUID, str] = {}
    # holland + mbti distribution from tests
    if student_ids:
        rows = (
            db.query(VocationalTestResult.test_id, VocationalTestResult.scores, VocationalTestResult.user_id)
            .filter(VocationalTestResult.user_id.in_(student_ids))
            # Si alguien hizo dos tests de intereses, cuenta el más reciente.
            .order_by(VocationalTestResult.created_at.asc())
            .all()
        )
        test_popularity: Counter = Counter()
        for test_id, scores, user_id in rows:
            test_popularity[test_id] += 1
            if test_id in ("riasec", "holland", "istrong"):
                letra = _letra_dominante(scores)
                if letra:
                    letra_de[user_id] = letra
            if test_id in ("riasec", "holland", "istrong") and isinstance(scores, dict):
                if isinstance(scores.get("holland_code"), str):
                    code = scores["holland_code"][:3].upper()
                    if code:
                        holland_counter[code] += 1
                else:
                    letters = [
                        k for k in ("R", "I", "A", "S", "E", "C") if k in scores
                    ]
                    if letters:
                        ranked = sorted(letters, key=lambda k: -float(scores.get(k, 0)))
                        code = "".join(ranked[:3])
                        if code:
                            holland_counter[code] += 1
            elif test_id == "mbti" and isinstance(scores, dict):
                mtype = _mbti_type(scores)
                if mtype:
                    mbti_counter[mtype] += 1
    else:
        test_popularity = Counter()

    completion_rate = (
        100.0 * sum(1 for p in pcts if p >= DECIDED_MIN_PCT) / len(pcts)
        if pcts
        else 0.0
    )
    avg_tests = (
        sum(s.get("tests_completed_count", 0) for s in signals.values()) / len(signals)
        if signals
        else 0.0
    )

    payload = CohortReportsResponse(
        school_id=school.id,
        school_name=school.name,
        distribution_journey_status=[
            CohortBucket(code=s, label=s, count=int(c))
            for s, c in journey_counter.most_common()
        ],
        distribution_holland=[
            CohortBucket(code=k, label=k, count=int(v))
            for k, v in holland_counter.most_common(10)
        ],
        intereses=[
            InteresDelColegio(letra=k, nombre=NOMBRE_RIASEC[k], estudiantes=n)
            for k, n in Counter(letra_de.values()).most_common()
        ],
        distribution_mbti=[
            CohortBucket(code=k, label=k, count=int(v))
            for k, v in mbti_counter.most_common(8)
        ],
        completion_rate_pct=round(completion_rate, 2),
        avg_tests_per_student=round(avg_tests, 2),
        tests_sin_perfil=sum(
            1
            for s in signals.values()
            if s.get("tests_completed_count", 0) >= 1 and not s.get("has_consolidated_profile")
        ),
        most_popular_tests=[
            CohortBucket(code=t, label=t.upper(), count=int(c))
            for t, c in test_popularity.most_common(10)
        ],
        students_to_review=rows_perdido[:25],
        cached_at=now,
    )
    _REPORTS_CACHE[key] = (now_t, payload)
    return payload


# ============================================================================
# Cache invalidation · called when school data changes (logo, invite, accept)
# ============================================================================


def invalidate_cache(school_id: UUID) -> None:
    """Drop both caches for the given school (all its groups included)."""
    for cache in (_DASHBOARD_CACHE, _REPORTS_CACHE):
        for key in [k for k in cache if k.startswith(f"{school_id}:")]:
            cache.pop(key, None)


# ============================================================================
# Build StudentRow from User + signals
# ============================================================================


def build_student_row(
    user: User, signals: Dict[str, Any], now: Optional[datetime] = None
) -> StudentRow:
    now = now or datetime.utcnow()
    completion_pct = _pct(signals)
    status = classify_journey(
        completion_pct=completion_pct,
        last_active_at=user.updated_at,
        now=now,
    )
    return StudentRow(
        id=user.id,
        email=user.email,
        name=user.name,
        journey_status=status,
        completion_pct=completion_pct,
        tests_completed_count=signals.get("tests_completed_count", 0),
        has_consolidated_profile=signals.get("has_consolidated_profile", False),
        last_active_at=user.updated_at,
        invited_at=user.created_at,
        created_at=user.created_at,
    )


def grupo_de(
    db: DBSession, school_id: UUID, user_ids: List[UUID]
) -> Dict[UUID, Tuple[UUID, str]]:
    """{estudiante: (grupo, nombre)} · el más reciente si está en varios."""
    if not user_ids:
        return {}
    return {
        uid: (gid, rotulo)
        for uid, gid, rotulo in (
            db.query(StudentCohortAssignment.student_user_id, Cohort.id, Cohort.label)
            .join(Cohort, Cohort.id == StudentCohortAssignment.cohort_id)
            .filter(
                StudentCohortAssignment.student_user_id.in_(user_ids),
                Cohort.school_id == school_id,
                Cohort.archived_at.is_(None),
            )
            .order_by(StudentCohortAssignment.assigned_at.asc())
            .all()
        )
    }


def _edad(user: User) -> Optional[int]:
    if not user.birthdate:
        return None
    hoy = datetime.utcnow().date()
    nacio = user.birthdate
    return hoy.year - nacio.year - ((hoy.month, hoy.day) < (nacio.month, nacio.day))


# ============================================================================
# Student detail aggregator · GH-S9-BE-03
# ============================================================================


def build_student_detail(
    db: DBSession,
    user: User,
    *,
    read_only_for_caller: bool,
) -> StudentDetailResponse:
    sig = _student_signal(db, user)
    tests_rows = (
        db.query(VocationalTestResult)
        .filter(VocationalTestResult.user_id == user.id)
        .order_by(VocationalTestResult.created_at.desc())
        .all()
    )
    tests = [
        TestSummary(
            test_id=r.test_id,
            completed_at=r.created_at,
            source=r.source or "internal",
            scores=r.scores or {},
        )
        for r in tests_rows
    ]

    profile_row = (
        db.query(ConsolidatedProfileCache)
        .filter(
            ConsolidatedProfileCache.user_id == user.id,
            ConsolidatedProfileCache.invalidated_at.is_(None),
        )
        .first()
    )
    consolidated = None
    recommendations: List[RecommendationSummary] = []
    if profile_row:
        consolidated = profile_row.profile_data
        for rec in (profile_row.recommendations_data or [])[:25]:
            if not isinstance(rec, dict):
                continue
            recommendations.append(
                RecommendationSummary(
                    program_id=str(
                        rec.get("program_id") or rec.get("id") or rec.get("slug") or ""
                    ),
                    # Los nombres con que los guarda `RecommendedProgram`.
                    name=rec.get("program_name") or rec.get("name"),
                    fit_score=rec.get("match_score", rec.get("fit_score")),
                    rationale=rec.get("why_match") or rec.get("rationale"),
                )
            )

    # GH-S11.5-BE-06 · D-025 · Habeas Data filter (Ley 1581/2012 · Colombia · Art. 7+8)
    # Staff (psy · school_admin · super_admin) only sees `interest`/`constraint`/`decision`
    # entries · `reflection` and `manual` are private to the student · finalidad acotada.
    # Filter MUST live server-side · clients are never trusted with private content.
    _STAFF_VISIBLE_JOURNAL_TYPES = (
        JournalEntryType.INTEREST,
        JournalEntryType.CONSTRAINT,
        JournalEntryType.DECISION,
    )
    _STAFF_PRIVATE_JOURNAL_TYPES = (
        JournalEntryType.REFLECTION,
        JournalEntryType.MANUAL,
    )

    journal_rows = (
        db.query(JournalEntry)
        .join(JourneySession, JourneySession.id == JournalEntry.session_id)
        .filter(JourneySession.user_id == user.id)
        .filter(JournalEntry.entry_type.in_(_STAFF_VISIBLE_JOURNAL_TYPES))
        .order_by(JournalEntry.created_at.desc())
        .limit(50)
        .all()
    )
    journal = [
        JournalEntrySummary(
            id=j.id,
            entry_type=j.entry_type.value if hasattr(j.entry_type, "value") else str(j.entry_type),
            content=j.content,
            created_at=j.created_at,
            auto_generated=bool(j.auto_generated),
        )
        for j in journal_rows
    ]

    # Discreet count of private entries · transparency without content disclosure.
    private_entries_count = (
        db.query(func.count(JournalEntry.id))
        .join(JourneySession, JourneySession.id == JournalEntry.session_id)
        .filter(JourneySession.user_id == user.id)
        .filter(JournalEntry.entry_type.in_(_STAFF_PRIVATE_JOURNAL_TYPES))
        .scalar()
        or 0
    )

    saved_rows = (
        db.query(SavedOferta.oferta_id)
        .filter(SavedOferta.user_id == user.id)
        .all()
    )
    saved = [str(r[0]) for r in saved_rows]

    grupo = grupo_de(db, user.school_id, [user.id]).get(user.id, (None, None))
    ultimo_reporte = (
        db.query(Report.id, Report.created_at)
        .filter(Report.user_id == user.id)
        .order_by(Report.created_at.desc())
        .first()
    )

    return StudentDetailResponse(
        grade=user.grade,
        age=_edad(user),
        cohort_id=grupo[0],
        cohort_label=grupo[1],
        last_report_id=ultimo_reporte[0] if ultimo_reporte else None,
        last_report_at=ultimo_reporte[1] if ultimo_reporte else None,
        id=user.id,
        email=user.email,
        name=user.name,
        school_id=user.school_id,
        journey_status=sig["journey_status"],
        completion_pct=sig["completion_pct"],
        avance_pasos=sig["avance"].como_dict()["pasos"],
        onboarding_status=user.onboarding_status.value if hasattr(user.onboarding_status, "value") else str(user.onboarding_status),
        english_cefr_level=user.english_cefr_level,
        tests=tests,
        consolidated_profile=consolidated,
        recommendations=recommendations,
        journal_entries=journal,
        private_entries_count=int(private_entries_count),
        saved_offers=saved,
        last_active_at=user.updated_at,
        created_at=user.created_at,
        read_only_for_caller=read_only_for_caller,
    )
