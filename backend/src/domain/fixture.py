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
