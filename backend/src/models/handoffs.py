"""Read/write the stability assessments, per-record outcomes and handoff ledger."""
from uuid import uuid4

from psycopg.types.json import Jsonb


ASSESSMENT_COLUMNS = (
    "run_id, dataset_id, batch_name, status, resolution_status, verdict, resolution, "
    "adjudication, assessed_at, resolved_at, updated_at"
)

ITEM_COLUMNS = (
    "run_id, record_id, ordinal, original_grade, original_level, original_code, "
    "original_vector, stitch_minutes, tour_gap_days, review, stability_flag, "
    "inversion_pair, calibrated_level, disposition, resolved_grade, resolved_level, "
    "regrade_basis"
)


def upsert_assessment(conn, run_id, dataset_id, batch_name, stability):
    resolution_status = (
        "stable" if stability.get("status") == "stable"
        else (stability.get("resolution") or {}).get("status", "open")
    )
    conn.execute(
        """INSERT INTO handoff_assessments
               (run_id, dataset_id, batch_name, status, resolution_status, verdict,
                resolution, adjudication)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
           ON CONFLICT (run_id) DO UPDATE SET
               status=EXCLUDED.status,
               verdict=EXCLUDED.verdict,
               adjudication=EXCLUDED.adjudication,
               updated_at=now()""",
        (run_id, dataset_id, batch_name, stability["status"], resolution_status,
         Jsonb(stability), Jsonb(stability.get("resolution") or {}),
         Jsonb(stability.get("adjudication")) if stability.get("adjudication") else None),
    )


def update_resolution(conn, run_id, resolution_status, resolution):
    conn.execute(
        """UPDATE handoff_assessments
           SET resolution_status=%s, resolution=%s,
               resolved_at=CASE WHEN %s IN ('resolved','stable') THEN now() ELSE resolved_at END,
               updated_at=now()
           WHERE run_id=%s""",
        (resolution_status, Jsonb(resolution), resolution_status, run_id),
    )


def get_assessment(conn, run_id):
    return conn.execute(
        f"SELECT {ASSESSMENT_COLUMNS} FROM handoff_assessments WHERE run_id=%s", (run_id,),
    ).fetchone()


def upsert_items(conn, run_id, items):
    """Insert engine outcomes; never overwrite operator dispositions on refresh."""
    params = [
        (
            run_id,
            item["id"],
            index,
            item["original_grade"],
            item["original_level"],
            item["original_code"],
            Jsonb(item["original_vector"]),
            item["stitch_minutes"],
            item["tour_gap_days"],
            bool(item["review"]),
            item["stability_flag"],
            item.get("inversion_pair"),
            item["calibrated_level"],
            item.get("disposition", "pending"),
            item.get("resolved_grade"),
            item.get("resolved_level"),
            Jsonb(item.get("regrade_basis")),
        )
        for index, item in enumerate(items)
    ]
    with conn.cursor() as cursor:
        cursor.executemany(
            f"""INSERT INTO handoff_items ({ITEM_COLUMNS})
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT (run_id, record_id) DO UPDATE SET
                    ordinal=EXCLUDED.ordinal,
                    original_grade=EXCLUDED.original_grade,
                    original_level=EXCLUDED.original_level,
                    original_code=EXCLUDED.original_code,
                    original_vector=EXCLUDED.original_vector,
                    stitch_minutes=EXCLUDED.stitch_minutes,
                    tour_gap_days=EXCLUDED.tour_gap_days,
                    review=EXCLUDED.review,
                    stability_flag=EXCLUDED.stability_flag,
                    inversion_pair=EXCLUDED.inversion_pair,
                    calibrated_level=EXCLUDED.calibrated_level,
                    regrade_basis=EXCLUDED.regrade_basis,
                    updated_at=now()""",
            params,
        )


def list_items(conn, run_id, flag=None, disposition=None, limit=200, offset=0):
    clauses = ["run_id=%s"]
    args = [run_id]
    if flag:
        clauses.append("stability_flag=%s")
        args.append(flag)
    if disposition:
        clauses.append("disposition=%s")
        args.append(disposition)
    where = " AND ".join(clauses)
    return conn.execute(
        f"""SELECT * FROM handoff_items WHERE {where}
            ORDER BY ordinal, id LIMIT %s OFFSET %s""",
        (*args, limit, offset),
    ).fetchall()


