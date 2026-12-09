"""Handoff criterion for 戏服工坊等级编码."""


RULE = {"metric": 'minimum_grade_count', "operator": '>=', "threshold": 8,
        "success_action": 'release_costume_repair_vectors', "fallback_action": 'inspect_missing_damage_grades'}

# Stability gate added for the external-troupe old-costume tour: the count gate
# alone cannot see a consumption inversion between ordered tiers.
STABILITY_RULE = {
    "engine": "ordinal_consumption_stability",
    "check": "adjacent_tier_mean_stitch_minutes_monotone",
    "material_reversal_abs_minutes": 5.0,
    "material_reversal_relative": 0.10,
    "dispositions": ["exclude_for_supplementary_check", "regrade_by_batch_consumption", "keep_original_code"],
    "freeze": "issued_handoff_is_immutable",
}


def stability_summary(stability):
    """Compact, JSON-safe stability block embedded in every handoff report."""
    if not stability:
        return None
    return {
        "engine": stability.get("engine"),
        "status": stability.get("status"),
        "rule": stability.get("rule"),
        "inversion_pairs": stability.get("inversion_pairs", []),
        "inversion_record_ids": stability.get("inversion_record_ids", []),
        "stable_grades": stability.get("stable_grades", []),
        "signature": stability.get("signature"),
        "counts": stability.get("counts"),
        "calibration": stability.get("calibration"),
        "recommendation": stability.get("recommendation"),
        "adjudication": stability.get("adjudication"),
        "resolution_status": stability.get("resolution_status"),
        "resolution": stability.get("resolution"),
    }


def handoff(result, stability=None):
    value = result["metrics"][RULE["metric"]]
    eligible = value >= RULE["threshold"]
    handoff_payload = {
        **RULE, "observed": value, "eligible": eligible,
        "action": RULE["success_action"] if eligible else RULE["fallback_action"],
        "review_ids": [row["id"] for row in result["records"] if row["review"]],
    }
    summary = stability_summary(stability)
    if summary is not None:
        handoff_payload["stability"] = summary
        # A material inversion with unresolved records must not pass as a clean
        # whole-batch release even when every grade still meets the count gate.
        resolution = (stability or {}).get("resolution") or {}
        resolved = summary["status"] == "stable" or resolution.get("status") == "resolved"
        handoff_payload["stability_eligible"] = bool(resolved)
        if summary["status"] == "inverted" and not resolved:
            handoff_payload["action"] = "hold_inversion_records_for_stability_review"
    return handoff_payload
