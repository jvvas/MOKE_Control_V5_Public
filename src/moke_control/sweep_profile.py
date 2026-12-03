"""Shared signed-current profiles for simulated and hardware MOKE sweeps."""

from __future__ import annotations

import math


def _append_target_with_zero_crossing(
    milestones: list[float],
    target: float,
) -> None:
    current = milestones[-1]
    if current * target < 0.0:
        milestones.append(0.0)
    if not math.isclose(milestones[-1], target, abs_tol=1e-15):
        milestones.append(target)


def build_loop_current_profile(
    starting_current_A: float,
    maximum_current_A: float,
    minimum_current_A: float,
    points_per_loop: int,
) -> tuple[tuple[str, float], ...]:
    """Return exactly ``points_per_loop`` values for start -> max -> min -> max.

    Zero is included at polarity crossings whenever the point count permits it.
    Hardware still establishes verified zero output before every relay change,
    even for very small point counts where an explicit zero sample cannot fit.
    """

    values = (starting_current_A, maximum_current_A, minimum_current_A)
    if not all(math.isfinite(value) for value in values):
        raise ValueError("Current bounds must be finite")
    if maximum_current_A <= minimum_current_A:
        raise ValueError("Maximum current must be greater than minimum current")
    if not minimum_current_A <= starting_current_A <= maximum_current_A:
        raise ValueError("Starting current must lie between minimum and maximum")
    if isinstance(points_per_loop, bool) or points_per_loop < 4:
        raise ValueError("points_per_loop must be at least 4")

    milestones = [float(starting_current_A)]
    for target in (maximum_current_A, minimum_current_A, maximum_current_A):
        _append_target_with_zero_crossing(milestones, float(target))

    # With unusually small point counts, keep the four required extrema and
    # let the hardware relay interlock perform an unrecorded zero crossing.
    if len(milestones) > points_per_loop:
        milestones = [
            float(starting_current_A),
            float(maximum_current_A),
            float(minimum_current_A),
            float(maximum_current_A),
        ]
        deduplicated = [milestones[0]]
        for value in milestones[1:]:
            if not math.isclose(value, deduplicated[-1], abs_tol=1e-15):
                deduplicated.append(value)
        milestones = deduplicated

    leg_count = len(milestones) - 1
    if leg_count < 1 or points_per_loop - 1 < leg_count:
        raise ValueError("Point count cannot represent the requested current path")
    extra, remainder = divmod(points_per_loop - 1 - leg_count, leg_count)
    intervals = [
        1 + extra + (1 if index < remainder else 0)
        for index in range(leg_count)
    ]

    initial_max_reached = math.isclose(
        milestones[0],
        maximum_current_A,
        abs_tol=1e-15,
    )
    first_branch = (
        "ascending" if initial_max_reached and milestones[1] >= milestones[0]
        else "descending" if initial_max_reached
        else "initializing"
    )
    profile: list[tuple[str, float]] = [(first_branch, milestones[0])]
    for start, stop, interval_count in zip(
        milestones,
        milestones[1:],
        intervals,
    ):
        if not initial_max_reached:
            branch = "initializing"
            if math.isclose(stop, maximum_current_A, abs_tol=1e-15):
                initial_max_reached = True
        else:
            branch = "ascending" if stop >= start else "descending"
        for index in range(1, interval_count + 1):
            current = start + (stop - start) * index / interval_count
            profile.append((branch, current))
    return tuple(profile)
