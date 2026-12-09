"""Sample observations for the documented workflow."""
import numpy as np


def observation(i, rng):
    grade = (i * 7 % 17) // 5
    return {
        "condition_grade": ("ready", "spot", "stitch", "rebuild")[grade],
        "stitch_minutes": int(max(0, 7 + grade * 28 + rng.integers(-7, 19))),
        "tour_gap_days": int(rng.integers(0, 16)),
    }


def sample_rows():
    rng = np.random.default_rng(751)
    rows = []
    for i in range(180):
        fields = observation(i, rng)
        values = {key: value.item() if isinstance(value, np.generic) else value for key, value in fields.items()}
        rows.append({"id": f"costume-or-{i + 1:03d}", **values})
    return rows


# Consumption bands for the external-troupe old costumes (巡次 w18).  The
# declared heavy tiers (stitch/rebuild) genuinely consume far fewer repair
# minutes than the declared light tiers (ready/spot): the grade labels and
# counts are normal, but the ordinal consumption ordering is inverted.
EXTERNAL_BANDS = {
    "ready": (190, 281),
    "spot": (150, 231),
    "stitch": (30, 91),
    "rebuild": (15, 61),
}


def external_old_rows(count: int = 400, seed: int = 2601):
    """Deterministic ``count`` observations with a material heavy<light inversion."""
    rng = np.random.default_rng(seed)
    grades = ("ready", "spot", "stitch", "rebuild")
    rows = []
    for i in range(count):
        grade = grades[i % len(grades)]
        low, high = EXTERNAL_BANDS[grade]
        minutes = int(rng.integers(low, high))
        rows.append({
            "id": f"ext-old-{i + 1:04d}",
            "condition_grade": grade,
            "stitch_minutes": minutes,
            "tour_gap_days": int(rng.integers(0, 16)),
        })
    return rows
