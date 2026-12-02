"""HTTP surface for label changes, board-disjoint blind verification and governance.

Primary paths follow the project's existing /api convention; a few semantic
aliases are registered for the same handlers so the workflow is discoverable
under the vocabulary used in the handoff brief.
"""
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from src.cache import write_allowed
from src.enums import Role
from src.errors import Problem
from src.security import current_user, require
from src.schemas.verification import (
    BoardScoreInput,
    EditionCreateInput,
    GlobalBoardScoreInput,
    LabelChangeBatchInput,
    LabelChangeInput,
    RecheckInput,
    RecheckSignInput,
)
from src.services import verification as service

router = APIRouter(tags=["Board verification governance"])

READ_USER = Depends(current_user)
ANALYST = Depends(require(Role.ANALYST))
REVIEWER = Depends(require(Role.REVIEWER))

Pagination = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0)]


def register(paths, endpoint, methods, **kwargs):
    """Register one handler on several equivalent paths."""
    for path in paths:
        router.add_api_route(path, endpoint, methods=methods, **kwargs)


# ---------------------------------------------------------------------------
# 换签记录
# ---------------------------------------------------------------------------

def record_label_change(data: LabelChangeInput, user=ANALYST):
    if not write_allowed(f"label-change:{user['id']}", 120):
        raise Problem(429, "label_change_limited", "Label-change quota reached.")
    return service.create_label_change(data, user["id"])


register(
    ["/label-changes", "/board-label-changes", "/sign-changes",
     "/label-records", "/board-mappings"],
    record_label_change, ["POST"], status_code=201,
)


def record_label_changes_batch(data: LabelChangeBatchInput, user=ANALYST):
    if not write_allowed(f"label-change-batch:{user['id']}", 60):
        raise Problem(429, "label_change_limited", "Label-change quota reached.")
    return service.create_label_changes_batch(data, user["id"])


register(["/label-changes/batch"], record_label_changes_batch, ["POST"], status_code=201)


def reconcile_label_changes(user=ANALYST):
    return service.reconcile_now(user["id"])


register(["/label-changes/reconcile"], reconcile_label_changes, ["POST"])


def list_label_changes(
    label: str | None = None,
    original_board: str | None = None,
    limit: Pagination = 30,
    offset: Offset = 0,
    _user=READ_USER,
):
    return service.list_label_changes(label, original_board, limit, offset)


register(["/label-changes", "/board-label-changes", "/label-records", "/board-mappings"],
         list_label_changes, ["GET"])


# ---------------------------------------------------------------------------
# 验版
# ---------------------------------------------------------------------------

def create_edition(data: EditionCreateInput, user=ANALYST):
    if not write_allowed(f"edition-create:{user['id']}", 60):
        raise Problem(429, "edition_limited", "Edition quota reached.")
    return service.create_edition(data, user["id"])


register(
    ["/verification-editions", "/editions", "/verification-versions"],
    create_edition, ["POST"], status_code=201,
)


def list_editions(
    status: str | None = Query(default=None, pattern=r"^(active|suspended|restored)$"),
    dataset_id: UUID | None = None,
    limit: Pagination = 30,
    offset: Offset = 0,
    _user=READ_USER,
):
    return service.list_editions(status, dataset_id, limit, offset)


register(
    ["/verification-editions", "/editions", "/verification-versions"],
    list_editions, ["GET"],
)


def edition_detail(edition_id: UUID, _user=READ_USER):
    return service.edition_detail(edition_id)


register(
    [
        "/verification-editions/{edition_id}",
        "/editions/{edition_id}",
        "/verification-versions/{edition_id}",
    ],
    edition_detail, ["GET"],
)


def eligible_boards(edition_id: UUID, _user=READ_USER):
    return service.eligible_boards(edition_id)


register(
    [
        "/verification-editions/{edition_id}/eligible-boards",
        "/editions/{edition_id}/eligible-boards",
        "/verification-editions/{edition_id}/board-candidates",
    ],
    eligible_boards, ["GET"],
)


def edition_work_orders(
    edition_id: UUID,
    capacity: Annotated[int, Query(ge=0, le=500)],
    _user=READ_USER,
):
    return service.edition_work_orders(edition_id, capacity)


