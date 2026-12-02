"""Business orchestration for physical-board blind verification governance."""
from uuid import uuid4

from psycopg.errors import UniqueViolation

from src.database import pool
from src.domain import boards
from src.domain.handoff import plan as work_plan
from src.errors import Problem
from src.models import audit, datasets, runs
from src.models import verification as vmodels
from src.schemas.verification import (
    EditionCreateInput,
    LabelChangeBatchInput,
    LabelChangeInput,
    RecheckInput,
    RecheckSignInput,
    BoardScoreInput,
)


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

def _problem(status, code, detail, **extra):
    return Problem(status, code, detail, extra=extra or None)


def _score_public(row, reused=False):
    return {
        "id": str(row["id"]),
        "edition_id": str(row["edition_id"]),
        "edition_code": row.get("edition_code"),
        "fit_id": str(row["fit_id"]),
        "dataset_id": str(row["dataset_id"]),
        "round": row["round"],
        "physical_board": row["physical_board"],
        "board_label": row["board_label"],
        "board_labels": row["board_labels"],
        "label_change_id": str(row["label_change_id"]) if row.get("label_change_id") else None,
        "actor_id": str(row["actor_id"]),
        "actor_name": row.get("actor_name"),
        "microzone_count": row["microzone_count"],
        "metrics": row["metrics"],
        "records": row["records"],
        "created_at": row["created_at"],
        "reused_existing": reused,
    }


def _fit_public(fit):
    return {
        "id": str(fit["id"]),
        "edition_id": str(fit["edition_id"]),
        "cluster_count": fit["cluster_count"],
        "fields": fit["fields"],
        "seed": fit["seed"],
        "cutoff": fit["cutoff"],
        "centroids": fit["centroids_original"],
        "scaler_mean": fit["scaler_mean"],
        "scaler_scale": fit["scaler_scale"],
        "centroids_scaled": fit["centroids_scaled"],
        "profiles": fit["profiles"],
        "fit_boards": fit["fit_boards"],
        "fit_labels": fit["fit_labels"],
        "fit_row_count": len(fit["fit_row_ids"]),
        "created_at": fit["created_at"],
    }


def _edition_public(edition, fit=None):
    return {
        "id": str(edition["id"]),
        "code": edition["code"],
        "dataset_id": str(edition["dataset_id"]),
        "run_id": str(edition["run_id"]) if edition.get("run_id") else None,
        "created_by": str(edition["created_by"]),
        "creator": edition.get("creator"),
        "parameters": edition["parameters"],
        "status": edition["status"],
        "suspend_reason": edition["suspend_reason"],
        "open_incident_id": str(edition["open_incident_id"]) if edition.get("open_incident_id") else None,
        "suspended_at": edition["suspended_at"],
        "restored_at": edition["restored_at"],
        "created_at": edition["created_at"],
        "updated_at": edition["updated_at"],
        "fit": _fit_public(fit) if fit is not None else None,
    }


def _recheck_public(row):
    return {
        "id": str(row["id"]),
        "edition_id": str(row["edition_id"]),
        "fit_id": str(row["fit_id"]),
        "actor_id": str(row["actor_id"]),
        "actor_name": row.get("actor_name"),
        "board_score_ids": [str(value) for value in row["board_score_ids"]],
        "physical_boards": row["physical_boards"],
        "metrics": row["metrics"],
        "gate": row["gate"],
        "status": row["status"],
        "signer_id": str(row["signer_id"]) if row.get("signer_id") else None,
        "signer_name": row.get("signer_name"),
        "verdict": row["verdict"],
        "note": row["note"],
        "signed_at": row["signed_at"],
        "created_at": row["created_at"],
    }


def _incident_public(row):
    return {
        "id": str(row["id"]),
        "kind": row["kind"],
        "status": row["status"],
        "dedupe_key": row["dedupe_key"],
        "primary_edition_id": str(row["primary_edition_id"]) if row.get("primary_edition_id") else None,
        "primary_edition_code": row.get("primary_edition_code"),
        "counterpart_edition_id": str(row["counterpart_edition_id"]) if row.get("counterpart_edition_id") else None,
        "counterpart_edition_code": row.get("counterpart_edition_code"),
        "physical_board": row["physical_board"],
        "label": row["label"],
        "evidence": row["evidence"],
        "detected_at": row["detected_at"],
        "resolved_at": row["resolved_at"],
        "resolution_note": row["resolution_note"],
    }


