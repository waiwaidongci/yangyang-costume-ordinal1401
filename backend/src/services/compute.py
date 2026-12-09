import json
import logging

from src.database import pool
from src.domain.contract import Parameters
from src.models import audit, datasets, runs
from src.services import stability as stability_service


logger = logging.getLogger(__name__)


def process_one():
    with pool.connection() as conn:
        job = runs.claim(conn)
        if job is None:
            return False
        dataset = datasets.retrieve(conn, job["dataset_id"])
    report = None
    failure = None
    try:
        parameters = Parameters.model_validate(job["parameters"])
        report, _stability = stability_service.build_report(dataset, parameters)
        json.dumps(report, allow_nan=False)
    except ValueError as error:
        failure = str(error)[:300]
        report = None
    except Exception:
        logger.exception("Run %s failed", job["id"])
        failure = "Calculation failed. Review the runtime log and submit a new run."
        report = None

    with pool.connection() as conn:
        saved = runs.finish(conn, job["id"], job["claim_token"], report, failure)
        if saved:
            audit.record(conn, job["created_by"], "run.failed" if failure else "run.succeeded",
                          job["id"], {"attempt": job["attempts"]})
            if not failure:
                audit.record(conn, job["created_by"], "handoff.stability_assessed", job["id"],
                             {"status": (report or {}).get("stability", {}).get("status")})
    if saved and report is not None:
        # Persist the stability read model in its own transaction.  Read
        # endpoints rebuild it lazily from the stored report if this fails.
        try:
            with pool.connection() as conn:
                stability_service.persist_run_stability(conn, job["id"], dataset, report)
                runs.update_report(conn, job["id"], report)
        except Exception:
            logger.exception("Stability persistence failed for run %s", job["id"])
    return True
