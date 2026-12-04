"""Remote OrcaSlicer node management, enrollment, registration, and heartbeat routes."""

from __future__ import annotations

import hmac
from datetime import timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Response, status
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import bearer_scheme, require_super_admin
from app.database import get_db
from app.models import SlicerEnrollmentToken, SlicerNode, User, utcnow
from app.schemas import (
    SlicerEnrollmentTokenCreate,
    SlicerEnrollmentTokenCreatedOut,
    SlicerEnrollmentTokenOut,
    SlicerNodeCreate,
    SlicerNodeCreatedOut,
    SlicerNodeHeartbeatOut,
    SlicerNodeHeartbeatRequest,
    SlicerNodeOut,
    SlicerNodePatch,
    SlicerNodeRegisterOut,
    SlicerNodeRegisterRequest,
    SlicerNodeTestOut,
)
from app.services.remote_slicer import (
    compute_remote_concurrency_bonus,
    generate_enrollment_token,
    generate_node_token,
    hash_slicer_token,
    probe_slicer_node,
    validate_slicer_node_url,
)
from app.services.serializers import serialize_enrollment_token, serialize_slicer_node
from app.services.slice_queue import slice_queue

admin_router = APIRouter(prefix="/api/admin", tags=["admin-slicer-nodes"])
node_router = APIRouter(prefix="/api/slicer-nodes", tags=["slicer-nodes"])


def _validate_url_or_400(raw_url: str) -> str:
    try:
        return validate_slicer_node_url(raw_url)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "INVALID_NODE_URL", "message": str(exc)},
        ) from exc


def _refresh_queue_concurrency(db: Session) -> None:
    slice_queue.set_remote_concurrency(compute_remote_concurrency_bonus(db))


# ---------------------------------------------------------------------------
# Admin Node Management (Super Admin Only)
# ---------------------------------------------------------------------------


@admin_router.get("/slicer-nodes", response_model=list[SlicerNodeOut])
def admin_list_slicer_nodes(
    _admin: User = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> list[SlicerNodeOut]:
    nodes = list(
        db.scalars(select(SlicerNode).order_by(SlicerNode.priority.asc(), SlicerNode.id.asc()))
    )
    return [serialize_slicer_node(n) for n in nodes]


@admin_router.post(
    "/slicer-nodes",
    response_model=SlicerNodeCreatedOut,
    status_code=status.HTTP_201_CREATED,
)
def admin_create_slicer_node(
    body: SlicerNodeCreate,
    _admin: User = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> SlicerNodeCreatedOut:
    clean_url = _validate_url_or_400(body.base_url)

    existing = db.scalar(select(SlicerNode).where(SlicerNode.name == body.name))
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "NODE_NAME_EXISTS", "message": f"A slicer node named '{body.name}' already exists"},
        )

    supplied = (body.api_token or "").strip()
    if supplied:
        if len(supplied) < 8:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={"code": "INVALID_API_TOKEN", "message": "API token must be at least 8 characters"},
            )
        raw_token = supplied
    else:
        raw_token = generate_node_token()

    node = SlicerNode(
        name=body.name,
        base_url=clean_url,
        api_token=raw_token,
        api_token_hash=hash_slicer_token(raw_token),
        is_enabled=body.is_enabled,
        max_concurrency=body.max_concurrency,
        priority=body.priority,
        status="unknown",
    )
    db.add(node)
    db.commit()
    db.refresh(node)
    _refresh_queue_concurrency(db)
    return SlicerNodeCreatedOut(node=serialize_slicer_node(node), api_token=raw_token)


@admin_router.patch("/slicer-nodes/{node_id}", response_model=SlicerNodeOut)
def admin_patch_slicer_node(
    node_id: int,
    body: SlicerNodePatch,
    _admin: User = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> SlicerNodeOut:
    node = db.get(SlicerNode, node_id)
    if node is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "NODE_NOT_FOUND", "message": "Slicer node not found"},
        )

    fields = body.model_fields_set
    if "name" in fields and body.name is not None and body.name != node.name:
        dup = db.scalar(
            select(SlicerNode).where(SlicerNode.name == body.name, SlicerNode.id != node.id)
        )
        if dup is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={"code": "NODE_NAME_EXISTS", "message": f"A slicer node named '{body.name}' already exists"},
            )
        node.name = body.name

    if "base_url" in fields and body.base_url is not None:
        node.base_url = _validate_url_or_400(body.base_url)

    if "api_token" in fields and body.api_token is not None:
        supplied = body.api_token.strip()
        if supplied and not supplied.startswith("*") and "..." not in supplied:
            if len(supplied) < 8:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail={"code": "INVALID_API_TOKEN", "message": "API token must be at least 8 characters"},
                )
            node.api_token = supplied
            node.api_token_hash = hash_slicer_token(supplied)

    if "max_concurrency" in fields and body.max_concurrency is not None:
        node.max_concurrency = body.max_concurrency
    if "priority" in fields and body.priority is not None:
        node.priority = body.priority
    if "is_enabled" in fields and body.is_enabled is not None:
        node.is_enabled = body.is_enabled

    db.commit()
    db.refresh(node)
    _refresh_queue_concurrency(db)
    return serialize_slicer_node(node)