def _rows_for_physical(rows, physical, mapping):
    return [row for row in rows if boards.resolve_label(row["board"], mapping) == physical]


def _matching_change_id(changes, board_labels, physical):
    label_set = set(board_labels or [])
    candidates = [
        change for change in changes
        if change["original_board"] == physical
        and (not label_set or change["label"] in label_set)
    ]
    if not candidates:
        candidates = [change for change in changes if change["original_board"] == physical]
    if not candidates:
        return None
    return max(candidates, key=boards.change_order_key)["id"]


def _reconcile(conn, actor_id):
    """Run identity reconciliation, persist incidents and suspend responsible editions."""
    changes = vmodels.all_label_changes(conn)
    scores = vmodels.all_board_scores(conn)
    fits = vmodels.all_fits(conn)
    findings = boards.analyze_reconciliation(changes, scores, fits)
    stored = []
    for finding in findings:
        incident = vmodels.insert_incident(
            conn,
            kind=finding["kind"],
            dedupe_key=finding["dedupe_key"],
            primary_edition_id=finding["primary_edition_id"],
            counterpart_edition_id=finding.get("counterpart_edition_id"),
            physical_board=finding.get("physical_board"),
            label=finding.get("label"),
            evidence=finding["evidence"],
        )
        if incident is None:
            existing = conn.execute(
                "SELECT * FROM verification_incidents WHERE dedupe_key=%s",
                (finding["dedupe_key"],),
            ).fetchone()
            if existing is not None:
                stored.append(vmodels.get_incident(conn, existing["id"]))
            continue
        audit.record(
            conn, actor_id, "incident.opened", incident["id"],
            {"kind": incident["kind"], "physical_board": incident["physical_board"],
             "primary_edition_id": str(incident["primary_edition_id"]) if incident["primary_edition_id"] else None},
        )
        if incident["primary_edition_id"] is not None:
            suspended = vmodels.suspend_edition(
                conn, incident["primary_edition_id"], finding["detail"][:500], incident["id"],
            )
            if suspended is not None:
                audit.record(
                    conn, actor_id, "claim.suspended", suspended["id"],
                    {"incident_id": str(incident["id"]), "kind": incident["kind"],
                     "reason": finding["detail"][:300]},
                )
        stored.append(vmodels.get_incident(conn, incident["id"]))
    return [_incident_public(item) for item in stored if item is not None]


# ---------------------------------------------------------------------------
# Label changes
# ---------------------------------------------------------------------------

def create_label_change(data: LabelChangeInput, actor_id):
    with pool.connection() as conn:
        change, created = vmodels.insert_label_change(
            conn,
            label=data.label, original_board=data.original_board,
            dataset_id=data.dataset_id, changed_at=data.changed_at,
            actor_id=actor_id, note=data.note,
        )
        audit.record(
            conn, actor_id, "label_change.recorded", change["id"],
            {"label": data.label, "original_board": data.original_board,
             "dataset_id": str(data.dataset_id) if data.dataset_id else None,
             "duplicate": not created},
        )
        findings = _reconcile(conn, actor_id)
        return {"change": dict(change), "created": created, "findings": findings}


def create_label_changes_batch(data: LabelChangeBatchInput, actor_id):
    with pool.connection() as conn:
        changes = []
        for item in data.records:
            change, created = vmodels.insert_label_change(
                conn,
                label=item.label, original_board=item.original_board,
                dataset_id=item.dataset_id, changed_at=item.changed_at,
                actor_id=actor_id, note=item.note,
            )
            changes.append(change)
            audit.record(
                conn, actor_id, "label_change.recorded", change["id"],
                {"label": item.label, "original_board": item.original_board,
                 "dataset_id": str(item.dataset_id) if item.dataset_id else None,
                 "duplicate": not created},
            )
        findings = _reconcile(conn, actor_id)
        return {"changes": [dict(change) for change in changes], "count": len(changes),
                "findings": findings}