register(
    [
        "/verification-editions/{edition_id}/work-orders",
        "/verification-editions/{edition_id}/work-orders-plan",
        "/editions/{edition_id}/work-orders",
        "/verification-editions/{edition_id}/claim-plan",
    ],
    edition_work_orders, ["GET"],
)


# ---------------------------------------------------------------------------
# 盲验评分台账（每次评分用的板可回读）
# ---------------------------------------------------------------------------

def score_edition_boards(edition_id: UUID, data: BoardScoreInput, user=ANALYST):
    if not write_allowed(f"board-score:{user['id']}", 240):
        raise Problem(429, "board_score_limited", "Board scoring quota reached.")
    return service.score_boards(edition_id, data, user["id"], round_name="blind")


register(
    [
        "/verification-editions/{edition_id}/board-scores",
        "/verification-editions/{edition_id}/scores",
        "/verification-editions/{edition_id}/blind-scores",
        "/verification-editions/{edition_id}/blind-verifications",
        "/editions/{edition_id}/board-scores",
        "/editions/{edition_id}/blind-scores",
    ],
    score_edition_boards, ["POST"], status_code=201,
)


def score_boards_global(data: GlobalBoardScoreInput, user=ANALYST):
    if not write_allowed(f"board-score:{user['id']}", 240):
        raise Problem(429, "board_score_limited", "Board scoring quota reached.")
    return service.score_boards(data.edition_id, BoardScoreInput(boards=data.boards),
                                user["id"], round_name="blind")


register(["/board-scores", "/blind-scores"], score_boards_global, ["POST"], status_code=201)


def list_board_scores(
    edition_id: UUID | None = None,
    physical_board: str | None = None,
    board_label: str | None = None,
    round: str | None = Query(default=None, pattern=r"^(blind|recheck)$"),
    limit: Pagination = 30,
    offset: Offset = 0,
    _user=READ_USER,
):
    return service.list_scores(edition_id, physical_board, board_label, round, limit, offset)


register(["/board-scores", "/blind-scores"], list_board_scores, ["GET"])


def board_score_detail(score_id: UUID, _user=READ_USER):
    return service.score_detail(score_id)


register(["/board-scores/{score_id}"], board_score_detail, ["GET"])


# ---------------------------------------------------------------------------
# 违规事件
# ---------------------------------------------------------------------------

def list_incidents(
    status: str | None = Query(default=None, pattern=r"^(open|resolved)$"),
    limit: Pagination = 30,
    offset: Offset = 0,
    _user=READ_USER,
):
    return service.list_incidents(status, limit, offset)


register(["/incidents"], list_incidents, ["GET"])


def incident_detail(incident_id: UUID, _user=READ_USER):
    return service.incident_detail(incident_id)


register(["/incidents/{incident_id}"], incident_detail, ["GET"])


# ---------------------------------------------------------------------------
# 复验与重签
# ---------------------------------------------------------------------------

def create_reverification(edition_id: UUID, data: RecheckInput, user=ANALYST):
    if not write_allowed(f"recheck:{user['id']}", 60):
        raise Problem(429, "recheck_limited", "Re-verification quota reached.")
    return service.create_recheck(edition_id, data, user["id"])


register(
    [
        "/verification-editions/{edition_id}/reverifications",
        "/verification-editions/{edition_id}/rechecks",
        "/verification-editions/{edition_id}/re-verifications",
        "/editions/{edition_id}/reverifications",
    ],
    create_reverification, ["POST"], status_code=201,
)


def list_reverifications(edition_id: UUID, _user=READ_USER):
    return service.edition_detail(edition_id)["reverifications"]


register(
    [
        "/verification-editions/{edition_id}/reverifications",
        "/verification-editions/{edition_id}/rechecks",
    ],
    list_reverifications, ["GET"],
)


def sign_reverification(recheck_id: UUID, data: RecheckSignInput, user=REVIEWER):
    return service.sign_recheck(recheck_id, data, user["id"])


register(
    ["/reverifications/{recheck_id}/sign", "/rechecks/{recheck_id}/sign"],
    sign_reverification, ["PUT"],
)
