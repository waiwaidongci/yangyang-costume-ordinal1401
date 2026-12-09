"""Stability judgement for the ordered grade coding.

The workshop's four inspection words (``ready < spot < stitch < rebuild``) are
encoded as nested ordinal levels and drive the repair vectors, stitch-minutes
totals and rush flags downstream.  When the tour switches to an external
troupe's old costumes, the declared tiers can stop lining up with the actual
consumption ``stitch_minutes``: a heavy tier may consume *less* than a light
tier (a 倒挂 / inversion), even though every grade still has a normal count.

This module is pure: it takes evaluated records (the output of
:mod:`src.domain.algorithm`) and returns a deterministic stability report.
Two remediation paths are supported for every inversion record:

* ``exclude``  - the record leaves the handoff and enters supplementary
  inspection (补查);
* ``regrade``  - the record is assigned a new level from this batch's own
  consumption distribution (按本批实耗重定档).

The original grade word, ordinal code and cumulative vector are always carried
on the item so the original numbering basis (原编号依据) can be read back.
"""
from bisect import bisect_right
from statistics import median

import numpy as np

from src.domain.algorithm import GRADES, LEVEL, ORDINAL_COLUMNS

# Verdict / disposition vocabulary (also enforced by the database CHECKs).
STABLE = "stable"
INVERTED = "inverted"

PENDING = "pending"
EXCLUDE = "exclude"
REGRADE = "regrade"
KEEP = "keep"

DISPOSITION_VALUES = (PENDING, EXCLUDE, REGRADE, KEEP)
TERMINAL_DISPOSITIONS = (EXCLUDE, REGRADE, KEEP)

# A reversal is material only when the higher tier's mean consumption is lower
# by more than an absolute floor and a relative share of the lower tier's
# centre.  The margins keep ordinary measurement noise inside a normally
# monotone batch (the seeded w17 data has adjacent gaps around 26 minutes).
REVERSAL_ABS_MINUTES = 5.0
REVERSAL_RELATIVE = 0.10

# Consumption strata used for batch-actual re-grading (rank bands).
CALIBRATION_QUANTILES = (0.25, 0.50, 0.75)

# Cross-batch "new normal" adjudication.  Treating a repeated inversion as the
# new regime is only accepted when the unreleased scope still covers at least
# two same-signature batches and a meaningful number of pieces.
NEW_NORMAL_MIN_PENDING_BATCHES = 2
NEW_NORMAL_MIN_PENDING_RECORDS = 70

REGIME_STABLE = "stable"
REGIME_ISOLATED = "isolated_anomaly"
REGIME_NEW_NORMAL = "new_normal"

RECOMMEND_RELEASE = "release"
RECOMMEND_RECHECK = "exclude_for_recheck"
RECOMMEND_REGRADE = "regrade_by_consumption"

# Action codes exposed on the resolved handoff.
ACTION_RELEASE_FULL = "release_costume_repair_vectors"
ACTION_RELEASE_USABLE_TIERS = "release_usable_grade_tiers"


def tier_statistics(records):
    """Per-grade count / centre / spread for the declared ordered tiers."""
    grouped = {grade: [] for grade in GRADES}
    for row in records:
        grouped[row["condition_grade"]].append(int(row["stitch_minutes"]))
    stats = {}
    for grade in GRADES:
        values = grouped[grade]
        if values:
            stats[grade] = {
                "grade": grade,
                "level": LEVEL[grade],
                "count": len(values),
                "mean_minutes": round(sum(values) / len(values), 6),
                "median_minutes": float(median(values)),
                "min_minutes": min(values),
                "max_minutes": max(values),
            }
        else:
            stats[grade] = {
                "grade": grade, "level": LEVEL[grade], "count": 0,
                "mean_minutes": None, "median_minutes": None,
                "min_minutes": None, "max_minutes": None,
            }
    return stats


def adjacent_ordering(tier_stats):
    """Compare every adjacent declared pair against the monotone expectation."""
    pairs = []
    for lower, higher in zip(GRADES[:-1], GRADES[1:]):
        lo = tier_stats[lower]["mean_minutes"]
        hi = tier_stats[higher]["mean_minutes"]
        if lo is None or hi is None:
            pairs.append({
                "lower_grade": lower, "higher_grade": higher,
                "lower_level": LEVEL[lower], "higher_level": LEVEL[higher],
                "lower_mean_minutes": lo, "higher_mean_minutes": hi,
                "gap_minutes": None, "reversed": False, "material": False,
                "reason": "missing_grade",
            })
            continue
        gap = round(hi - lo, 6)
        margin = max(REVERSAL_ABS_MINUTES, REVERSAL_RELATIVE * lo)
        material = hi < lo - margin
        pairs.append({
            "lower_grade": lower, "higher_grade": higher,
            "lower_level": LEVEL[lower], "higher_level": LEVEL[higher],
            "lower_mean_minutes": round(lo, 6), "higher_mean_minutes": round(hi, 6),
            "gap_minutes": gap, "margin_minutes": round(margin, 6),
            "reversed": gap < 0, "material": bool(material),
            "reason": "consumption_order_reversed" if material else (
                "within_noise" if gap < 0 else "ordered"),
        })
    return pairs