def count_items(conn, run_id, flag=None, disposition=None):
    clauses = ["run_id=%s"]
    args = [run_id]
    if flag:
        clauses.append("stability_flag=%s")
        args.append(flag)
    if disposition:
        clauses.append("disposition=%s")
        args.append(disposition)
    return conn.execute(
        f"SELECT count(*) AS total FROM handoff_items WHERE {' AND '.join(clauses)}", args,
    ).fetchone()["total"]


def disposition_counts(conn, run_id):
    rows = conn.execute(
        """SELECT stability_flag, disposition, count(*) AS count
           FROM handoff_items WHERE run_id=%s
           GROUP BY stability_flag, disposition""", (run_id,),
    ).fetchall()
    counts = {"total": 0, "aligned": 0, "inverted": 0,
              "pending": 0, "exclude": 0, "regrade": 0, "keep": 0}
    for row in rows:
        counts["total"] += row["count"]
        counts[row["stability_flag"]] = counts.get(row["stability_flag"], 0) + row["count"]
        counts[row["disposition"]] = counts.get(row["disposition"], 0) + row["count"]
    return counts


def items_map(conn, run_id):
    rows = conn.execute("SELECT * FROM handoff_items WHERE run_id=%s", (run_id,)).fetchall()
    return {row["record_id"]: row for row in rows}


def get_items_by_ids(conn, run_id, record_ids):
    if not record_ids:
        return []
    return conn.execute(
        "SELECT * FROM handoff_items WHERE run_id=%s AND record_id = ANY(%s)",
        (run_id, list(record_ids)),
    ).fetchall()


def set_item_disposition(conn, run_id, record_id, disposition, resolved_grade=None,
                         resolved_level=None, regrade_basis=None):
    return conn.execute(
        """UPDATE handoff_items
           SET disposition=%s, resolved_grade=%s, resolved_level=%s,
               regrade_basis=%s, updated_at=now()
           WHERE run_id=%s AND record_id=%s RETURNING record_id""",
        (disposition, resolved_grade, resolved_level,
         Jsonb(regrade_basis) if regrade_basis is not None else None, run_id, record_id),
    ).fetchone()


def insert_issue(conn, run_id, dataset_id, scope_key, idempotency_key, payload,
                 item_count, excluded_count, regraded_count, actor_id):
    issue_id = uuid4()
    created = conn.execute(
        """INSERT INTO handoff_issues
               (id, run_id, dataset_id, scope_key, idempotency_key, status, payload,
                item_count, excluded_count, regraded_count, issued_by)
           VALUES (%s,%s,%s,%s,%s,'issued',%s,%s,%s,%s,%s)
           ON CONFLICT (run_id) DO NOTHING RETURNING id, created_at""",
        (issue_id, run_id, dataset_id, scope_key, idempotency_key, Jsonb(payload),
         item_count, excluded_count, regraded_count, actor_id),
    ).fetchone()
    if created:
        return conn.execute(
            "SELECT id, run_id, dataset_id, scope_key, idempotency_key, status, "
            "item_count, excluded_count, regraded_count, created_at FROM handoff_issues "
            "WHERE run_id=%s", (run_id,),
        ).fetchone(), True
    return conn.execute(
        "SELECT id, run_id, dataset_id, scope_key, idempotency_key, status, payload, "
        "item_count, excluded_count, regraded_count, created_at FROM handoff_issues "
        "WHERE run_id=%s", (run_id,),
    ).fetchone(), False


def get_issue_by_run(conn, run_id):
    return conn.execute("SELECT * FROM handoff_issues WHERE run_id=%s", (run_id,)).fetchone()


def get_issue_by_key(conn, scope_key, idempotency_key):
    return conn.execute(
        "SELECT * FROM handoff_issues WHERE scope_key=%s AND idempotency_key=%s",
        (scope_key, idempotency_key),
    ).fetchone()


def issue_exists(conn, run_id):
    return conn.execute("SELECT 1 FROM handoff_issues WHERE run_id=%s", (run_id,)).fetchone() is not None