@admin_router.post("/slicer-nodes/{node_id}/rotate-token", response_model=SlicerNodeCreatedOut)
def admin_rotate_slicer_node_token(
    node_id: int,
    _admin: User = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> SlicerNodeCreatedOut:
    node = db.get(SlicerNode, node_id)
    if node is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "NODE_NOT_FOUND", "message": "Slicer node not found"},
        )

    raw_token = generate_node_token()
    node.api_token = raw_token
    node.api_token_hash = hash_slicer_token(raw_token)
    db.commit()
    db.refresh(node)
    return SlicerNodeCreatedOut(node=serialize_slicer_node(node), api_token=raw_token)


@admin_router.post("/slicer-nodes/{node_id}/test", response_model=SlicerNodeTestOut)
async def admin_test_slicer_node(
    node_id: int,
    _admin: User = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> SlicerNodeTestOut:
    node = db.get(SlicerNode, node_id)
    if node is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "NODE_NOT_FOUND", "message": "Slicer node not found"},
        )

    result = await probe_slicer_node(node.base_url, node.api_token)
    if result.ok:
        node.status = "online"
        node.last_seen_at = utcnow()
        node.last_error = None
        node.orca_version = result.orca_version
        node.node_version = result.node_version
        node.active_slices = result.active_slices
    elif result.status == "degraded":
        node.status = "degraded"
        node.last_seen_at = utcnow()
        node.last_error = result.detail
        node.orca_version = result.orca_version
        node.node_version = result.node_version
        node.active_slices = result.active_slices
    else:
        node.status = "offline"
        node.last_error = result.detail
        node.active_slices = 0

    db.commit()
    _refresh_queue_concurrency(db)
    return result


@admin_router.delete("/slicer-nodes/{node_id}", status_code=status.HTTP_204_NO_CONTENT)
def admin_delete_slicer_node(
    node_id: int,
    _admin: User = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> Response:
    node = db.get(SlicerNode, node_id)
    if node is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "NODE_NOT_FOUND", "message": "Slicer node not found"},
        )

    db.delete(node)
    db.commit()
    _refresh_queue_concurrency(db)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ---------------------------------------------------------------------------
# Admin Enrollment Tokens (Super Admin Only)
# ---------------------------------------------------------------------------


