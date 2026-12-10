"""Security regression tests for batch users IDOR, import_build RBAC, and token revocation."""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from backend.src.api.agent import ChatMessage, ImportBuildRequest, import_build
from backend.src.api.users import BatchUsersRequest, batch_users
from backend.src.auth.firebase_auth import get_current_user
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials

from shared.models import Participant, PlanStatus, Trip, TripRole


def _make_trip(participants: dict[str, TripRole]) -> Trip:
    now = datetime.now(UTC)
    return Trip(
        id="t_1",
        name="Eurotrip",
        created_by="admin_1",
        active_plan_id="p_existing",
        participants={
            uid: Participant(role=role, display_name=uid, joined_at=now)
            for uid, role in participants.items()
        },
        created_at=now,
        updated_at=now,
    )


class TestBatchUsersIDOR:
    @pytest.mark.asyncio
    async def test_with_trip_id_filters_out_non_participants(self):
        trip = _make_trip({"u1": TripRole.ADMIN, "u2": TripRole.VIEWER})
        trip_service = MagicMock()
        trip_service.get_trip = AsyncMock(return_value=trip)
        user_service = MagicMock()
        user_service.get_users_batch = AsyncMock(
            return_value={
                "u1": {"display_name": "U1", "location_tracking_enabled": False},
                "u2": {"display_name": "U2", "location_tracking_enabled": True},
            }
        )

        resp = await batch_users(
            body=BatchUsersRequest(user_ids=["u1", "u2", "outsider"], trip_id="t_1"),
            user={"uid": "u1"},
            user_service=user_service,
            trip_service=trip_service,
        )

        trip_service.get_trip.assert_awaited_once_with("t_1", "u1")
        user_service.get_users_batch.assert_awaited_once_with(["u1", "u2"])
        assert set(resp["users"].keys()) == {"u1", "u2"}

    @pytest.mark.asyncio
    async def test_without_trip_id_filters_to_co_participants(self):
        trip_service = MagicMock()
        trip_service.get_co_participant_ids = AsyncMock(return_value={"u1", "u2"})
        user_service = MagicMock()
        user_service.get_users_batch = AsyncMock(
            return_value={
                "u2": {"display_name": "U2", "location_tracking_enabled": False},
            }
        )

        resp = await batch_users(
            body=BatchUsersRequest(user_ids=["u2", "stranger"]),
            user={"uid": "u1"},
            user_service=user_service,
            trip_service=trip_service,
        )

        trip_service.get_co_participant_ids.assert_awaited_once_with("u1")
        user_service.get_users_batch.assert_awaited_once_with(["u2"])
        assert "stranger" not in resp["users"]

    @pytest.mark.asyncio
    async def test_with_unauthorized_trip_id_raises_permission_error(self):
        trip_service = MagicMock()
        trip_service.get_trip = AsyncMock(
            side_effect=PermissionError("You are not a participant of this trip")
        )
        user_service = MagicMock()
        user_service.get_users_batch = AsyncMock()

        with pytest.raises(PermissionError):
            await batch_users(
                body=BatchUsersRequest(user_ids=["u2"], trip_id="t_other"),
                user={"uid": "u1"},
                user_service=user_service,
                trip_service=trip_service,
            )
        user_service.get_users_batch.assert_not_awaited()


class TestImportBuildRBAC:
    @pytest.mark.asyncio
    async def test_admin_creates_active_plan_and_sets_active(self):
        trip = _make_trip({"admin_1": TripRole.ADMIN})
        trip_service = MagicMock()
        trip_service.get_trip = AsyncMock(return_value=trip)
        plan_repo = MagicMock()
        plan_repo.create_plan = AsyncMock()
        dag_service = MagicMock()
        dag_service.set_active_plan = AsyncMock()
        agent_result = MagicMock(
            summary="Built", node_count=2, edge_count=1, actions_taken=[]
        )
        agent_service = MagicMock()
        agent_service.build_dag = AsyncMock(return_value=agent_result)

        resp = await import_build(
            trip_id="t_1",
            body=ImportBuildRequest(messages=[ChatMessage(role="user", content="Paris")]),
            user={"uid": "admin_1"},
            trip_service=trip_service,
            agent_service=agent_service,
            dag_service=dag_service,
            plan_repo=plan_repo,
        )

        created_plan = plan_repo.create_plan.call_args[0][1]
        assert created_plan.status == PlanStatus.ACTIVE
        dag_service.set_active_plan.assert_awaited_once_with("t_1", created_plan.id)
        assert resp["plan_id"] == created_plan.id

    @pytest.mark.asyncio
    async def test_planner_creates_draft_plan_without_overwriting_active(self):
        trip = _make_trip({"admin_1": TripRole.ADMIN, "planner_1": TripRole.PLANNER})
        trip_service = MagicMock()
        trip_service.get_trip = AsyncMock(return_value=trip)
        plan_repo = MagicMock()
        plan_repo.create_plan = AsyncMock()
        dag_service = MagicMock()
        dag_service.set_active_plan = AsyncMock()
        agent_result = MagicMock(
            summary="Built draft", node_count=2, edge_count=1, actions_taken=[]
        )
        agent_service = MagicMock()
        agent_service.build_dag = AsyncMock(return_value=agent_result)

        resp = await import_build(
            trip_id="t_1",
            body=ImportBuildRequest(messages=[ChatMessage(role="user", content="Rome")]),
            user={"uid": "planner_1"},
            trip_service=trip_service,
            agent_service=agent_service,
            dag_service=dag_service,
            plan_repo=plan_repo,
        )

        created_plan = plan_repo.create_plan.call_args[0][1]
        assert created_plan.status == PlanStatus.DRAFT
        dag_service.set_active_plan.assert_not_awaited()
        assert resp["plan_id"] == created_plan.id

    @pytest.mark.asyncio
    async def test_viewer_is_rejected(self):
        trip = _make_trip({"viewer_1": TripRole.VIEWER})
        trip_service = MagicMock()
        trip_service.get_trip = AsyncMock(return_value=trip)

        with pytest.raises(PermissionError):
            await import_build(
                trip_id="t_1",
                body=ImportBuildRequest(messages=[]),
                user={"uid": "viewer_1"},
                trip_service=trip_service,
                agent_service=MagicMock(),
                dag_service=MagicMock(),
                plan_repo=MagicMock(),
            )


class TestFirebaseRevocationCheck:
    @pytest.mark.asyncio
    async def test_verify_id_token_enables_check_revoked(self):
        creds = HTTPAuthorizationCredentials(scheme="Bearer", credentials="tok123")
        with patch(
            "backend.src.auth.firebase_auth.auth.verify_id_token",
            return_value={"uid": "u1"},
        ) as mock_verify:
            result = await get_current_user(credentials=creds)

        assert result == {"uid": "u1"}
        mock_verify.assert_called_once_with("tok123", check_revoked=True)

    @pytest.mark.asyncio
    async def test_revoked_token_returns_401(self):
        from firebase_admin import auth as fb_auth

        creds = HTTPAuthorizationCredentials(scheme="Bearer", credentials="revoked_tok")
        with (
            patch(
                "backend.src.auth.firebase_auth.auth.verify_id_token",
                side_effect=fb_auth.RevokedIdTokenError("revoked"),
            ),
            pytest.raises(HTTPException) as exc_info,
        ):
            await get_current_user(credentials=creds)

        assert exc_info.value.status_code == 401
        assert exc_info.value.detail["error"]["message"] == "Revoked ID token"