def run_approved(conn, run_id):
    return conn.execute(
        "SELECT 1 FROM reviews WHERE run_id=%s AND verdict='approve'", (run_id,),
    ).fetchone() is not None


def list_arrivals(conn, dataset_id):
    return conn.execute(
        """SELECT id, dataset_id, arrival_key, incoming_sha256, added_count, result,
                  created_by, created_at
           FROM late_arrivals WHERE dataset_id=%s ORDER BY created_at DESC, id DESC""",
        (dataset_id,),
    ).fetchall()


def get_arrival(conn, dataset_id, arrival_key):
    return conn.execute(
        "SELECT * FROM late_arrivals WHERE dataset_id=%s AND arrival_key=%s",
        (dataset_id, arrival_key),
    ).fetchone()


def insert_arrival(conn, dataset_id, arrival_key, incoming_sha256, added_count, result, actor_id):
    return conn.execute(
        """INSERT INTO late_arrivals (id, dataset_id, arrival_key, incoming_sha256,
                                      added_count, result, created_by)
           VALUES (%s,%s,%s,%s,%s,%s,%s)
           ON CONFLICT (dataset_id, arrival_key) DO NOTHING RETURNING id""",
        (uuid4(), dataset_id, arrival_key, incoming_sha256, added_count,
         Jsonb(result), actor_id),
    ).fetchone()


def list_unissued_succeeded_runs(conn, dataset_id):
    return conn.execute(
        """SELECT r.* FROM runs r
           WHERE r.dataset_id=%s AND r.state='succeeded' AND r.report IS NOT NULL
             AND NOT EXISTS (SELECT 1 FROM handoff_issues h WHERE h.run_id=r.id)
             AND NOT EXISTS (SELECT 1 FROM reviews rv WHERE rv.run_id=r.id AND rv.verdict='approve')
           ORDER BY r.created_at, r.id""",
        (dataset_id,),
    ).fetchall()


def history_for_adjudication(conn, current_run_id, limit=10):
    rows = conn.execute(
        """SELECT a.run_id, a.status, a.verdict->'signature' AS signature,
                  d.id AS dataset_id, d.name AS batch_name, d.row_count,
                  d.created_at AS batch_created_at, r.created_at AS run_created_at,
                  (h.id IS NOT NULL OR rv.run_id IS NOT NULL) AS issued
           FROM handoff_assessments a
           JOIN runs r ON r.id=a.run_id
           JOIN datasets d ON d.id=a.dataset_id
           LEFT JOIN handoff_issues h ON h.run_id=a.run_id
           LEFT JOIN reviews rv ON rv.run_id=a.run_id AND rv.verdict='approve'
           WHERE a.run_id <> %s
           ORDER BY d.created_at DESC, r.created_at DESC, a.run_id DESC
           LIMIT %s""",
        (current_run_id, limit),
    ).fetchall()
    return [
        {
            "run_id": str(row["run_id"]),
            "dataset_id": str(row["dataset_id"]),
            "batch_name": row["batch_name"],
            "status": row["status"],
            "direction": (row["signature"] or {}).get("direction"),
            "heavy_light_gap_minutes": (row["signature"] or {}).get("heavy_light_gap_minutes"),
            "row_count": row["row_count"],
            "issued": bool(row["issued"]),
            "created_at": row["run_created_at"].isoformat() if row["run_created_at"] else None,
        }
        for row in rows
    ]


def unreleased_scope(conn):
    row = conn.execute(
        """SELECT count(DISTINCT d.id) AS batches,
                  coalesce(sum(DISTINCT d.row_count), 0) AS records
           FROM datasets d
           WHERE EXISTS (SELECT 1 FROM runs r WHERE r.dataset_id=d.id AND r.state='succeeded')
             AND NOT EXISTS (
                 SELECT 1 FROM runs r
                 JOIN handoff_issues h ON h.run_id=r.id
                 WHERE r.dataset_id=d.id)
             AND NOT EXISTS (
                 SELECT 1 FROM runs r
                 JOIN reviews rv ON rv.run_id=r.id AND rv.verdict='approve'
                 WHERE r.dataset_id=d.id)""",
    ).fetchone()
    return {"unissued_batches": row["batches"], "unissued_records": int(row["records"])}
