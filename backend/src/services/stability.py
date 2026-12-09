"""Stability handoff service.

Owns the stability assessment lifecycle for a run:

* every successful computation is assessed and its per-record outcomes are
  persisted with the original numbering basis;
* the cross-batch ``new normal`` adjudication combines earlier batches with the
  unreleased scope;
* inversion records are dispositioned as ``exclude`` (supplementary check) or
  ``regrade`` (this-batch consumption calibration), plus explicit ``keep``;
* issuing a handoff freezes an immutable snapshot (idempotent per run);
* late arrivals refresh only runs whose handoff has not been issued.
"""
import logging
from datetime import date, datetime
from uuid import UUID

from src.database import pool
from src.domain import decision as decision_domain
from src.domain import stability as stab
from src.domain.algorithm import evaluate
from src.domain.contract import RESOURCE
from src.domain.stability import (
    EXCLUDE, KEEP, PENDING, REGRADE,
    ACTION_RELEASE_USABLE_TIERS,
)
from src.errors import Problem
from src.models import audit, handoffs, reviews as reviews_model, runs as runs_model
from src.domain.contract import Parameters

logger = logging.getLogger(__name__)

ACTION_SYNONYMS = {
    "exclude": EXCLUDE, "quarantine": EXCLUDE, "recheck": EXCLUDE,
    "supplement": EXCLUDE, "supplementary_check": EXCLUDE, "exit": EXCLUDE,
    "退出交接补查": EXCLUDE, "补查": EXCLUDE, "退出": EXCLUDE,
    "regrade": REGRADE, "recalibrate": REGRADE, "retier": REGRADE,
    "re_tier": REGRADE, "重定档": REGRADE, "重新定档": REGRADE,
    "keep": KEEP, "accept": KEEP, "retain": KEEP, "保留": KEEP,
    "reset": PENDING, "pending": PENDING, "重置": PENDING,
}