def list_label_changes(label, original_board, limit, offset):
    with pool.connection() as conn:
        rows = vmodels.list_label_changes(conn, label, original_board, limit, offset)
    return [dict(row) for row in rows]


def reconcile_now(actor_id):
    with pool.connection() as conn:
        findings = _reconcile(conn, actor_id)
    return {"findings": findings, "count": len(findings)}


# ---------------------------------------------------------------------------
# Editions and frozen fits
# ---------------------------------------------------------------------------

def create_edition(data: EditionCreateInput, actor_id):
    with pool.connection() as conn:
        dataset = datasets.retrieve(conn, data.dataset_id)
        if dataset is None:
            raise _problem(404, "dataset_missing", "Observation batch was not found.")
        if data.run_id is not None:
            linked_run = runs.retrieve(conn, data.run_id)
            if linked_run is None:
                raise _problem(404, "run_missing", "The linked run was not found.")
            if linked_run["dataset_id"] != data.dataset_id:
                raise _problem(422, "run_dataset_mismatch",
                                "The linked run belongs to a different observation batch.")

        rows = dataset["rows"]
        changes = vmodels.all_label_changes(conn)
        mapping = boards.latest_mapping(changes)
        try:
            fit_boards = boards.select_fit_boards(rows, mapping, data.fit_boards)
            bundle = boards.fit_bundle(rows, data.cluster_count, fit_boards, mapping)
        except ValueError as error:
            raise _problem(422, "invalid_fit_partition", str(error)) from None

        code = data.code or f"ED-{uuid4().hex[:12].upper()}"
        try:
            edition = vmodels.insert_edition(
                conn, code=code, dataset_id=data.dataset_id, run_id=data.run_id,
                created_by=actor_id, parameters={"cluster_count": data.cluster_count},
            )
        except UniqueViolation:
            raise _problem(409, "edition_code_exists", f"Edition code '{code}' is already used.") from None
        fit = vmodels.insert_fit(
            conn, edition_id=edition["id"], cluster_count=data.cluster_count,
            bundle=bundle, created_by=actor_id,
        )
        audit.record(
            conn, actor_id, "edition.created", edition["id"],
            {"code": code, "dataset_id": str(data.dataset_id),
             "cluster_count": data.cluster_count, "fit_boards": bundle["fit_boards"],
             "fit_rows": len(bundle["fit_row_ids"])},
        )
        return _edition_public(edition, fit)


def edition_detail(edition_id):
    with pool.connection() as conn:
        edition = vmodels.get_edition(conn, edition_id)
        if edition is None:
            raise _problem(404, "edition_missing", "Verification edition was not found.")
        fit = vmodels.get_fit_by_edition(conn, edition_id)
        incidents = vmodels.list_incidents(conn, limit=100, offset=0)
        incidents = [_incident_public(i) for i in incidents
                     if str(i["primary_edition_id"]) == str(edition_id)
                     or str(i["counterpart_edition_id"]) == str(edition_id)]
        rechecks = [_recheck_public(row) for row in vmodels.list_reverifications(conn, edition_id)]
        scores = vmodels.list_board_scores(conn, edition_id=edition_id, limit=200, offset=0)
        gate = _edition_gate(conn, edition, fit)
    result = _edition_public(edition, fit)
    result.update({
        "incidents": incidents,
        "reverifications": rechecks,
        "score_count": len(scores),
        "blind_gate": gate,
    })
    return result


def list_editions(status, dataset_id, limit, offset):
    with pool.connection() as conn:
        rows = vmodels.list_editions(conn, status or None,
                                     dataset_id, limit, offset)
        result = []
        for row in rows:
            fit = vmodels.get_fit_by_edition(conn, row["id"])
            result.append(_edition_public(row, fit))
    return result


