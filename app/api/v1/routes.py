"""Routes API endpoints.

Sprint 6 update (BE-09): authenticated students with cached recommendations
will see those programs surface as Routes in the legacy journey UI. The
underlying source of truth becomes `RecommendedProgram` (filtered against
the Mentoring catalog), instead of free-form AI-generated routes. The
free-form fallback is preserved for anonymous sessions / users without a
consolidated profile yet.
"""

from datetime import datetime
from uuid import UUID, uuid4
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session as DBSession

from app.db.database import get_db
from app.db.models import (
    ConsolidatedProfileCache,
    Route,
    RouteStatus,
    Session,
    User,
)
from app.schemas.journey import RouteResponse, RouteStatusUpdate
from app.services.journey_service import get_session
from app.api.v1.auth import get_current_user
from app.api.v1.llave_plan import requiere
from app.core.access import assert_session_access

router = APIRouter(prefix="/routes", tags=["routes"])


def _routes_from_cached_recommendations(
    cache: ConsolidatedProfileCache,
    session_id: UUID,
) -> List[Route]:
    """Map cached `recommendations_data` (JSONB) → list of Route-like objects
    for the legacy GET endpoint. These are NOT persisted unless the journey
    explicitly saves them. The shape matches `RouteResponse`.
    """
    from app.services.texto_visible import (
        nombre_de_programa,
        paises_visibles,
        presupuesto_visible,
    )

    out: List[Route] = []
    recs = cache.recommendations_data or []
    for idx, r in enumerate(recs):
        try:
            nombre = nombre_de_programa(r.get("program_name")) or "Programa recomendado"
            # Auditoría UI/UX 29-11 (ofertas R-7): esto decía "Categoría: — ·
            # Países: USA" y "Revisa el programa en el catálogo (wilson-college)".
            # Un guion y un slug se leen como un error: se dice solo lo que hay,
            # en español, y el siguiente paso nombra el programa.
            paises = paises_visibles(r.get("countries") or [])
            presupuesto = presupuesto_visible(r.get("budget_tier"))
            partes = []
            if paises:
                partes.append(f"Estudias en {', '.join(paises)}")
            if presupuesto:
                partes.append(f"presupuesto {presupuesto}")
            como_se_ve = (
                " · ".join(partes) + "."
                if partes
                else "El país, el costo y las fechas los confirma tu asesor."
            )
            route = Route(
                id=uuid4(),
                session_id=session_id,
                key=str(r.get("program_id") or f"rec_{idx}"),
                name=nombre,
                why=r.get("why_match") or "",
                what_it_looks_like=como_se_ve,
                next_step=(
                    f"Mira {nombre} en Programas y pregúntale a Hopper lo que "
                    "quieras saber."
                ),
                status=RouteStatus.ACTIVE,
                is_primary=(idx == 0),
            )
            # Hack: SQLAlchemy needs created_at/updated_at on the unpersisted
            # instance for the response_model serializer. Set them in-memory.
            route.created_at = cache.generated_at or datetime.utcnow()
            route.updated_at = cache.updated_at or datetime.utcnow()
            out.append(route)
        except Exception:
            continue
    return out


