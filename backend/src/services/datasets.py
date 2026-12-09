import hashlib
import json

from src.database import pool
from src.domain.contract import MIN_ROWS, normalize
from src.errors import Problem
from src.models import audit, datasets, handoffs


def canonical_json(rows):
    return json.dumps(rows, sort_keys=True, separators=(",", ":"), allow_nan=False)


def checksum_of(rows):
    return hashlib.sha256(canonical_json(rows).encode()).hexdigest()


def prepare(data):
    try:
        rows = normalize([row.model_dump() for row in data.rows])
    except ValueError as error:
        raise Problem(422, "invalid_observations", str(error)) from None
    if len(rows) < MIN_ROWS:
        raise Problem(422, "insufficient_rows", f"This project requires at least {MIN_ROWS} observations.")
    checksum = hashlib.sha256(
        json.dumps(rows, sort_keys=True, separators=(",", ":"), allow_nan=False).encode(),
    ).hexdigest()
    return rows, checksum


def ingest(data, actor_id):
    rows, checksum = prepare(data)
    with pool.connection() as conn:
        item, created = datasets.insert(conn, data.name, checksum, rows, actor_id)
        if item["checksum"] != checksum:
            raise Problem(409, "dataset_name_conflict", "That name already identifies different observations.")
        if created:
            audit.record(conn, actor_id, "dataset.ingested", item["id"], {"rows": len(rows), "checksum": checksum})
    return item


def detail(dataset_id):
    with pool.connection() as conn:
        record = datasets.retrieve(conn, dataset_id)
    if record is None:
        raise Problem(404, "dataset_missing", "Observation batch was not found.")
    return {**record, "preview": record["rows"][:5]}


def list_batches(limit, offset):
    with pool.connection() as conn:
        return datasets.latest(conn, limit, offset)


def _serialize_arrival(row):
    return {
        "id": str(row["id"]),
        "dataset_id": str(row["dataset_id"]),
        "arrival_key": row["arrival_key"],
        "incoming_sha256": row["incoming_sha256"],
        "added_count": row["added_count"],
        "result": row["result"],
        "created_by": str(row["created_by"]) if row.get("created_by") else None,
        "created_at": row["created_at"].isoformat() if row["created_at"] else None,
    }


def list_late_arrivals(dataset_id):
    with pool.connection() as conn:
        if datasets.retrieve(conn, dataset_id) is None:
            raise Problem(404, "dataset_missing", "Observation batch was not found.")
        rows = handoffs.list_arrivals(conn, dataset_id)
    return [_serialize_arrival(row) for row in rows]


def append_late_records(dataset_id, data, actor_id):
    """Append late-arriving observations to a batch.

    The arrival key (or the incoming content hash) makes retries idempotent.
    Already-issued handoffs stay frozen; succeeded runs without an issue are
    recomputed in place and upsert their stability result (no new handoff).
    """
    from src.services import stability as stability_service

    incoming = [row.model_dump() for row in data.rows]
    try:
        normalize(incoming)
    except ValueError as error:
        raise Problem(422, "invalid_observations", str(error)) from None
    incoming_hash = checksum_of(incoming)
    arrival_key = data.arrival_key or incoming_hash

    with pool.connection() as conn:
        batch = datasets.lock_retrieve(conn, dataset_id)
        if batch is None:
            raise Problem(404, "dataset_missing", "Observation batch was not found.")
        previous = handoffs.get_arrival(conn, dataset_id, arrival_key)
        if previous is not None:
            return {
                "dataset_id": str(dataset_id),
                "arrival_key": arrival_key,
                "added_count": previous["added_count"],
                "row_count": batch["row_count"],
                "checksum": batch["checksum"],
                "replayed": True,
                "arrival_id": str(previous["id"]),
                "refresh": previous.get("result") or {},
            }

        existing_rows = list(batch["rows"])
        by_id = {row["id"]: row for row in existing_rows}
        added = []
        duplicate = 0
        for row in incoming:
            old = by_id.get(row["id"])
            if old is not None:
                if canonical_json(old) != canonical_json(row):
                    raise Problem(409, "observation_id_conflict",
                                  f"Record id {row['id']} already exists with different content.")
                duplicate += 1
                continue
            added.append(row)
            by_id[row["id"]] = row

        if len(existing_rows) + len(added) > 5000:
            raise Problem(422, "batch_too_large", "A batch cannot exceed 5000 observations.")

        if not added:
            return {
                "dataset_id": str(dataset_id),
                "arrival_key": arrival_key,
                "added_count": 0,
                "duplicate_records": duplicate,
                "row_count": batch["row_count"],
                "checksum": batch["checksum"],
                "replayed": False,
                "refresh": {"refreshed_run_ids": [], "frozen_issued_run_ids": []},
            }

        merged = existing_rows + added
        checksum = checksum_of(merged)
        datasets.replace_rows(conn, dataset_id, merged, checksum, len(merged))
        result = {
            "dataset_id": str(dataset_id),
            "arrival_key": arrival_key,
            "added_count": len(added),
            "duplicate_records": duplicate,
            "row_count": len(merged),
            "checksum": checksum,
            "replayed": False,
            "refresh": None,
        }
        handoffs.insert_arrival(conn, dataset_id, arrival_key, incoming_hash,
                                len(added), result, actor_id)
        audit.record(conn, actor_id, "dataset.late_records", dataset_id,
                     {"added": len(added), "duplicate": duplicate, "key": arrival_key})

    refresh = stability_service.refresh_unissued_runs(dataset_id)
    result["refresh"] = refresh
    return result