def eligible_boards(edition_id):
    with pool.connection() as conn:
        edition = vmodels.get_edition(conn, edition_id)
        if edition is None:
            raise _problem(404, "edition_missing", "Verification edition was not found.")
        fit = vmodels.get_fit_by_edition(conn, edition_id)
        dataset = datasets.retrieve(conn, edition["dataset_id"])
        changes = vmodels.all_label_changes(conn)
        mapping = boards.latest_mapping(changes)
        scores = vmodels.all_board_scores(conn)
        candidates = boards.candidate_board_statuses(
            dataset["rows"], mapping, fit["fit_boards"], scores, changes,
        )
    return {
        "edition_id": str(edition_id),
        "code": edition["code"],
        "fit_boards": fit["fit_boards"],
        "scored_physical_boards": sorted({score["physical_board"] for score in scores}),
        "boards": candidates,
    }


def assert_edition_claimable(conn, edition):
    if edition["status"] == "suspended":
        incident = None
        if edition.get("open_incident_id"):
            incident = vmodels.get_incident(conn, edition["open_incident_id"])
        raise _problem(
            409, "claim_suspended",
            f"Edition {edition['code']} is suspended pending remediation; order claims are paused.",
            edition_id=str(edition["id"]),
            incident=_incident_public(incident) if incident else None,
            remediation="Submit a re-verification on fresh boards and obtain reviewer re-signature.",
        )


# ---------------------------------------------------------------------------
# Blind board scoring (先出分者得)
# ---------------------------------------------------------------------------

def _edition_gate(conn, edition, fit):
    if fit is None:
        return None
    scores = vmodels.list_board_scores(conn, edition_id=edition["id"],
                                       round_name="blind", limit=1000, offset=0)
    if not scores:
        return None
    dataset = datasets.retrieve(conn, edition["dataset_id"])
    label_union = {label for score in scores for label in (score["board_labels"] or [])}
    rows = [row for row in dataset["rows"] if row["board"] in label_union]
    if not rows:
        return None
    return boards.blind_gate(rows, boards.bundle_from_row(fit))


