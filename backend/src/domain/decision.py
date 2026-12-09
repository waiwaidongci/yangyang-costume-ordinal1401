"""Handoff criterion for 戏服工坊等级编码."""


RULE = {"metric": 'minimum_grade_count', "operator": '>=', "threshold": 8,
        "success_action": 'release_costume_repair_vectors', "fallback_action": 'inspect_missing_damage_grades'}


def handoff(result):
    value = result["metrics"][RULE["metric"]]
    eligible = value >= RULE["threshold"]
    return {
        **RULE, "observed": value, "eligible": eligible,
        "action": RULE["success_action"] if eligible else RULE["fallback_action"],
        "review_ids": [row["id"] for row in result["records"] if row["review"]],
    }
