#!/usr/bin/env python3
"""
Prepare the Intel Berkeley Lab dataset for the reliability experiment.

Why this exists
---------------
The Bruijn et al. benchmark provides cleaned, fault-labelled *per-sensor*
series (10 Intel Lab motes), which is excellent for offline fault-detection
benchmarking. Our consensus algorithm, however, needs *synchronised*
readings from several nearby sensors in each period. The original Intel Lab
release supports that directly: 54 motes in one lab, one reading every
31 s, a common epoch counter (same epoch = same time across motes), and
published (x, y) coordinates for every mote.

This script therefore works from the original release
(https://db.csail.mit.edu/labdata/labdata.html : data.txt.gz + mote_locs.txt)
and:
  1. loads temperature readings and mote coordinates;
  2. removes physically implausible values and duplicate epoch/mote rows;
  3. pivots to one row per epoch, one column per mote;
  4. selects a spatially compact cluster of motes with good completeness
     in the chosen window (geometry alone is not enough: some motes are
     missing/truncated or faulty);
  5. writes a wide CSV with only complete rows, ready for the simulator /
     offline evaluator, plus a residual-based sigma table
     (sigma_i = max(kappa * baseline residual RMS_i, floor), no calibration
     of the values themselves) and a short selection report.

Example
-------
  python prepare_intel_lab.py --data data.txt.gz --locs mote_locs.txt \
      --start 2004-02-28 --days 7 --sensors 12 --kappa 3 \
      --outdir intel_lab_prepared
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import numpy as np
import pandas as pd


def load_readings(path: Path) -> pd.DataFrame:
    cols = ["date", "time", "epoch", "moteid", "temperature",
            "humidity", "light", "voltage"]
    frame = pd.read_csv(path, sep=r"\s+", names=cols,
                        compression="infer", low_memory=False)
    frame["timestamp"] = pd.to_datetime(frame["date"] + " " + frame["time"],
                                        errors="coerce")
    frame = frame.dropna(subset=["timestamp", "epoch", "moteid", "temperature"])
    frame["epoch"] = frame["epoch"].astype(int)
    frame["moteid"] = frame["moteid"].astype(int)
    return frame


def load_locations(path: Path) -> pd.DataFrame:
    locs = pd.read_csv(path, sep=r"\s+", names=["moteid", "x", "y"])
    return locs.dropna().drop_duplicates("moteid").set_index("moteid")


def pivot_temperature(frame: pd.DataFrame, temp_range: tuple[float, float]) -> pd.DataFrame:
    lo, hi = temp_range
    clean = frame[(frame["temperature"] >= lo) & (frame["temperature"] <= hi)]
    # Duplicate epoch/mote pairs occur in the raw log; keep their median.
    grouped = (clean.groupby(["epoch", "moteid"])["temperature"]
               .median().reset_index())
    wide = grouped.pivot(index="epoch", columns="moteid", values="temperature")
    return wide.sort_index()


def select_cluster(wide: pd.DataFrame, locs: pd.DataFrame, n_sensors: int,
                   min_completeness: float, max_radius: float = 10.0,
                   quiet: bool = False) -> tuple[list[int], pd.DataFrame]:
    completeness = wide.notna().mean()
    # Quality screen: robust residual scale against the all-mote row median.
    # This rejects motes whose readings are wildly inconsistent with the lab
    # (natural faults / spikes) without calibrating anyone's values.
    row_median = wide.median(axis=1)
    robust_scale = {}
    for m in wide.columns:
        resid = (wide[m] - row_median).dropna()
        robust_scale[int(m)] = (float(resid.abs().median() / 0.6745)
                                if len(resid) else np.inf)

    # Candidate pool: every mote that reports at least sometimes and passes
    # the quality screen. Restricting to the most complete motes first (as an
    # earlier version did) forces a geographically scattered "cluster",
    # because the most complete motes happen to sit all over the lab.
    candidates = [int(m) for m in wide.columns
                  if int(m) in locs.index
                  and completeness[m] >= 0.25
                  and robust_scale[int(m)] <= 2.5]
    if len(candidates) < n_sensors:
        candidates = [int(m) for m in wide.columns if int(m) in locs.index]
    threshold_used = float(min(completeness[m] for m in candidates))
    if not quiet:
        n_pass = int((completeness >= min_completeness).sum())
        print(f"NOTE: {n_pass} motes pass completeness >= "
              f"{min_completeness:.0%}; candidate pool is {len(candidates)} "
              f"motes after completeness/quality screening.")

    # Prefer many complete epochs, but only within a spatially compact
    # cluster: a 22 m "cluster" is the whole lab, not redundant sensing.
    best = None
    radius_limit = max_radius
    while best is None and radius_limit <= 40.0:
        for centre in candidates:
            cx, cy = locs.loc[centre, ["x", "y"]]
            dists = sorted(
                (math.hypot(cx - locs.loc[m, "x"], cy - locs.loc[m, "y"]), m)
                for m in candidates)
            chosen = [m for _, m in dists[:n_sensors]]
            radius = dists[n_sensors - 1][0]
            if radius > radius_limit:
                continue
            complete = wide[chosen].dropna()
            complete_rows = len(complete)
            # Raw Intel Lab data contain natural spikes/faults, so rank
            # clusters by *usable* epochs (complete and mutually consistent),
            # not merely complete ones.
            usable_rows = int(((complete.max(axis=1) - complete.min(axis=1)) <= 5.0).sum())
            score = (usable_rows, complete_rows, -radius)
            if best is None or score > best[0]:
                best = (score, centre, chosen, radius, complete_rows, usable_rows)
        if best is None:
            radius_limit *= 1.5
            if not quiet:
                print(f"NOTE: no {n_sensors}-mote cluster within "
                      f"{radius_limit / 1.5:.0f} m; relaxing radius limit "
                      f"to {radius_limit:.0f} m.")

    _, centre, chosen, radius, complete_rows, usable_rows = best
    report = pd.DataFrame({
        "moteid": chosen,
        "x_m": [locs.loc[m, "x"] for m in chosen],
        "y_m": [locs.loc[m, "y"] for m in chosen],
        "distance_to_centre_m": [
            math.hypot(locs.loc[m, "x"] - locs.loc[centre, "x"],
                       locs.loc[m, "y"] - locs.loc[centre, "y"]) for m in chosen],
        "completeness": [completeness[m] for m in chosen],
        "robust_residual_scale_C": [robust_scale[m] for m in chosen],
        "median_temperature_C": [wide[m].median() for m in chosen],
    }).sort_values("distance_to_centre_m")
    report.attrs["centre"] = centre
    report.attrs["radius_m"] = radius
    report.attrs["complete_rows"] = complete_rows
    report.attrs["usable_rows_spread_le_5C"] = usable_rows
    report.attrs["completeness_threshold_used"] = threshold_used
    report.attrs["top_completeness"] = [
        (int(m), round(float(completeness[m]), 3))
        for m in completeness.sort_values(ascending=False).head(15).index]
    return chosen, report


def sigma_table(data: np.ndarray, names: list[str], baseline_rows: int,
                kappa: float, floor: float) -> pd.DataFrame:
    baseline = data[:baseline_rows]
    residuals = baseline - np.median(baseline, axis=1, keepdims=True)
    rms = np.sqrt(np.mean(residuals ** 2, axis=0))
    # Robust RMS: plain RMS is inflated by occasional spikes (one mote in
    # the first run gave RMS = 4.0 C, i.e. sigma = 12 C, which is useless).
    robust_rms = np.median(np.abs(residuals), axis=0) / 0.6745
    # Winsorised RMS: robust RMS alone understates heavy tails (a mote can
    # sit exactly on the median half the time yet spike often), so cap
    # residuals at 3 robust sigmas before computing RMS. Sigma is based on
    # this, between the fragile plain RMS and the optimistic robust RMS.
    caps = np.maximum(3.0 * robust_rms, 0.05)
    winsorised = np.clip(residuals, -caps, caps)
    winsorised_rms = np.sqrt(np.mean(winsorised ** 2, axis=0))
    return pd.DataFrame({
        "sensor": names,
        "median_offset_C": np.median(residuals, axis=0),
        "residual_rms_C": rms,
        "residual_robust_rms_C": robust_rms,
        "residual_winsorised_rms_C": winsorised_rms,
        "sigma_C": np.maximum(kappa * winsorised_rms, floor),
    })


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data", type=Path, required=True,
                        help="Intel Lab data.txt or data.txt.gz")
    parser.add_argument("--locs", type=Path, required=True,
                        help="Intel Lab mote_locs.txt")
    parser.add_argument("--start", default="2004-02-28",
                        help="first date to use (Bruijn et al. use the first week)")
    parser.add_argument("--days", type=float, default=7.0)
    parser.add_argument("--search-total-days", type=float, default=0.0,
                        help="if > --days, slide the window day by day over "
                             "this many days and keep the window whose "
                             "compact cluster has the most complete rows")
    parser.add_argument("--sensors", type=int, default=12)
    parser.add_argument("--max-radius", type=float, default=10.0,
                        help="maximum cluster radius in metres")
    parser.add_argument("--min-completeness", type=float, default=0.80)
    parser.add_argument("--temp-range", default="10,35",
                        help="plausible indoor range, e.g. 10,35")
    parser.add_argument("--max-row-spread", type=float, default=5.0,
                        help="drop complete epochs whose sensor spread exceeds this (natural spikes/faults); 0 disables")
    parser.add_argument("--baseline-rows", type=int, default=2000,
                        help="complete rows used for residual-based sigma")
    parser.add_argument("--kappa", type=float, default=3.0)
    parser.add_argument("--sigma-floor", type=float, default=0.15)
    parser.add_argument("--outdir", type=Path, default=Path("intel_lab_prepared"))
    args = parser.parse_args()

    frame = load_readings(args.data)
    start = pd.Timestamp(args.start)
    total_days = max(args.days, args.search_total_days)
    frame = frame[(frame["timestamp"] >= start) &
                  (frame["timestamp"] < start + pd.Timedelta(days=total_days))]
    if frame.empty:
        raise SystemExit("no readings in the selected window")

    lo, hi = (float(v) for v in args.temp_range.split(","))
    wide_all = pivot_temperature(frame, (lo, hi))
    epoch_time = frame.groupby("epoch")["timestamp"].median()
    locs = load_locations(args.locs)

    if args.search_total_days > args.days:
        # Slide a window of --days over the search range, one day at a time,
        # and keep the window whose compact cluster overlaps best in time.
        epochs_per_day = 86400 / 31
        window_len = int(args.days * epochs_per_day)
        step = int(epochs_per_day)
        best = None
        # Also track the best window for other cluster sizes: requiring all
        # 12 motes in every epoch may be too strict for this deployment,
        # and 8-10 nearby sensors may be the better design point.
        compare_counts = sorted({8, 10, 12, args.sensors})
        best_by_count: dict[int, tuple] = {}
        for offset in range(0, max(1, len(wide_all) - window_len + 1), step):
            window = wide_all.iloc[offset:offset + window_len]
            if len(window) < window_len * 0.5:
                continue
            first_epoch = int(window.index[0])
            for count in compare_counts:
                chosen_w, report_w = select_cluster(
                    window, locs, count, args.min_completeness,
                    max_radius=args.max_radius, quiet=True)
                score = (report_w.attrs["usable_rows_spread_le_5C"],
                         report_w.attrs["complete_rows"],
                         -report_w.attrs["radius_m"])
                if count == args.sensors:
                    print(f"window from epoch {first_epoch} "
                          f"({epoch_time.get(first_epoch, '')}): "
                          f"usable_rows={score[0]}, complete_rows={score[1]}, "
                          f"radius={report_w.attrs['radius_m']:.1f} m, "
                          f"centre=MOTE{report_w.attrs['centre']:02d}")
                    if best is None or score > best[0]:
                        best = (score, window, chosen_w, report_w)
                if (count not in best_by_count
                        or score > best_by_count[count][0]):
                    best_by_count[count] = (
                        score, str(epoch_time.get(first_epoch, "")),
                        report_w.attrs["centre"],
                        [f"MOTE{m:02d}" for m in chosen_w])
        print("\nBest window per cluster size (radius <= "
              f"{args.max_radius:.0f} m):")
        for count in compare_counts:
            score, when, centre, names_w = best_by_count[count]
            print(f"  {count} sensors: usable_rows={score[0]}, complete_rows={score[1]}, "
                  f"radius={-score[2]:.1f} m, centre=MOTE{centre:02d}, "
                  f"window_start={when}, sensors={','.join(names_w)}")
        print()
        _, wide, chosen, report = best
    else:
        wide = wide_all
        chosen, report = select_cluster(wide, locs, args.sensors,
                                        args.min_completeness,
                                        max_radius=args.max_radius)
    window_start_time = epoch_time.get(int(wide.index[0]))

    selected = wide[chosen].dropna().copy()
    complete_before_filter = len(selected)
    if args.max_row_spread > 0:
        spread = selected.max(axis=1) - selected.min(axis=1)
        selected = selected[spread <= args.max_row_spread]
    names = [f"MOTE{m:02d}" for m in chosen]
    selected.columns = names
    selected.insert(0, "epoch", selected.index)
    selected = selected.reset_index(drop=True)

    sigmas = sigma_table(selected[names].to_numpy(), names,
                         min(args.baseline_rows, len(selected)),
                         args.kappa, args.sigma_floor)

    args.outdir.mkdir(parents=True, exist_ok=True)
    selected.to_csv(args.outdir / "intel_lab_wide.csv", index=False)
    report.to_csv(args.outdir / "selected_sensors.csv", index=False)
    sigmas.to_csv(args.outdir / "sigma_table.csv", index=False)
    summary = {
        "window_start": str(window_start_time) if window_start_time is not None
                        else str(start.date()),
        "window_days": args.days,
        "epochs_in_window": int(len(wide)),
        "complete_rows_before_spread_filter": int(complete_before_filter),
        "complete_rows_selected": int(len(selected)),
        "max_row_spread_C": args.max_row_spread,
        "centre_mote": int(report.attrs["centre"]),
        "cluster_radius_m": round(float(report.attrs["radius_m"]), 2),
        "sensors": names,
        "completeness_threshold_used": round(
            float(report.attrs["completeness_threshold_used"]), 3),
        "top_motes_by_completeness": report.attrs["top_completeness"],
        "kappa": args.kappa,
        "note": "One row = one epoch (31 s). Replay at 1 s/period is a 31x speed-up.",
    }
    (args.outdir / "summary.json").write_text(json.dumps(summary, indent=2))

    print(json.dumps(summary, indent=2))
    print(report.round(3).to_string(index=False))
    print(sigmas.round(3).to_string(index=False))
    print(f"\nWrote {args.outdir}/intel_lab_wide.csv (+ sigma/selection tables)")


if __name__ == "__main__":
    main()