def score_boards(edition_id, data: BoardScoreInput, actor_id, round_name="blind"):
    with pool.connection() as conn:
        edition = vmodels.get_edition(conn, edition_id)
        if edition is None:
            raise _problem(404, "edition_missing", "Verification edition was not found.")
        fit = vmodels.get_fit_by_edition(conn, edition_id)
        if fit is None:
            raise _problem(409, "fit_missing", "Edition has no frozen fit bundle.")
        dataset = datasets.retrieve(conn, edition["dataset_id"])
        rows = dataset["rows"]
        changes = vmodels.all_label_changes(conn)
        mapping = boards.latest_mapping(changes)
        bundle = boards.bundle_from_row(fit)

        targets = []
        seen = set()
        for token in data.boards:
            try:
                physical, _aliases = boards.resolve_token(token, rows, mapping, changes)
            except ValueError as error:
                raise _problem(422, "unknown_board", str(error)) from None
            if physical in seen:
                continue
            seen.add(physical)
            target_rows = _rows_for_physical(rows, physical, mapping)
            if not target_rows:
                raise _problem(422, "board_without_observations",
                               f"Board {physical} has no observations in the batch.")
            labels = sorted({row["board"] for row in target_rows})
            primary_label = token if token in {row["board"] for row in rows} else labels[0]
            targets.append({
                "token": token, "physical": physical, "labels": labels,
                "primary_label": primary_label, "rows": target_rows,
            })

        existing_list = vmodels.all_board_scores(conn)
        existing = {score["physical_board"]: score for score in existing_list}
        fit_set = set(fit["fit_boards"])
        status_by_physical = {
            candidate["physical_board"]: candidate["status"]
            for candidate in boards.candidate_board_statuses(
                rows, mapping, fit_set, existing_list, changes,
            )
        }
        graph = boards.build_identity_graph(changes, existing_list)

        def _graph_winner(target):
            roots = {graph.find(("physical", target["physical"]))}
            roots |= {graph.find(("label", label)) for label in target["labels"]}
            for score in existing_list:
                if graph.find(("physical", score["physical_board"])) in roots or \
                        graph.find(("label", score["board_label"])) in roots:
                    return score
            return None

        for target in targets:
            if target["physical"] in fit_set or status_by_physical.get(target["physical"]) == "fit":
                raise _problem(
                    409, "board_used_in_fit",
                    f"Board {target['physical']} participated in this edition's fit; "
                    "fit and blind verification must use disjoint physical boards.",
                    physical_board=target["physical"],
                )
            winner = existing.get(target["physical"]) or _graph_winner(target)
            if winner is not None:
                # A board that has already produced a score leaves the blind pool
                # for good; the first score is the one that counts (first-score-wins).
                raise _problem(
                    409, "board_already_scored",
                    f"Board {target['physical']} has already produced a score "
                    f"({winner['board_label']} / {winner['physical_board']}) by edition "
                    f"{winner['edition_code']}; use a board that has neither joined this "
                    "edition's fit nor produced a score.",
                    physical_board=target["physical"],
                    winning_edition_id=str(winner["edition_id"]),
                    winning_score_id=str(winner["id"]),
                )

        scored = []
        for target in targets:
            records, metrics = boards.score_rows(target["rows"], bundle)
            change_id = _matching_change_id(changes, target["labels"], target["physical"])
            try:
                score = vmodels.insert_board_score(
                    conn, edition_id=edition["id"], fit_id=fit["id"],
                    dataset_id=edition["dataset_id"], round_name=round_name,
                    physical_board=target["physical"], board_label=target["primary_label"],
                    board_labels=target["labels"], label_change_id=change_id,
                    actor_id=actor_id, records=records, metrics=metrics,
                )
            except UniqueViolation:
                with pool.connection() as winner_conn:
                    winner = vmodels.get_board_score_by_physical(winner_conn, target["physical"])
                raise _problem(
                    409, "board_already_scored",
                    f"Board {target['physical']} was scored first by edition "
                    f"{winner['edition_code'] if winner else 'another edition'}; "
                    "switch to another board.",
                    physical_board=target["physical"],
                    winning_edition_id=str(winner["edition_id"]) if winner else None,
                    winning_score_id=str(winner["id"]) if winner else None,
                ) from None
            audit.record(
                conn, actor_id, "board.score_recorded", score["id"],
                {"edition_id": str(edition["id"]), "physical_board": target["physical"],
                 "board_label": target["primary_label"], "board_labels": target["labels"],
                 "round": round_name, "microzones": len(records),
                 "fit_id": str(fit["id"])},
            )
            scored.append(_score_public(score))

        gate = _edition_gate(conn, edition, fit) if round_name == "blind" else None
        return {
            "edition_id": str(edition["id"]),
            "code": edition["code"],
            "round": round_name,
            "scores": scored,
            "count": len(scored),
            "blind_gate": gate,
        }


def list_scores(edition_id, physical_board, board_label, round_name, limit, offset):
    if edition_id is not None:
        with pool.connection() as conn:
            if vmodels.get_edition(conn, edition_id) is None:
                raise _problem(404, "edition_missing", "Verification edition was not found.")
    with pool.connection() as conn:
        rows = vmodels.list_board_scores(
            conn, edition_id=edition_id, physical_board=physical_board,
            board_label=board_label, round_name=round_name or None,
            limit=limit, offset=offset,
        )
    return [_score_public(row) for row in rows]


def score_detail(score_id):
    with pool.connection() as conn:
        row = vmodels.get_board_score(conn, score_id)
    if row is None:
        raise _problem(404, "score_missing", "Board score was not found.")
    return _score_public(row)


# ---------------------------------------------------------------------------
# Re-verification with the original frozen centroid and scale
# ---------------------------------------------------------------------------