def json_safe(value):
    """Convert ORM-ish values (UUID/datetime) to JSON-native types for jsonb."""
    if isinstance(value, dict):
        return {str(key): json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [json_safe(item) for item in value]
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return value


# --------------------------------------------------------------------------- #
# Report construction and persistence (used by the worker and late refresh)
# --------------------------------------------------------------------------- #

def build_report(dataset, parameters):
    """Run the ordinal encoding and the stability engine for one dataset."""
    result = evaluate(dataset["rows"], parameters)
    records = result["records"]
    if not records or any(set(record) != set(records[0]) for record in records):
        raise ValueError("Calculation returned inconsistent output rows.")
    stability = stab.assess_stability(records)
    report = {
        "dataset_sha256": dataset["checksum"],
        "observations": dataset["row_count"],
        "metrics": result["metrics"],
        "diagnostics": result["diagnostics"],
        "handoff": decision_domain.handoff(result, stability),
        "stability": stability,
        "artifact": {"columns": list(records[0]), "records": records},
    }
    return report, stability


def attach_adjudication(conn, run_id, stability):
    history = handoffs.history_for_adjudication(conn, run_id)
    scope = handoffs.unreleased_scope(conn)
    stability["adjudication"] = stab.adjudicate_regime(stability, history, scope)
    stability["recommendation"] = stability["adjudication"]["recommendation"]
    return stability["adjudication"]


def current_resolution(conn, run_id, stability):
    """Authoritative resolution summary from the persisted item dispositions."""
    counts = handoffs.disposition_counts(conn, run_id)
    pending_rows = handoffs.list_items(conn, run_id, flag="inverted",
                                       disposition=PENDING, limit=5000, offset=0)
    pending_ids = [row["record_id"] for row in pending_rows]
    inverted_total = int(stability["counts"]["inverted"])
    status = "stable" if stability["status"] == stab.STABLE else (
        "resolved" if not pending_ids else "open")
    return {
        "status": status,
        "inverted_total": inverted_total,
        "pending": len(pending_ids),
        "pending_record_ids": pending_ids,
        "excluded": counts.get(EXCLUDE, 0),
        "regraded": counts.get(REGRADE, 0),
        "kept": counts.get(KEEP, 0),
        "aligned": counts.get("aligned", 0),
        "releasable_records": stability["counts"]["total"] - counts.get(EXCLUDE, 0),
        "disposition_counts": {
            "aligned": counts.get("aligned", 0),
            "inverted": counts.get("inverted", 0),
            PENDING: counts.get(PENDING, 0),
            EXCLUDE: counts.get(EXCLUDE, 0),
            REGRADE: counts.get(REGRADE, 0),
            KEEP: counts.get(KEEP, 0),
        },
    }


def persist_run_stability(conn, run_id, dataset, report, recalibrate_preserved=False):
    """Upsert the assessment and item read model; refresh resolution state."""
    stability = report["stability"]
    attach_adjudication(conn, run_id, stability)
    handoffs.upsert_assessment(
        conn, run_id, dataset["id"], dataset["name"], stability)
    handoffs.upsert_items(conn, run_id, stability["items"])

    if recalibrate_preserved:
        # Late records changed the batch calibration; re-apply it to records the
        # operator already chose to regrade while keeping their disposition.
        bounds = stability["calibration"]["bounds_minutes"]
        for row in handoffs.list_items(conn, run_id, disposition=REGRADE, limit=5000):
            level = stab.calibrated_level(row["stitch_minutes"], bounds)
            handoffs.set_item_disposition(
                conn, run_id, row["record_id"], REGRADE,
                resolved_grade=stab.GRADES[level], resolved_level=level,
                regrade_basis={
                    "method": "batch_consumption_quantile_bands",
                    "bounds_minutes": [round(b, 6) for b in bounds],
                    "refreshed_after_late_records": True,
                })

    resolution = current_resolution(conn, run_id, stability)
    stability["resolution"] = resolution
    stability["resolution_status"] = resolution["status"]
    handoffs.update_resolution(conn, run_id, resolution["status"], resolution)
    report["handoff"]["stability"] = decision_domain.stability_summary(stability)
    report["handoff"]["stability_eligible"] = resolution["status"] in ("stable", "resolved")
    if stability["status"] == stab.INVERTED and resolution["status"] != "resolved":
        report["handoff"]["action"] = "hold_inversion_records_for_stability_review"
    return resolution


def ensure_assessment(conn, run):
    """Load (or lazily build) the assessment for a succeeded run."""
    assessment = handoffs.get_assessment(conn, run["id"])
    if assessment is not None:
        return assessment
    dataset = conn.execute("SELECT * FROM datasets WHERE id=%s", (run["dataset_id"],)).fetchone()
    parameters = Parameters.model_validate(run["parameters"])
    report, _ = build_report(dataset, parameters)
    persist_run_stability(conn, run["id"], dataset, report)
    runs_model.update_report(conn, run["id"], report)
    return handoffs.get_assessment(conn, run["id"])


# --------------------------------------------------------------------------- #
# Read models
# --------------------------------------------------------------------------- #

def serialize_item(row):
    """API item with both the table basis names and the familiar payload names."""
    basis = row.get("regrade_basis") or {}
    return {
        "record_id": row["record_id"],
        "id": row["record_id"],
        "ordinal": row["ordinal"],
        # Original numbering basis (原编号依据), always preserved.
        "original_condition_grade": row["original_grade"],
        "original_grade": row["original_grade"],
        "condition_grade": row["original_grade"],
        "original_damage_level": row["original_level"],
        "original_level": row["original_level"],
        "original_code": row["original_code"],
        "original_vector": row["original_vector"],
        # Observed consumption and review flag from the original computation.
        "stitch_minutes": row["stitch_minutes"],
        "tour_gap_days": row["tour_gap_days"],
        "review": row["review"],
        # Stability classification.
        "stability_flag": row["stability_flag"],
        "flag": row["stability_flag"],
        "inverted": row["stability_flag"] == stab.INVERTED,
        "inversion_pair": row["inversion_pair"],
        "calibrated_level": row["calibrated_level"],
        "consumption_level": row["calibrated_level"],
        "regrade_level": row["calibrated_level"],
        # Current disposition and resolved tier.
        "disposition": row["disposition"],
        "resolved_grade": row["resolved_grade"],
        "resolved_level": row["resolved_level"],
        "regrade_basis": basis,
        # Effective code the handoff will deliver after the disposition.
        "damage_level": row["resolved_level"] if row["disposition"] == REGRADE
        else row["original_level"],
        "effective_condition_grade": row["resolved_grade"] if row["disposition"] == REGRADE
        else row["original_grade"],
        "effective_damage_level": row["resolved_level"] if row["disposition"] == REGRADE
        else row["original_level"],
        "updated_at": row["updated_at"].isoformat() if row.get("updated_at") else None,
    }


def read(run_id):
    with pool.connection() as conn:
        run = runs_model.retrieve(conn, run_id)
        if run is None:
            raise Problem(404, "run_missing", "Run was not found.")
        if run["state"] != "succeeded" or run["report"] is None:
            raise Problem(409, "run_not_complete", "Stability results are available after the run succeeds.")
        assessment = ensure_assessment(conn, run)
        issue = handoffs.get_issue_by_run(conn, run_id)
        counts = handoffs.disposition_counts(conn, run_id)
        adjudication = assessment["adjudication"] or attach_adjudication(
            conn, run_id, assessment["verdict"])
        if assessment["adjudication"] is None:
            handoffs.upsert_assessment(
                conn, run_id, assessment["dataset_id"], assessment["batch_name"],
                {**assessment["verdict"], "adjudication": adjudication})
    verdict = assessment["verdict"]
    # Expose the engine report's summary keys directly on the response while the
    # paginated per-record rows remain available at /stability/records.
    response = {key: value for key, value in verdict.items() if key != "items"}
    response.update({
        "run_id": str(run_id),
        "dataset_id": str(run["dataset_id"]),
        "batch_name": assessment["batch_name"],
        "status": assessment["status"],
        "stability": assessment["status"],
        "resolution_status": assessment["resolution_status"],
        "resolution": assessment["resolution"],
        "verdict": {key: value for key, value in verdict.items() if key != "items"},
        "adjudication": adjudication,
        "counts": counts,
        "item_total": counts["total"],
        "inversion_record_ids": verdict.get("inversion_record_ids", []),
        "inverted_ids": verdict.get("inversion_record_ids", []),
        "inversion_pairs": verdict.get("inversion_pairs", []),
        "inversion_pair_labels": verdict.get("inversion_pair_labels", []),
        "stable_grades": verdict.get("stable_grades", []),
        "calibration": verdict.get("calibration"),
        "issue": _issue_summary(issue) if issue else None,
        "assessed_at": assessment["assessed_at"].isoformat() if assessment["assessed_at"] else None,
        "resolved_at": assessment["resolved_at"].isoformat() if assessment.get("resolved_at") else None,
        "updated_at": assessment["updated_at"].isoformat() if assessment["updated_at"] else None,
    })
    return response


def list_records(run_id, flag=None, disposition=None, limit=200, offset=0):
    with pool.connection() as conn:
        run = runs_model.retrieve(conn, run_id)
        if run is None:
            raise Problem(404, "run_missing", "Run was not found.")
        if run["state"] != "succeeded":
            raise Problem(409, "run_not_complete", "Stability records are available after the run succeeds.")
        ensure_assessment(conn, run)
        total = handoffs.count_items(conn, run_id, flag=flag, disposition=disposition)
        rows = handoffs.list_items(conn, run_id, flag=flag, disposition=disposition,
                                   limit=limit, offset=offset)
        counts = handoffs.disposition_counts(conn, run_id)
    return {
        "run_id": str(run_id),
        "total": total,
        "limit": limit,
        "offset": offset,
        "counts": counts,
        "filters": {"stability_flag": flag, "disposition": disposition},
        "items": [serialize_item(row) for row in rows],
    }


def _issue_summary(issue):
    if issue is None:
        return None
    return {
        "issue_id": str(issue["id"]),
        "run_id": str(issue["run_id"]),
        "dataset_id": str(issue["dataset_id"]),
        "scope_key": issue["scope_key"],
        "idempotency_key": issue["idempotency_key"],
        "status": issue["status"],
        "item_count": issue["item_count"],
        "excluded_count": issue["excluded_count"],
        "regraded_count": issue["regraded_count"],
        "created_at": issue["created_at"].isoformat() if issue["created_at"] else None,
    }


def read_issue(run_id):
    with pool.connection() as conn:
        run = runs_model.retrieve(conn, run_id)
        if run is None:
            raise Problem(404, "run_missing", "Run was not found.")
        issue = handoffs.get_issue_by_run(conn, run_id)
    if issue is None:
        raise Problem(404, "handoff_not_issued", "This run has no issued handoff yet.")
    payload = issue["payload"]
    return {**_issue_summary(issue), "payload": payload}


# --------------------------------------------------------------------------- #
# Disposition actions
# --------------------------------------------------------------------------- #

def _normalize_request(data):
    decisions = []
    if data.items:
        for item in data.items:
            action = ACTION_SYNONYMS.get(item.action.strip().lower(), item.action)
            decisions.append((item.record_id, action))
    else:
        raw = data.action or data.decision or data.disposition or data.mode
        if raw is None:
            raise Problem(422, "disposition_required",
                          "Provide action (exclude|regrade|keep|reset) or a list of items.")
        action = ACTION_SYNONYMS.get(str(raw).strip().lower(), str(raw).strip().lower())
        if action not in (EXCLUDE, REGRADE, KEEP, PENDING):
            raise Problem(422, "unknown_disposition",
                          f"Unknown disposition action: {raw}. Use exclude, regrade, keep or reset.")
        ids = data.record_ids or data.ids
        decisions = [(record_id, action) for record_id in (ids or [])]
    normalized = []
    for record_id, action in decisions:
        action = ACTION_SYNONYMS.get(str(action).strip().lower(), str(action).strip().lower())
        if action not in (EXCLUDE, REGRADE, KEEP, PENDING):
            raise Problem(422, "unknown_disposition",
                          f"Unknown disposition action: {action}.")
        normalized.append((str(record_id), action))
    return normalized


def apply_disposition(run_id, actor_id, data):
    decisions = _normalize_request(data)
    with pool.connection() as conn:
        run = runs_model.retrieve(conn, run_id, lock=True)
        if run is None:
            raise Problem(404, "run_missing", "Run was not found.")
        if run["state"] != "succeeded" or run["report"] is None:
            raise Problem(409, "run_not_complete", "Dispositions require a successful run.")
        if handoffs.issue_exists(conn, run_id):
            raise Problem(409, "handoff_issued_frozen",
                          "The handoff is already issued; issued handoffs cannot be changed.")
        assessment = ensure_assessment(conn, run)
        verdict = assessment["verdict"]

        if not decisions:
            # Batch policy: every still-pending inversion record.
            targets = [row["record_id"] for row in handoffs.list_items(
                conn, run_id, flag="inverted", disposition=PENDING, limit=5000)]
            default_action = (data.action or data.decision or data.disposition or data.mode)
            action = ACTION_SYNONYMS.get(str(default_action).strip().lower(), str(default_action).strip().lower())
            decisions = [(rid, action) for rid in targets]
            if not targets:
                raise Problem(409, "no_pending_inversion_records",
                              "All inversion records already have a terminal disposition.")

        known = {row["record_id"]: row for row in handoffs.get_items_by_ids(
            conn, run_id, [rid for rid, _ in decisions])}
        missing = [rid for rid, _ in decisions if rid not in known]
        if missing:
            raise Problem(404, "handoff_record_missing",
                          f"Records not found in this batch: {', '.join(missing[:5])}")

        bounds = (verdict.get("calibration") or {}).get("bounds_minutes") or []
        applied = {EXCLUDE: 0, REGRADE: 0, KEEP: 0, PENDING: 0}
        for record_id, action in decisions:
            row = known[record_id]
            if action == EXCLUDE:
                handoffs.set_item_disposition(conn, run_id, record_id, EXCLUDE)
            elif action == PENDING:
                handoffs.set_item_disposition(conn, run_id, record_id, PENDING)
            elif action == KEEP:
                handoffs.set_item_disposition(
                    conn, run_id, record_id, KEEP,
                    resolved_grade=row["original_grade"], resolved_level=row["original_level"],
                    regrade_basis={"method": "original_code_retained"})
            else:  # regrade by this batch's actual consumption
                level = stab.calibrated_level(row["stitch_minutes"], bounds) if bounds else row["calibrated_level"]
                basis = {
                    "method": "batch_consumption_quantile_bands",
                    "bounds_minutes": [round(float(b), 6) for b in bounds],
                    "rule": "level = number of quantile cuts below stitch_minutes",
                    "based_on": "this_batch_actual_consumption",
                }
                handoffs.set_item_disposition(
                    conn, run_id, record_id, REGRADE,
                    resolved_grade=stab.GRADES[level], resolved_level=level, regrade_basis=basis)
            applied[action] += 1

        resolution = current_resolution(conn, run_id, verdict)
        handoffs.update_resolution(conn, run_id, resolution["status"], resolution)
        audit.record(conn, actor_id, "handoff.disposition", run_id,
                     {"applied": applied, "requested": len(decisions),
                      "note": (data.note or "")[:600]})
        result = _read_locked(conn, run_id, resolution)
    return result


def _read_locked(conn, run_id, resolution=None):
    run = runs_model.retrieve(conn, run_id)
    assessment = handoffs.get_assessment(conn, run_id)
    counts = handoffs.disposition_counts(conn, run_id)
    issue = handoffs.get_issue_by_run(conn, run_id)
    verdict = assessment["verdict"]
    return {
        "run_id": str(run_id),
        "status": assessment["status"],
        "resolution_status": assessment["resolution_status"],
        "resolution": assessment["resolution"],
        "counts": counts,
        "inversion_record_ids": verdict.get("inversion_record_ids", []),
        "adjudication": assessment["adjudication"],
        "issue": _issue_summary(issue) if issue else None,
        "applied_resolution": resolution or assessment["resolution"],
    }


# --------------------------------------------------------------------------- #
# Release payload and issuance freeze
# --------------------------------------------------------------------------- #

def effective_release_payload(conn, run, review=None):
    """Build the frozen/effective handoff body with dispositions applied."""
    report = run["report"]
    assessment = handoffs.get_assessment(conn, run["id"])
    if assessment is None:
        assessment = ensure_assessment(conn, run)
    items = handoffs.items_map(conn, run["id"])
    stability = assessment["verdict"]
    inverted_batch = assessment["status"] == stab.INVERTED
    params = Parameters.model_validate(run["parameters"])

    original_columns = list(report["artifact"]["columns"])
    columns = list(original_columns)
    lineage_columns = ["original_condition_grade", "original_damage_level",
                      "stability_flag", "stability_disposition", "resolved_damage_level"]
    if inverted_batch:
        for column in lineage_columns:
            if column not in columns:
                columns.append(column)

    effective_records = []
    excluded = 0
    regraded = 0
    for row in report["artifact"]["records"]:
        item = items.get(row["id"])
        disposition = item["disposition"] if item else KEEP
        if disposition == EXCLUDE:
            excluded += 1
            continue
        effective = dict(row)
        if inverted_batch:
            effective["original_condition_grade"] = row["condition_grade"]
            effective["original_damage_level"] = int(row["damage_level"])
            effective["stability_flag"] = item["stability_flag"] if item else "aligned"
            effective["stability_disposition"] = disposition
            effective["resolved_damage_level"] = int(row["damage_level"])
        if disposition == REGRADE and item and item["resolved_level"] is not None:
            new_level = int(item["resolved_level"])
            effective["damage_level"] = new_level
            effective.update(stab.ordinal_vector(new_level))
            effective["review"] = (
                new_level >= params.dispatch_level and int(effective["tour_gap_days"]) <= 4)
            effective["resolved_damage_level"] = new_level
            regraded += 1
        effective_records.append(effective)

    resolution = assessment["resolution"] or current_resolution(conn, run["id"], stability)
    handoff_payload = dict(report["handoff"])
    compact = decision_domain.stability_summary(stability)
    compact["resolution_status"] = resolution.get("status")
    compact["resolution"] = resolution
    handoff_payload["stability"] = compact
    handoff_payload["stability_eligible"] = resolution.get("status") in ("stable", "resolved")
    handoff_payload["review_ids"] = [row["id"] for row in effective_records if row["review"]]
    if inverted_batch:
        handoff_payload["action"] = ACTION_RELEASE_USABLE_TIERS if resolution.get("status") == "resolved" \
            else "hold_inversion_records_for_stability_review"
        handoff_payload["scope"] = {
            "batch_total": stability["counts"]["total"],
            "released": len(effective_records),
            "excluded_for_supplementary_check": excluded,
            "regraded_by_consumption": regraded,
            "usable_original_tiers": stability.get("stable_grades", []),
        }

    if review is None:
        review = reviews_model.retrieve(conn, run["id"])
    return {
        "release_id": run["id"],
        "resource": RESOURCE,
        "dataset_id": run["dataset_id"],
        "dataset_sha256": report["dataset_sha256"],
        "handoff": handoff_payload,
        "diagnostics": report["diagnostics"],
        "artifact": {"columns": columns, "records": effective_records},
        "review": review,
        "stability": {
            "status": assessment["status"],
            "resolution_status": assessment["resolution_status"],
            "resolution": resolution,
            "adjudication": assessment["adjudication"],
        },
    }


def assert_review_ready(conn, run):
    """Gate reviewer approval on a resolved stability assessment."""
    assessment = ensure_assessment(conn, run)
    if assessment["status"] == stab.INVERTED and assessment["resolution_status"] != "resolved":
        resolution = assessment["resolution"] or {}
        pending = resolution.get("pending", "?")
        raise Problem(
            409, "stability_unresolved",
            f"Batch has {pending} unresolved inversion record(s). "
            "Disposition them as exclude (supplementary check) or regrade by consumption before approval.")
    return assessment


def issue_handoff(run_id, actor_id, idempotency_key=None):
    key = idempotency_key or f"run:{run_id}:issue"
    with pool.connection() as conn:
        run = runs_model.retrieve(conn, run_id, lock=True)
        if run is None:
            raise Problem(404, "run_missing", "Run was not found.")
        if run["state"] != "succeeded" or run["report"] is None:
            raise Problem(409, "run_not_complete", "A handoff can only be issued for a succeeded run.")
        existing = handoffs.get_issue_by_run(conn, run_id)
        if existing is not None:
            return {**_issue_summary(existing), "payload": existing["payload"], "created": False}
        scope_key = str(run["dataset_id"])
        same_key = handoffs.get_issue_by_key(conn, scope_key, key)
        if same_key is not None and str(same_key["run_id"]) != str(run_id):
            raise Problem(409, "issue_key_conflict",
                          "That Idempotency-Key was already used for another run in this batch.")
        assert_review_ready(conn, run)
        payload = json_safe(effective_release_payload(conn, run))
        resolution = payload["stability"]["resolution"] or {}
        issue, created = handoffs.insert_issue(
            conn, run_id, run["dataset_id"], scope_key, key, payload,
            item_count=len(payload["artifact"]["records"]),
            excluded_count=resolution.get("excluded", 0),
            regraded_count=resolution.get("regraded", 0),
            actor_id=actor_id)
        if created:
            audit.record(conn, actor_id, "handoff.issued", run_id,
                         {"idempotency_key": key, "items": len(payload["artifact"]["records"])})
        full = handoffs.get_issue_by_run(conn, run_id)
        return {**_issue_summary(full), "payload": full["payload"], "created": bool(created)}


def freeze_for_review(conn, run_id, actor_id):
    """Create the immutable issue snapshot inside the review transaction."""
    run = runs_model.retrieve(conn, run_id, lock=True)
    existing = handoffs.get_issue_by_run(conn, run_id)
    if existing is not None:
        return existing, False
    assert_review_ready(conn, run)
    payload = json_safe(effective_release_payload(conn, run))
    resolution = payload["stability"]["resolution"] or {}
    issue, created = handoffs.insert_issue(
        conn, run_id, run["dataset_id"], str(run["dataset_id"]),
        f"review-approve:{run_id}", payload,
        item_count=len(payload["artifact"]["records"]),
        excluded_count=resolution.get("excluded", 0),
        regraded_count=resolution.get("regraded", 0),
        actor_id=actor_id)
    if created:
        audit.record(conn, actor_id, "handoff.issued", run_id,
                     {"via": "review_approve", "items": len(payload["artifact"]["records"])})
    return handoffs.get_issue_by_run(conn, run_id), bool(created)


# --------------------------------------------------------------------------- #
# Late arrivals
# --------------------------------------------------------------------------- #

def refresh_unissued_runs(dataset_id):
    """Recompute succeeded runs that have not been issued; return a summary."""
    with pool.connection() as conn:
        pending_runs = handoffs.list_unissued_succeeded_runs(conn, dataset_id)
        dataset = conn.execute("SELECT * FROM datasets WHERE id=%s", (dataset_id,)).fetchone()
    refreshed = []
    for run in pending_runs:
        with pool.connection() as conn:
            parameters = Parameters.model_validate(run["parameters"])
            report, _ = build_report(dataset, parameters)
            persist_run_stability(conn, run["id"], dataset, report,
                                    recalibrate_preserved=True)
            runs_model.update_report(conn, run["id"], report)
            audit.record(conn, run["created_by"], "handoff.results_refreshed", run["id"],
                        {"dataset_id": str(dataset_id), "rows": dataset["row_count"]})
        refreshed.append(str(run["id"]))
    with pool.connection() as conn:
        issued = conn.execute(
            """SELECT r.id FROM runs r
               WHERE r.dataset_id=%s AND r.state='succeeded'
                 AND (EXISTS (SELECT 1 FROM handoff_issues h WHERE h.run_id=r.id)
                      OR EXISTS (SELECT 1 FROM reviews rv WHERE rv.run_id=r.id AND rv.verdict='approve'))""",
            (dataset_id,)).fetchall()
    return {"refreshed_run_ids": refreshed, "frozen_issued_run_ids": [str(r["id"]) for r in issued]}