@router.get("/{session_id}", response_model=List[RouteResponse])
def get_routes(
    session_id: UUID,
    db: DBSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Get all routes for a session.

    GH-F1-IDOR: requires authentication + session ownership.

    Sprint 6: if the session has an authenticated user with a cached
    consolidated profile, surface RecommendedProgram[] as the canonical
    list of routes. Falls back to whatever has been persisted in the
    `routes` table for backwards compatibility.
    """
    session = assert_session_access(session_id, current_user, db)

    # Try cached recommendations first (new in S6 · BE-09)
    if session.user_id:
        cache: Optional[ConsolidatedProfileCache] = (
            db.query(ConsolidatedProfileCache)
            .filter(ConsolidatedProfileCache.user_id == session.user_id)
            .first()
        )
        if (
            cache
            and cache.invalidated_at is None
            and cache.recommendations_data
            and isinstance(cache.recommendations_data, list)
            and len(cache.recommendations_data) > 0
        ):
            return _routes_from_cached_recommendations(cache, session_id)

    # Fallback · legacy behavior (anonymous · or user without recs yet)
    routes = (
        db.query(Route)
        .filter(Route.session_id == session_id)
        .order_by(Route.is_primary.desc(), Route.created_at.desc())
        .all()
    )

    return routes


# X-5 · Sprint 4 · generar rutas llama a la IA y no tenía llave. Las rutas son
# caminos con programas concretos: `programas` (pago), igual que el catálogo.
@router.post("/{session_id}/generate", response_model=List[RouteResponse], dependencies=[Depends(requiere("programas"))])
def generate_routes_for_session(
    session_id: UUID,
    db: DBSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Genera rutas a partir de los tests, **sin exigir terminar el journey**.

    Verónica hizo tests, abandonó el journey a mitad y vio "Rutas" vacía:
    *"¿por qué todavía no sale nada?"*. Hasta §1 las rutas sólo existían al
    llegar al paso 16 de 17, así que su pantalla estaba vacía por diseño.

    **Por qué un POST y no generar dentro del GET.** Meter una llamada de IA en
    un GET lo vuelve lento e impredecible; el proyecto ya resuelve esto al lado
    con las recomendaciones (`recommendations.py`), que generan aparte. El GET
    sigue siendo de sólo lectura.

    Requiere **al menos un test**: sin eso las rutas serían las mismas que ya
    salen del journey y no aportarían nada nuevo.
    """
    from app.services.ai_service import generate_routes
    from app.services.journey_service import _owner_activities
    from app.services.recommendation_service import user_has_tests
    from app.services.test_interpretation_service import format_tests_for_prompt

    session = assert_session_access(session_id, current_user, db)

    if not user_has_tests(db, current_user):
        # Sin tests todavía no hay con qué generar. Era un 409 `no_tests_yet` que
        # la pantalla ya trataba como "estado vacío", pero ensuciaba la consola
        # de cada estudiante en cada visita (auditoría 2026-11-02, R-2): una
        # lista vacía dice lo mismo sin parecer un error.
        return []

    tests_block = format_tests_for_prompt(db, current_user.id)
    salida = generate_routes(
        session.answers or {},
        str(session.id),
        db=db,
        user_id=current_user.id,
        onboarding=current_user.onboarding_answers or {},
        tests_block=tests_block,
        # JR-7 · sus logros fuera del aula. El camino del journey
        # (`journey_service`, línea 481) ya los pasaba; este endpoint no, así
        # que las rutas salían distintas según por dónde se hubieran pedido —
        # y justo por aquí entra quien abandonó el journey a mitad, que es el
        # caso que pidió la clienta. "Capitana del equipo de vóleibol" volvía a
        # perderse exactamente donde ella dijo que se perdía.
        activities=_owner_activities(db, session),
    )

    # Se reemplazan las rutas previas de esta sesión: son la versión sin tests
    # de lo mismo, y dejarlas conviviendo le mostraría dos juegos de rutas
    # contradictorios sin forma de saber cuál manda.
    db.query(Route).filter(Route.session_id == session.id).delete()

    creadas: List[Route] = []
    for idx, r in enumerate(salida.routes):
        fila = Route(
            session_id=session.id,
            key=r.key,
            name=r.name,
            why=r.why,
            what_it_looks_like=r.what_it_looks_like,
            next_step=r.next_step,
            evidence=list(r.evidence or []),
            is_generic=bool(r.is_generic),
            status=RouteStatus.ACTIVE,
            is_primary=(idx == 0),
        )
        db.add(fila)
        creadas.append(fila)
    db.commit()
    for fila in creadas:
        db.refresh(fila)

    return creadas


@router.post("/{session_id}/{route_id}/status", response_model=RouteResponse)
def update_route_status(
    session_id: UUID,
    route_id: UUID,
    status_update: RouteStatusUpdate,
    db: DBSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Update route status (active/paused/primary).

    GH-F1-IDOR: requires authentication + session ownership.
    """
    assert_session_access(session_id, current_user, db)

    route = (
        db.query(Route)
        .filter(Route.id == route_id, Route.session_id == session_id)
        .first()
    )
    if not route:
        raise HTTPException(status_code=404, detail="Ruta no encontrada.")

    if status_update.status is not None:
        route.status = RouteStatus(status_update.status)
        # If pausing, can't be primary
        if status_update.status == "paused":
            route.is_primary = False

    if status_update.is_primary is not None:
        if status_update.is_primary:
            # Unset other primaries
            db.query(Route).filter(
                Route.session_id == session_id,
                Route.id != route_id,
            ).update({"is_primary": False})
        route.is_primary = status_update.is_primary

    db.commit()
    db.refresh(route)

    return route


@router.post("/{session_id}/{route_id}/primary", response_model=RouteResponse)
def set_route_primary(
    session_id: UUID,
    route_id: UUID,
    db: DBSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Set a route as the primary route.

    GH-F1-IDOR: requires authentication + session ownership.
    """
    assert_session_access(session_id, current_user, db)

    route = (
        db.query(Route)
        .filter(Route.id == route_id, Route.session_id == session_id)
        .first()
    )
    if not route:
        raise HTTPException(status_code=404, detail="Ruta no encontrada.")

    # Unset all other primaries
    db.query(Route).filter(
        Route.session_id == session_id,
        Route.id != route_id,
    ).update({"is_primary": False})

    route.is_primary = True
    route.status = RouteStatus.ACTIVE

    db.commit()
    db.refresh(route)

    return route