def create_recheck(edition_id, data: RecheckInput, actor_id):
    with pool.connection() as conn:
        edition = vmodels.get_edition(conn, edition_id)
        if edition is None:
            raise _problem(404, "edition_missing", "Verification edition was not found.")
        if edition["status"] != "suspended":
            raise _problem(
                409, "edition_not_suspended",
                "Re-verification remediation is only required for a suspended edition.",
            )
        fit = vmodels.get_fit_by_edition(conn, edition_id)
        dataset = datasets.retrieve(conn, edition["dataset_id"])
        rows = dataset["rows"]
        changes = vmodels.all_label_changes(conn)
        mapping = boards.latest_mapping(changes)
        bundle = boards.bundle_from_row(fit)
        fit_set = set(fit["fit_boards"])
        all_scores = vmodels.all_board_scores(conn)
        status_by_physical = {
            candidate["physical_board"]: candidate["status"]
            for candidate in boards.candidate_board_statuses(
                rows, mapping, fit_set, all_scores, changes,
            )
        }

        if data.boards:
            selected = []
            seen = set()
            for token in data.boards:
                try:
                    physical, _ = boards.resolve_token(token, rows, mapping, changes)
                except ValueError as error:
                    raise _problem(422, "unknown_board", str(error)) from None
                if physical in seen:
                    continue
                seen.add(physical)
                status = status_by_physical.get(physical, "available")
                if status == "fit" or physical in fit_set:
                    raise _problem(409, "board_used_in_fit",
                                   f"Recheck board {physical} participated in this edition's fit.")
                if status == "scored":
                    raise _problem(409, "board_already_scored",
                                   f"Recheck board {physical} (or one of its label aliases) already produced a score.")
                selected.append(physical)
        else:
            available = [
                item["physical_board"]
                for item in boards.candidate_board_statuses(
                    rows, mapping, fit_set, all_scores, changes,
                )
                if item["status"] == "available"
            ]
            if data.max_boards is not None:
                available = available[: data.max_boards]
            selected = available

        if not selected:
            raise _problem(
                409, "no_eligible_boards",
                "No board is available for re-verification: every board either joined the "
                "original fit or already produced a score (including label aliases).",
            )

        score_ids = []
        board_summaries = []
        all_target_rows = []
        total_review = 0
        total_zones = 0
        for physical in selected:
            target_rows = _rows_for_physical(rows, physical, mapping)
            all_target_rows.extend(target_rows)
            records, metrics = boards.score_rows(target_rows, bundle)
            labels = sorted({row["board"] for row in target_rows})
            change_id = _matching_change_id(changes, labels, physical)
            try:
                score = vmodels.insert_board_score(
                    conn, edition_id=edition["id"], fit_id=fit["id"],
                    dataset_id=edition["dataset_id"], round_name="recheck",
                    physical_board=physical, board_label=labels[0], board_labels=labels,
                    label_change_id=change_id, actor_id=actor_id,
                    records=records, metrics=metrics,
                )
            except UniqueViolation:
                raise _problem(409, "board_already_scored",
                               f"Recheck board {physical} was scored concurrently; choose another.") from None
            score_ids.append(score["id"])
            total_review += metrics["review_count"]
            total_zones += metrics["microzones"]
            board_summaries.append({"physical_board": physical, **metrics})
            audit.record(
                conn, actor_id, "board.score_recorded", score["id"],
                {"edition_id": str(edition["id"]), "physical_board": physical,
                 "round": "recheck", "microzones": len(records), "fit_id": str(fit["id"])},
            )

        gate = boards.blind_gate(all_target_rows, bundle)
        metrics_summary = {
            "boards": board_summaries,
            "board_count": len(selected),
            "microzone_count": total_zones,
            "review_count": total_review,
            "frozen_fit_id": str(fit["id"]),
            "centroid_and_scale_reused": True,
        }
        recheck = vmodels.insert_reverification(
            conn, edition_id=edition["id"], fit_id=fit["id"], actor_id=actor_id,
            board_score_ids=[str(value) for value in score_ids],
            physical_boards=selected, metrics=metrics_summary, gate=gate,
        )
        audit.record(
            conn, actor_id, "recheck.created", recheck["id"],
            {"edition_id": str(edition["id"]), "boards": selected,
             "gate_observed": gate["observed"], "gate_eligible": gate["eligible"]},
        )
        return _recheck_public(vmodels.get_reverification(conn, recheck["id"]))