def calibration_bounds(minutes_values):
    """Quantile cut points that split this batch's actual consumption into 4 bands."""
    values = np.asarray(minutes_values, dtype=float)
    bounds = [float(x) for x in np.quantile(values, CALIBRATION_QUANTILES)]
    return bounds


def calibrated_level(minutes, bounds):
    """Map a consumption value to a 0..3 band using the batch calibration."""
    return int(bisect_right(bounds, float(minutes)))


def ordinal_vector(level):
    """The cumulative encoding vector used by the downstream repair vectors."""
    return {name: int(level >= threshold) for threshold, name in enumerate(ORDINAL_COLUMNS, 1)}


def _pair_label(pair):
    return f"{pair['lower_grade']}->{pair['higher_grade']}"


def assess_stability(records):
    """Return the full deterministic stability report for evaluated records."""
    if not records:
        raise ValueError("Stability assessment requires at least one record.")

    tier_stats = tier_statistics(records)
    pairs = adjacent_ordering(tier_stats)
    material_pairs = [pair for pair in pairs if pair["material"]]
    status = INVERTED if material_pairs else STABLE

    all_minutes = [int(row["stitch_minutes"]) for row in records]
    bounds = calibration_bounds(all_minutes)

    present_centres = [
        (grade, tier_stats[grade]["mean_minutes"])
        for grade in GRADES if tier_stats[grade]["count"] > 0
    ]
    observed_order = [grade for grade, _ in sorted(present_centres, key=lambda item: (item[1], LEVEL[item[0]]))]

    heavy = [r["stitch_minutes"] for r in records if r["damage_level"] >= 2]
    light = [r["stitch_minutes"] for r in records if r["damage_level"] <= 1]
    heavy_light_gap = round(
        (sum(heavy) / len(heavy) if heavy else 0.0) - (sum(light) / len(light) if light else 0.0), 6)
    direction = "reversed" if heavy_light_gap < -REVERSAL_ABS_MINUTES else "normal"

    # Record-level inversion set: a record crosses the midpoint boundary of a
    # material adjacent reversal involving its declared tier.  Records in tiers
    # that never touch a material pair stay aligned, so usable tiers are
    # preserved instead of being swept into the hold set.
    crossing = {}
    for pair in material_pairs:
        boundary = (pair["lower_mean_minutes"] + pair["higher_mean_minutes"]) / 2.0
        label = _pair_label(pair)
        lower_grade = pair["lower_grade"]
        higher_grade = pair["higher_grade"]
        for row in records:
            grade = row["condition_grade"]
            minutes = int(row["stitch_minutes"])
            if grade == lower_grade and minutes >= boundary:
                crossing.setdefault(row["id"], label)
            elif grade == higher_grade and minutes < boundary:
                crossing.setdefault(row["id"], label)

    items = []
    inversion_ids = []
    aligned_count = 0
    for row in records:
        original_level = int(row["damage_level"])
        minutes = int(row["stitch_minutes"])
        consumption_level = calibrated_level(minutes, bounds)
        pair_label = crossing.get(row["id"])
        is_inverted = status == INVERTED and pair_label is not None
        item_flag = INVERTED if is_inverted else "aligned"
        if is_inverted:
            inversion_ids.append(row["id"])
        else:
            aligned_count += 1

        items.append({
            "id": row["id"],
            "record_id": row["id"],
            "condition_grade": row["condition_grade"],
            "original_condition_grade": row["condition_grade"],
            "damage_level": original_level,
            "original_damage_level": original_level,
            "original_grade": row["condition_grade"],
            "original_level": original_level,
            "original_code": f"{row['condition_grade']}#{original_level}",
            "original_vector": [ordinal_vector(original_level)[name] for name in ORDINAL_COLUMNS],
            "stitch_minutes": minutes,
            "tour_gap_days": int(row.get("tour_gap_days", 0)),
            "review": bool(row.get("review", False)),
            "stability_flag": item_flag,
            "flag": item_flag,
            "inverted": bool(is_inverted),
            "inversion_pair": pair_label,
            "consumption_level": consumption_level,
            "calibrated_level": consumption_level,
            "regrade_level": consumption_level,
            "resolved_grade": GRADES[consumption_level],
            "resolved_level": consumption_level,
            "regrade_basis": {
                "method": "batch_consumption_quantile_bands",
                "quantiles": list(CALIBRATION_QUANTILES),
                "bounds_minutes": [round(b, 6) for b in bounds],
                "rule": "level = number of quantile cuts below stitch_minutes",
            },
            # Persistence state; the service layer overlays the stored disposition.
            "disposition": PENDING if is_inverted else KEEP,
        })

    grade_counts = {grade: tier_stats[grade]["count"] for grade in GRADES}
    report = {
        "engine": "ordinal_consumption_stability",
        "status": status,
        "rule": {
            "centre": "mean_stitch_minutes",
            "absolute_margin_minutes": REVERSAL_ABS_MINUTES,
            "relative_margin": REVERSAL_RELATIVE,
            "quantiles": list(CALIBRATION_QUANTILES),
        },
        "tier_stats": tier_stats,
        "grade_counts": grade_counts,
        "expected_order": list(GRADES),
        "observed_order_by_mean": observed_order,
        "adjacent_pairs": pairs,
        "inversion_pairs": [
            {**pair, "pair": _pair_label(pair)} for pair in material_pairs
        ],
        "inversion_pair_labels": [_pair_label(pair) for pair in material_pairs],
        "signature": {
            "heavy_light_gap_minutes": heavy_light_gap,
            "direction": direction,
            "heavy_grade_centre_minutes": round(sum(heavy) / len(heavy), 6) if heavy else None,
            "light_grade_centre_minutes": round(sum(light) / len(light), 6) if light else None,
        },
        "calibration": {
            "method": "batch_consumption_quantile_bands",
            "quantiles": list(CALIBRATION_QUANTILES),
            "bounds_minutes": [round(b, 6) for b in bounds],
        },
        "inversion_record_ids": inversion_ids,
        "inverted_ids": inversion_ids,
        "stable_grades": [
            grade for grade in GRADES
            if not any(p["lower_grade"] == grade or p["higher_grade"] == grade for p in material_pairs)
        ],
        "counts": {
            "total": len(records),
            "aligned": aligned_count,
            "inverted": len(inversion_ids),
            "stable_tier_count": len(GRADES) - len({
                g for p in material_pairs for g in (p["lower_grade"], p["higher_grade"])}),
        },
        "items": items,
        "recommendation": RECOMMEND_RELEASE if status == STABLE else RECOMMEND_RECHECK,
        "adjudication": None,
    }
    return report


