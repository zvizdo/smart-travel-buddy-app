"""Tests for MCP resolve_trip_plan planner/draft RBAC enforcement."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from shared.services.trip_service import TripService


def _make_ctx(role: str, plan_status: str, active_plan_id: str = "p_active"):
    svc = TripService.__new__(TripService)
    svc._trip_repo = MagicMock()
    svc._trip_repo.get_or_raise = AsyncMock(
        return_value={
            "id": "t_1",
            "name": "Italy",
            "active_plan_id": active_plan_id,
            "participants": {"u1": {"role": role}},
        }
    )
    svc._plan_repo = MagicMock()
    svc._plan_repo.get_or_raise = AsyncMock(
        return_value={"id": active_plan_id, "status": plan_status}
    )

    app = MagicMock()
    app.trip_service = svc
    ctx = MagicMock()
    ctx.lifespan_context = app
    return ctx


@pytest.mark.asyncio
async def test_planner_blocked_from_mutating_active_plan():
    from mcpserver.src.tools._helpers import resolve_trip_plan

    ctx = _make_ctx(role="planner", plan_status="active")
    with (
        patch("mcpserver.src.tools._helpers.get_user_id", return_value="u1"),
        pytest.raises(PermissionError, match="draft plans"),
    ):
        await resolve_trip_plan(ctx, "t_1")


@pytest.mark.asyncio
async def test_planner_allowed_to_mutate_draft_plan():
    from mcpserver.src.tools._helpers import resolve_trip_plan

    ctx = _make_ctx(role="planner", plan_status="draft", active_plan_id="p_active")
    ctx.lifespan_context.trip_service._plan_repo.get_or_raise = AsyncMock(
        return_value={"id": "p_draft", "status": "draft"}
    )
    with patch("mcpserver.src.tools._helpers.get_user_id", return_value="u1"):
        uid, plan_id, name = await resolve_trip_plan(ctx, "t_1", "p_draft")

    assert (uid, plan_id, name) == ("u1", "p_draft", "Italy")


@pytest.mark.asyncio
async def test_planner_allowed_to_clone_active_plan():
    from mcpserver.src.tools._helpers import resolve_trip_plan

    ctx = _make_ctx(role="planner", plan_status="active")
    with patch("mcpserver.src.tools._helpers.get_user_id", return_value="u1"):
        uid, plan_id, name = await resolve_trip_plan(
            ctx, "t_1", require_editable=False
        )

    assert (uid, plan_id, name) == ("u1", "p_active", "Italy")


@pytest.mark.asyncio
async def test_admin_allowed_to_mutate_active_plan():
    from mcpserver.src.tools._helpers import resolve_trip_plan

    ctx = _make_ctx(role="admin", plan_status="active")
    with patch("mcpserver.src.tools._helpers.get_user_id", return_value="u1"):
        uid, plan_id, name = await resolve_trip_plan(ctx, "t_1")

    assert (uid, plan_id, name) == ("u1", "p_active", "Italy")


@pytest.mark.asyncio
async def test_viewer_rejected():
    from mcpserver.src.tools._helpers import resolve_trip_plan

    ctx = _make_ctx(role="viewer", plan_status="draft")
    with (
        patch("mcpserver.src.tools._helpers.get_user_id", return_value="u1"),
        pytest.raises(PermissionError, match="admin, planner"),
    ):
        await resolve_trip_plan(ctx, "t_1", "p_draft")
