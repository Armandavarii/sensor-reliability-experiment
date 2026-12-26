#!/usr/bin/env python3
"""Replay a recorded multi-sensor trace into the gateway, one batch per monitoring period.

  python sensor_simulator.py setup --config run_config.json --url http://localhost:8080
  python sensor_simulator.py run   --config run_config.json --url http://localhost:8080 \
         --scenario normal --out runs/normal_01 [--periods 12]

Steps performed by `run`:
  1. Drop excluded sensors, if any. Readings are replayed exactly as recorded:
     NO calibration or offset correction is applied.
  2. For period k (every period_seconds of wall-clock time) stamp ALL readings of that
     period with the real send time (source measurement time = "now") and POST one batch.
  3. Optionally inject a fault into one sensor (outlier / bias / noise).
Run it in the same WSL instance as the gateway and controller so every timestamp
comes from the same clock.
"""
import argparse, json, os, sys, time
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import requests


def load(path):
    cfg = json.load(open(path))
    cfg['_base'] = os.path.dirname(os.path.abspath(path))
    return cfg


def prepare(cfg):
    path = os.path.join(cfg['_base'], cfg['dataset'])
    df = pd.read_csv(path) if path.lower().endswith('.csv') else pd.read_excel(path)
    time_col = 'epoch' if 'epoch' in df.columns else 'Time'
    sensors = [c for c in df.columns if c != time_col and c not in cfg.get('exclude_sensors', [])]
    r0, rn = cfg['run']['start_row'], cfg['run']['rows']
    run = df[sensors].astype(float).iloc[r0:r0 + rn].reset_index(drop=True)
    times = df[time_col].astype(str).iloc[r0:r0 + rn].reset_index(drop=True)
    return sensors, run, times


def inject(value, sensor, k, sc, rng):
    """Return (value, fault_applied) for sensor at 0-based period index k."""
    if sc['type'] == 'normal' or sensor != sc.get('sensor') or k < sc.get('start_period', 0):
        return value, False
    if sc['type'] == 'outlier':
        hit = (k - sc.get('start_period', 0)) % sc['every'] == 0
        return (value + sc['magnitude'], True) if hit else (value, False)
    if sc['type'] == 'bias':
        return value + sc['magnitude'], True
    if sc['type'] == 'noise':
        return value + float(rng.normal(0, sc['std'])), True
    raise ValueError(f"unknown scenario type {sc['type']}")


def post(url, body):
    r = requests.post(url, json=body, timeout=15)
    print(f'POST {url.split("/", 3)[-1]:10s} {body if len(str(body)) < 80 else "..."} -> {r.status_code} {r.text.strip()[:100]}')
    r.raise_for_status()
    return r


def cmd_setup(cfg, args):
    base = args.url.rstrip('/')
    sensors, _, _ = prepare(cfg)
    post(base + '/config', {'alpha': cfg['alpha'], 'h': cfg['h']})
    for s in sensors:
        post(base + '/sensors', {'sensor_id': s, 'standard_deviation': cfg['sigma'].get(s, cfg['default_sigma'])})


def cmd_run(cfg, args):
    base = args.url.rstrip('/')
    sc = cfg['scenarios'][args.scenario]
    if args.period_seconds:
        cfg['period_seconds'] = args.period_seconds
    if args.first_period is not None:
        cfg['first_period'] = args.first_period
    if args.start_row is not None:
        cfg['run']['start_row'] = args.start_row
    sensors, run, times = prepare(cfg)
    n = min(args.periods or len(run), len(run))
    os.makedirs(args.out, exist_ok=True)
    json.dump({'scenario_name': args.scenario, 'scenario': sc, 'sensors': sensors}, open(os.path.join(args.out, 'scenario_used.json'), 'w'), indent=2)
    json.dump({k: v for k, v in cfg.items() if not k.startswith('_')},
              open(os.path.join(args.out, 'run_config.json'), 'w'), indent=2)
    rng = np.random.default_rng(cfg.get('seed', 42))
    period_s, first = cfg['period_seconds'], cfg.get('first_period', 1)
    truth = []
    t0 = time.monotonic() + 2.0
    print(f'running {n} periods of {period_s}s, scenario={args.scenario}')
    for k in range(n):
        delay = t0 + k * period_s - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        elif delay < -0.5:
            print(f'WARNING: period {first + k} is {-delay:.2f}s late', file=sys.stderr)
        now = time.time()                                     # measurement instant of every reading
        stamp = datetime.fromtimestamp(now, timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')
        row, readings, faulted = run.iloc[k], [], False
        for s in sensors:
            val, hit = inject(float(row[s]), s, k, sc, rng)
            faulted |= hit
            readings.append({'sensor_id': s, 'value': round(val, 4), 'time_stamp': stamp})
        post_resp = requests.post(f'{base}/batch', json={'period': first + k, 'readings': readings}, timeout=15)
        post_resp.raise_for_status()
        truth.append({'period': first + k, 'reference_value': round(float(row[sensors].median()), 4),
                      'sent_ms': int(now * 1000), 'fault_applied': int(faulted),
                      'recorded_time': times.iloc[k]})
        if (k + 1) % 10 == 0 or k == n - 1:
            print(f'  sent period {first + k} ({k + 1}/{n})')
    pd.DataFrame(truth).to_csv(os.path.join(args.out, 'ground_truth.csv'), index=False)
    print('waiting for the gateway to finish pending batches ...')
    for _ in range(90):
        h = requests.get(base + '/health', timeout=5).json()
        if h['pending'] == 0:
            break
        time.sleep(1)
    print('done; ground_truth.csv written to', args.out)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest='cmd', required=True)
    for name in ('setup', 'run'):
        s = sub.add_parser(name)
        s.add_argument('--config', default='run_config.json')
        s.add_argument('--url', default='http://localhost:8080')
        if name == 'run':
            s.add_argument('--scenario', required=True)
            s.add_argument('--out', required=True, help='run directory (same as the gateway/controller OUT_DIR)')
            s.add_argument('--periods', type=int, help='limit the number of periods (default: whole run window)')
            s.add_argument('--period-seconds', type=float, help='override period_seconds from the config (e.g. 1 or 0.5)')
            s.add_argument('--first-period', type=int, help='override first_period (use a new range when reusing a ledger)')
            s.add_argument('--start-row', type=int, help='override run.start_row (to resume a long run, use start_row N with first-period N+1)')
    args = p.parse_args()
    cfg = load(args.config)
    {'setup': cmd_setup, 'run': cmd_run}[args.cmd](cfg, args)


if __name__ == '__main__':
    main()
