"""Request dependencies for the warehouse, pipeline and access scope."""

import logging
from typing import Annotated

from fastapi import Depends, HTTPException, Request

from ..access import AccessScope
from ..auth import access_service
from ..engine import Warehouse
from ..pipeline import Pipeline
from .auth import CurrentPrincipal, Db
from .warehouse_state import state

logger = logging.getLogger(__name__)


def get_warehouse(request: Request) -> Warehouse:
    """Load the warehouse pinned for this request, opening it if needed."""
    if (pinned := getattr(request.state, "warehouse", None)) is not None:
        return pinned
    try:
        warehouse = state.warehouse()
    except FileNotFoundError as error:
        logger.exception("Warehouse unavailable")
        raise HTTPException(503, "The data warehouse is unavailable.") from error
    request.state.warehouse = warehouse
    return warehouse


def get_pipeline() -> Pipeline:
    """Load the query pipeline or report that a required service is down."""
    try:
        return state.pipeline()
    except FileNotFoundError as error:
        logger.exception("Warehouse unavailable")
        raise HTTPException(503, "The data warehouse is unavailable.") from error
    except RuntimeError as error:
        logger.exception("Terminology service unavailable")
        raise HTTPException(503, "The terminology service is unavailable.") from error


def pinned_pipeline(request: Request, pipeline: Annotated[Pipeline, Depends(get_pipeline)]) -> Pipeline:
    """Pin the pipeline warehouse so a reload cannot build the scope against another version."""
    if (wh := getattr(pipeline, "wh", None)) is not None:
        request.state.warehouse = wh
    return pipeline


def get_scope(
    principal: CurrentPrincipal,
    db: Db,
    warehouse: Annotated[Warehouse, Depends(get_warehouse)],
) -> AccessScope:
    """The studies and fields the signed-in user may read, loaded fresh for every request."""
    scope = access_service.scope_for(db, principal.user_id, warehouse)
    # Returns the connection to the pool; an analysis can run for minutes.
    db.rollback()
    return scope


Scope = Annotated[AccessScope, Depends(get_scope)]
