"""Encode inspection grades as nested thresholds for the costume repair desk."""
from collections import Counter

from src.domain.numeric import number


GRADES = ("ready", "spot", "stitch", "rebuild")
LEVEL = {grade: index for index, grade in enumerate(GRADES)}
ORDINAL_COLUMNS = ("needs_spot_work", "needs_stitch_work", "needs_rebuild")


def evaluate(rows, params):
    unknown = sorted({row["condition_grade"] for row in rows} - set(LEVEL))
    if unknown:
        raise ValueError(f"Unknown condition grades: {', '.join(unknown[:5])}.")
    counts = Counter(row["condition_grade"] for row in rows)
    records = []
    for row in rows:
        grade = row["condition_grade"]
        level = LEVEL[grade]
        flags = {name: int(level >= threshold) for threshold, name in enumerate(ORDINAL_COLUMNS, 1)}
        due = row["tour_gap_days"]
        needs_dispatch = level >= params.dispatch_level and due <= 4
        records.append({
            "id": row["id"],
            "condition_grade": grade,
            "damage_level": level,
            **flags,
            "stitch_minutes": row["stitch_minutes"],
            "tour_gap_days": due,
            "review": needs_dispatch,
        })
    return {
        "metrics": {
            "minimum_grade_count": min(counts[grade] for grade in GRADES),
            "dispatch_share": number(sum(row["review"] for row in records) / len(records)),
        },
        "diagnostics": {
            "grade_codes": {
                grade: {field: int(level >= threshold) for threshold, field in enumerate(ORDINAL_COLUMNS, 1)}
                for grade, level in LEVEL.items()
            },
            "grade_counts": {grade: counts[grade] for grade in GRADES},
            "dispatch_level": params.dispatch_level,
            "tour_gap_review_days": 4,
        },
        "records": records,
    }