def sign_recheck(recheck_id, data: RecheckSignInput, reviewer_id):
    with pool.connection() as conn:
        recheck = vmodels.get_reverification(conn, recheck_id, lock=True)
        if recheck is None:
            raise _problem(404, "recheck_missing", "Re-verification order was not found.")
        if recheck["status"] != "awaiting_signature":
            if recheck["verdict"] == data.verdict.value and recheck["note"] == data.note:
                return _recheck_public(vmodels.get_reverification(conn, recheck_id))
            raise _problem(409, "signature_finalized", "This re-verification already has a final re-signature.")
        if data.verdict.value == "approve" and not recheck["gate"]["eligible"]:
            raise _problem(
                409, "gate_not_met",
                f"Re-verification metric {recheck['gate']['observed']} did not meet the "
                f"threshold {recheck['gate']['threshold']}; it cannot be signed off.",
                gate=recheck["gate"],
            )
        updated = vmodels.sign_reverification(
            conn, recheck_id, reviewer_id, data.verdict.value, data.note,
        )
        audit.record(
            conn, reviewer_id, "recheck.signed", recheck_id,
            {"verdict": data.verdict.value, "gate_eligible": recheck["gate"]["eligible"]},
        )
        restored_edition = None
        if data.verdict.value == "approve":
            restored_edition = vmodels.restore_edition(conn, recheck["edition_id"])
            note = (
                f"复验达标（{recheck['gate']['metric']}={recheck['gate']['observed']} "
                f">= {recheck['gate']['threshold']}）并由审核员重签：{data.note}"
            )[:600]
            resolved = vmodels.resolve_open_incidents_for_edition(
                conn, recheck["edition_id"], note,
            )
            audit.record(
                conn, reviewer_id, "claim.restored", recheck["edition_id"],
                {"reverification_id": str(recheck_id),
                 "incidents_resolved": [str(row["id"]) for row in resolved]},
            )
        return {
            "reverification": _recheck_public(vmodels.get_reverification(conn, recheck_id)),
            "edition": _edition_public(vmodels.get_edition(conn, recheck["edition_id"])),
        }


# ---------------------------------------------------------------------------
# Incidents read-back and order claiming
# ---------------------------------------------------------------------------

def list_incidents(status, limit, offset):
    with pool.connection() as conn:
        rows = vmodels.list_incidents(conn, status or None, limit, offset)
    return [_incident_public(row) for row in rows]


def incident_detail(incident_id):
    with pool.connection() as conn:
        row = vmodels.get_incident(conn, incident_id)
    if row is None:
        raise _problem(404, "incident_missing", "Incident was not found.")
    return _incident_public(row)


def edition_work_orders(edition_id, capacity):
    """Generate the shift claim plan (领单) for an edition's scored microzones."""
    with pool.connection() as conn:
        edition = vmodels.get_edition(conn, edition_id)
        if edition is None:
            raise _problem(404, "edition_missing", "Verification edition was not found.")
        assert_edition_claimable(conn, edition)
        score_rows = vmodels.list_board_scores(conn, edition_id=edition_id, limit=5000, offset=0)
        gate = _edition_gate(conn, edition, vmodels.get_fit_by_edition(conn, edition_id))

    records = []
    board_by_record = {}
    for score in score_rows:
        for record in score["records"]:
            records.append(record)
            board_by_record[record["id"]] = score["physical_board"]
    plan = work_plan(records, capacity)
    for item in plan["items"]:
        item["physical_board"] = board_by_record.get(item["id"])
        item["edition_code"] = edition["code"]
    return {
        **plan,
        "capacity": capacity,
        "edition_id": str(edition["id"]),
        "edition_code": edition["code"],
        "edition_status": edition["status"],
        "blind_gate": gate,
        "dataset_id": str(edition["dataset_id"]),
    }


def assert_run_claim_allowed(run_id):
    """Block the legacy release allocation when a linked edition is suspended."""
    with pool.connection() as conn:
        suspended = [
            edition for edition in vmodels.editions_for_run(conn, run_id)
            if edition["status"] == "suspended"
        ]
        if suspended:
            edition = suspended[0]
            incident = edition.get("open_incident_id") and vmodels.get_incident(
                conn, edition["open_incident_id"],
            )
            raise _problem(
                409, "claim_suspended",
                f"Run {run_id} is linked to suspended edition {edition['code']}; "
                "order claims are paused until re-verification and re-signature.",
                edition_id=str(edition["id"]),
                incident=_incident_public(incident) if incident else None,
            )