def regrade_record(item, calibration):
    """Return the resolved level/grade for one record under stored calibration."""
    bounds = calibration["bounds_minutes"]
    level = calibrated_level(item["stitch_minutes"], bounds)
    return level, GRADES[level]


def adjudicate_regime(current, prior_history, scope=None):
    """Decide whether a repeated inversion is the team's new normal.

    ``prior_history`` is ordered newest-first and describes earlier batches
    (each with ``status``, ``direction``, ``issued`` and ``row_count``).
    The unreleased scope is combined with the repeated signature: a previous
    batch that was already handed out is frozen precedent, while the decision
    to adopt a new calibration only follows when the not-yet-issued range still
    contains at least two same-signature batches and a meaningful piece count.
    """
    scope = scope or {}
    current_sig = current["signature"]
    prior = prior_history[0] if prior_history else None
    prior_same = bool(
        prior
        and prior.get("status") == INVERTED
        and prior.get("direction") == current_sig["direction"]
    )

    pending_same_prior = [
        item for item in prior_history
        if not item.get("issued")
        and item.get("status") == INVERTED
        and item.get("direction") == current_sig["direction"]
    ]
    pending_batches = 1 + len(pending_same_prior)  # current batch is always unissued here
    pending_records = int(current["counts"]["total"]) + sum(
        int(item.get("row_count") or 0) for item in pending_same_prior)

    criteria = {
        "previous_batch_same_signature": prior_same,
        "previous_batch": {
            "batch_name": prior.get("batch_name") if prior else None,
            "run_id": prior.get("run_id") if prior else None,
            "status": prior.get("status") if prior else None,
            "direction": prior.get("direction") if prior else None,
            "issued": prior.get("issued") if prior else None,
        },
        "unreleased_same_regime_batches": pending_batches,
        "unreleased_same_regime_records": pending_records,
        "min_pending_batches": NEW_NORMAL_MIN_PENDING_BATCHES,
        "min_pending_records": NEW_NORMAL_MIN_PENDING_RECORDS,
        "scope": scope,
    }

    if current["status"] == STABLE:
        regime = REGIME_STABLE
        recommendation = RECOMMEND_RELEASE
        reason = "本批档位-实耗顺序稳定，沿用原有序编码整批交接。"
    elif (prior_same and pending_batches >= NEW_NORMAL_MIN_PENDING_BATCHES
          and pending_records >= NEW_NORMAL_MIN_PENDING_RECORDS):
        regime = REGIME_NEW_NORMAL
        recommendation = RECOMMEND_REGRADE
        reason = (
            "上一批出现同向后置倒挂，且未发范围仍覆盖 %d 个同特征批次、%d 件；"
            "判定外团旧衣改变了实耗常态，按本批实耗重定档并更新校准，而非整批补查。"
            % (pending_batches, pending_records)
        )
    else:
        regime = REGIME_ISOLATED
        recommendation = RECOMMEND_RECHECK
        reason = (
            "本批倒挂缺少足够的同特征未发范围支撑新常态（上一批同特征=%s，"
            "未发同特征批次=%d，件数=%d）；倒挂记录先退出交接补查，保留原编号依据。"
            % (prior_same, pending_batches, pending_records)
        )

    return {
        "regime": regime,
        "is_new_normal": regime == REGIME_NEW_NORMAL,
        "recommendation": recommendation,
        "reason": reason,
        "criteria": criteria,
    }