@admin_router.get("/slicer-enrollment-tokens", response_model=list[SlicerEnrollmentTokenOut])
def admin_list_enrollment_tokens(
    _admin: User = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> list[SlicerEnrollmentTokenOut]:
    tokens = list(
        db.scalars(
            select(SlicerEnrollmentToken).order_by(
                SlicerEnrollmentToken.created_at.desc(), SlicerEnrollmentToken.id.desc()
            )
        )
    )
    return [serialize_enrollment_token(t) for t in tokens]


@admin_router.post(
    "/slicer-enrollment-tokens",
    response_model=SlicerEnrollmentTokenCreatedOut,
    status_code=status.HTTP_201_CREATED,
)
def admin_create_enrollment_token(
    body: SlicerEnrollmentTokenCreate,
    _admin: User = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> SlicerEnrollmentTokenCreatedOut:
    raw_token = generate_enrollment_token()
    expires_at = (
        utcnow() + timedelta(hours=body.expires_in_hours)
        if body.expires_in_hours is not None
        else None
    )
    tok = SlicerEnrollmentToken(
        label=body.label,
        token_hash=hash_slicer_token(raw_token),
        token_prefix=raw_token[:12],
        max_uses=body.max_uses,
        uses_count=0,
        expires_at=expires_at,
    )
    db.add(tok)
    db.commit()
    db.refresh(tok)
    return SlicerEnrollmentTokenCreatedOut(
        token=serialize_enrollment_token(tok),
        raw_token=raw_token,
    )


@admin_router.delete("/slicer-enrollment-tokens/{token_id}", status_code=status.HTTP_204_NO_CONTENT)
def admin_revoke_enrollment_token(
    token_id: int,
    _admin: User = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> Response:
    tok = db.get(SlicerEnrollmentToken, token_id)
    if tok is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "ENROLLMENT_TOKEN_NOT_FOUND", "message": "Enrollment token not found"},
        )

    if tok.revoked_at is None:
        tok.revoked_at = utcnow()
        db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ---------------------------------------------------------------------------
# Node Self-Registration & Heartbeat (Token Authenticated)
# ---------------------------------------------------------------------------


@node_router.post(
    "/register",
    response_model=SlicerNodeRegisterOut,
    status_code=status.HTTP_201_CREATED,
)
def register_slicer_node(
    body: SlicerNodeRegisterRequest,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
    db: Session = Depends(get_db),
):
    raw_enrollment = (credentials.credentials or "").strip() if credentials else ""
    if not raw_enrollment:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "NOT_AUTHENTICATED", "message": "Enrollment bearer token required"},
        )

    cand_hash = hash_slicer_token(raw_enrollment)
    tok = db.scalar(
        select(SlicerEnrollmentToken).where(SlicerEnrollmentToken.token_hash == cand_hash)
    )
    if tok is None or not hmac.compare_digest(cand_hash, tok.token_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "INVALID_ENROLLMENT_TOKEN", "message": "Invalid enrollment token"},
        )

    if tok.revoked_at is not None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "ENROLLMENT_TOKEN_REVOKED", "message": "Enrollment token has been revoked"},
        )

    if tok.expires_at is not None:
        exp = tok.expires_at
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        if exp <= utcnow():
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail={"code": "ENROLLMENT_TOKEN_EXPIRED", "message": "Enrollment token has expired"},
            )

    if tok.max_uses is not None and tok.uses_count >= tok.max_uses:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "ENROLLMENT_TOKEN_EXHAUSTED", "message": "Enrollment token has reached max uses"},
        )

    clean_url = _validate_url_or_400(body.base_url)
    node_token = body.api_token.strip()
    node_token_hash = hash_slicer_token(node_token)

    existing = db.scalar(select(SlicerNode).where(SlicerNode.name == body.name))
    if existing is not None:
        if not existing.api_token_hash or not hmac.compare_digest(
            node_token_hash, existing.api_token_hash
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "NODE_NAME_CONFLICT",
                    "message": "A slicer node with this name is already registered with a different token",
                },
            )
        existing.base_url = clean_url
        existing.max_concurrency = body.max_concurrency
        existing.priority = body.priority
        existing.orca_version = body.orca_version
        existing.node_version = body.node_version
        existing.status = "online"
        existing.last_seen_at = utcnow()
        existing.last_error = None
        tok.uses_count += 1
        db.commit()
        db.refresh(existing)
        _refresh_queue_concurrency(db)
        out = SlicerNodeRegisterOut(
            node_id=existing.id,
            name=existing.name,
            status=existing.status,
            heartbeat_interval_seconds=30,
        )
        return JSONResponse(status_code=status.HTTP_200_OK, content=out.model_dump())

    node = SlicerNode(
        name=body.name,
        base_url=clean_url,
        api_token=node_token,
        api_token_hash=node_token_hash,
        is_enabled=True,
        max_concurrency=body.max_concurrency,
        priority=body.priority,
        status="online",
        orca_version=body.orca_version,
        node_version=body.node_version,
        active_slices=0,
        last_seen_at=utcnow(),
        last_error=None,
    )
    db.add(node)
    tok.uses_count += 1
    db.commit()
    db.refresh(node)
    _refresh_queue_concurrency(db)
    return SlicerNodeRegisterOut(
        node_id=node.id,
        name=node.name,
        status=node.status,
        heartbeat_interval_seconds=30,
    )


@node_router.post("/{node_id}/heartbeat", response_model=SlicerNodeHeartbeatOut)
def slicer_node_heartbeat(
    node_id: int,
    body: SlicerNodeHeartbeatRequest,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> SlicerNodeHeartbeatOut:
    raw_token = (credentials.credentials or "").strip() if credentials else ""
    if not raw_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "NOT_AUTHENTICATED", "message": "Node API token required"},
        )

    node = db.get(SlicerNode, node_id)
    if node is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "NODE_NOT_FOUND", "message": "Slicer node not found"},
        )

    cand_hash = hash_slicer_token(raw_token)
    if not node.api_token_hash or not hmac.compare_digest(cand_hash, node.api_token_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "INVALID_NODE_TOKEN", "message": "Invalid slicer node API token"},
        )

    node.status = body.status
    node.active_slices = body.active_slices
    node.last_seen_at = utcnow()
    if body.status == "online":
        node.last_error = None
    if body.orca_version is not None:
        node.orca_version = body.orca_version
    if body.node_version is not None:
        node.node_version = body.node_version
    if body.max_concurrency is not None:
        node.max_concurrency = body.max_concurrency

    db.commit()
    db.refresh(node)
    _refresh_queue_concurrency(db)
    return SlicerNodeHeartbeatOut(ok=True, node_id=node.id, is_enabled=bool(node.is_enabled))
