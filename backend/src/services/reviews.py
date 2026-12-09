from src.database import pool
from src.enums import Verdict
from src.errors import Problem
from src.models import audit, reviews, runs
from src.services import stability as stability_service


def read(run_id):
    with pool.connection() as conn:
        review = reviews.retrieve(conn, run_id)
    if review is None:
        raise Problem(404, "review_missing", "The run has no final review.")
    return review


def decide(run_id, actor_id, data):
    with pool.connection() as conn:
        run = runs.retrieve(conn, run_id, lock=True)
        if run is None:
            raise Problem(404, "run_missing", "Run was not found.")
        existing = reviews.retrieve(conn, run_id)
        if existing is not None:
            if existing["verdict"] == data.verdict and existing["note"] == data.note:
                # Idempotent replay: make sure the issued handoff snapshot exists.
                if data.verdict == Verdict.APPROVE:
                    stability_service.freeze_for_review(conn, run_id, actor_id)
                return existing
            raise Problem(409, "review_finalized", "This run already has a final review.")
        if run["state"] != "succeeded":
            raise Problem(409, "run_not_complete", "Review requires a successful run.")
        if data.verdict == Verdict.APPROVE and not run["report"]["handoff"]["eligible"]:
            raise Problem(409, "gate_not_met", "The reported value did not meet the handoff rule.")
        if data.verdict == Verdict.APPROVE:
            # The count gate is normal for the external-old-clothes batch, but a
            # material consumption inversion must be dispositioned first.
            stability_service.assert_review_ready(conn, run)
        review = reviews.create(conn, run_id, actor_id, data)
        audit.record(conn, actor_id, "review.finalized", run_id, {"verdict": data.verdict.value})
        if data.verdict == Verdict.APPROVE:
            stability_service.freeze_for_review(conn, run_id, actor_id)
        return review
