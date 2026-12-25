"""Evaluate one run. ONE command after the run gives a plain-language report, tables and figures.

  python evaluation/plot_results.py --run runs/<name> [--aoi-start 100] [--aoi-periods 4]

Run it BEFORE resetting the network: for the detailed split of the orderer / delivery / peer-commit time it copies the
container logs (docker logs --timestamps ...) into the run folder itself. Without them (or with --no-docker) that part of
the breakdown is shown as one block.

Inputs it uses from <run>/ : metrics.csv, commits.csv, batch_results.jsonl, ground_truth.csv, run_config.json,
scenario_used.json, resource_samples.csv (optional), notes.txt (optional free text copied into the report).

Output, all in <run>/results/ :
  report.md                    START HERE (plain-language summary with the tables)
  figures/aoi_window.png       age of information (AoI) over a few periods (default: 4 periods from period 100)
  figures/delay_breakdown.png  average time per part of the transaction flow, stall periods held back
  figures/delay_over_time.png  delay of every update, stalls shaded
  figures/reliability_by_sensor.png, reliability_overview.png, confidence_consensus.png, readings_consensus.png
  figures/resources.png        CPU and memory of gateway, controller, peers, orderer and chaincode
  tables/                      aoi_stats.csv, delay_breakdown.csv, reliability_stats.csv, resource_summary.csv, timeseries.csv

Stall = a batch whose total delay (gateway receipt to commit status) exceeds median + max(200 ms, 8 robust sigmas).
Batches less than 2 s apart form one stall episode; every batch inside an episode is held back from the "typical" numbers.
"""
import argparse, json, os, re, subprocess
import numpy as np
import pandas as pd
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.dates as mdates

ap = argparse.ArgumentParser()
ap.add_argument('--run', required=True, help='run directory')
ap.add_argument('--aoi-start', type=int, default=100, help='first period of the AoI close-up figure')
ap.add_argument('--aoi-periods', type=int, default=4, help='number of periods in the AoI close-up figure')
ap.add_argument('--window', type=int, default=60, help='rolling-mean window (periods) for the confidence curve')
ap.add_argument('--no-docker', action='store_true', help='do not try to copy the container logs')
a = ap.parse_args()
P = lambda *n: os.path.join(a.run, *n)
OUT = P('results'); FIG = os.path.join(OUT, 'figures'); TAB = os.path.join(OUT, 'tables')
os.makedirs(FIG, exist_ok=True); os.makedirs(TAB, exist_ok=True)
T = lambda n: os.path.join(TAB, n)


def save(fig, name):
    fig.tight_layout(); fig.savefig(os.path.join(FIG, name), dpi=150); plt.close(fig)


def load_json(name):
    return json.load(open(P(name))) if os.path.exists(P(name)) else {}


# =============================================================== 1. load and join the raw logs
for need in ('metrics.csv', 'commits.csv', 'batch_results.jsonl'):
    if not os.path.exists(P(need)):
        raise SystemExit(f'{P(need)} not found (run the controller and the gateway with OUT_DIR={a.run})')
cfg = load_json('run_config.json')
sc_file = load_json('scenario_used.json'); sc = sc_file.get('scenario', {})
faulty = sc.get('sensor') if sc.get('type') not in (None, 'normal') else None
period_ms = cfg['period_seconds'] * 1000 if cfg.get('period_seconds') else None
notes = open(P('notes.txt')).read().strip() if os.path.exists(P('notes.txt')) else ''

bm = pd.read_csv(P('metrics.csv')).merge(pd.read_csv(P('commits.csv')).drop_duplicates('period'), on='period', how='left')
bm = bm.sort_values('period').reset_index(drop=True)
gt = pd.read_csv(P('ground_truth.csv')) if os.path.exists(P('ground_truth.csv')) else pd.DataFrame()
EPOCH = pd.Timestamp('1970-01-01', tz='UTC')
rows = []
for line in open(P('batch_results.jsonl')):
    b = json.loads(line)
    if not b['valid']:
        continue                                  # an invalid transaction never changed the ledger
    res = b['result']
    for r in res['readings']:
        rows.append({'period': res['period_number'], 'sensor_id': r['sensor_id'], 'value': r['value'], 'time_stamp': r['time_stamp'],
                     'reliability_score': r['reliability_score'], 'consensus_estimate': res['consensus_estimate'],
                     'confidence_score': res['confidence_score']})
if not rows:
    raise SystemExit('no committed batches found in batch_results.jsonl')
rd = pd.DataFrame(rows)
rd['source_ms'] = (pd.to_datetime(rd.time_stamp, utc=True) - EPOCH) / pd.Timedelta(milliseconds=1)
rd = rd.merge(bm[['period', 'controller_received_ms']], on='period', how='left')
src = rd.drop_duplicates('period').set_index('period').source_ms
bm['source_ms'] = bm.period.map(src)
valid = bm[bm.valid == 1].copy()
dropped = bm[bm.status_code == 'DROPPED_STALE']
conflicts = bm[bm.status_code == 'MVCC_READ_CONFLICT']
has_split = {'submit_ms', 'status_ms'} <= set(bm.columns) and bm.submit_ms.notna().any()

# =============================================================== 2. stall episodes
gw = valid.dropna(subset=['committed_ms']).copy()
gw['gw_total_ms'] = gw.committed_ms - gw.received_ms
med_t = gw.gw_total_ms.median(); mad_t = (gw.gw_total_ms - med_t).abs().median() * 1.4826
stall_thr = med_t + max(200.0, 8 * mad_t)
episodes = []
for _, r in gw[gw.gw_total_ms > stall_thr].sort_values('received_ms').iterrows():
    if episodes and r.received_ms - episodes[-1]['last_recv'] <= 2000:
        e = episodes[-1]; e['end'] = max(e['end'], r.committed_ms); e['last_recv'] = r.received_ms
        e['n'] += 1; e['max_ms'] = max(e['max_ms'], r.gw_total_ms)
    else:
        episodes.append(dict(start=r.received_ms, end=r.committed_ms, last_recv=r.received_ms, n=1, max_ms=r.gw_total_ms,
                             first_period=int(r.period)))
valid['in_stall'] = valid.received_ms.map(lambda t: any(e['start'] <= t <= e['end'] for e in episodes))
t0_run = bm.received_ms.min()
ep_df = pd.DataFrame([{'episode': i + 1, 'first_period': e['first_period'], 'start (s)': round((e['start'] - t0_run) / 1000, 1),
                       'duration (s)': round((e['end'] - e['start']) / 1000, 2), 'slow batches': e['n'],
                       'worst delay (ms)': round(e['max_ms'])} for i, e in enumerate(episodes)])

# =============================================================== 3. time spent in each part of the flow
def collect_log(container, fname):
    if os.path.exists(P(fname)) or a.no_docker:
        return
    try:
        out = subprocess.run(['docker', 'logs', '--timestamps', container], capture_output=True, text=True, timeout=120)
        if out.returncode == 0 and (out.stdout or out.stderr):
            open(P(fname), 'w').write(out.stdout + out.stderr); print(f'copied the log of {container}')
        else:
            print(f'could not read the log of {container} (network already reset?)')
    except (OSError, subprocess.SubprocessError):
        print(f'docker not available; skipping the log of {container}')


collect_log('peer0.org1.example.com', 'peer_org1.log'); collect_log('orderer.example.com', 'orderer.log')
peer = ord_blk = None
if os.path.exists(P('peer_org1.log')):
    pat = re.compile(r'^(\S+)\s.*Committed block \[(\d+)\] with (\d+) transaction\(s\) in (\d+)ms')
    prow = []
    for line in open(P('peer_org1.log'), errors='replace'):
        g = pat.match(line)
        if g:
            prow.append({'block': int(g.group(2)), 't_ms': pd.Timestamp(g.group(1)).timestamp() * 1000, 'commit_ms': float(g.group(4))})
    peer = pd.DataFrame(prow).drop_duplicates('block').set_index('block') if prow else None
if os.path.exists(P('orderer.log')):
    ord_blk = {}
    for line in open(P('orderer.log'), errors='replace'):
        tok = line.split(' ', 1)
        for key, rx in (('created', r'Created block \[(\d+)\]'), ('written', r'Writing block \[(\d+)\]')):
            g = re.search(rx, line)
            if g:
                try:
                    ord_blk.setdefault(int(g.group(1)), {})[key] = pd.Timestamp(tok[0]).timestamp() * 1000
                except ValueError:
                    pass
ctrl = valid.controller_received_ms - valid.committed_ms          # event delivery to the controller (about 0)
st = pd.DataFrame(index=valid.index)
st['http'] = valid.received_ms - valid.source_ms
st['queue'] = valid.queue_ms if 'queue_ms' in valid else valid.endorse_start_ms - valid.received_ms
st['endorse'] = valid.endorsement_ms
detailed = False
if has_split:
    st['submit'] = valid.submit_ms
    if peer is not None and ord_blk:
        def _one(r):
            b = int(r.block_number) if pd.notna(r.block_number) else None
            o = ord_blk.get(b, {})
            if b is None or b not in peer.index or 'created' not in o or 'written' not in o:
                return [np.nan] * 4
            pe, pc = peer.loc[b, 't_ms'], peer.loc[b, 'commit_ms']; sd = r.endorsed_ms + r.submit_ms
            return [o['written'] - sd, (pe - pc) - o['written'], pc, r.committed_ms - pe]
        det = pd.DataFrame([_one(r) for _, r in valid.iterrows()], index=valid.index, columns=['orderer', 'delivery', 'peer', 'notify'])
        if det.notna().all(axis=1).sum() > 10:
            st['orderer'] = det.orderer; st['delivery'] = det.delivery; st['peer'] = det.peer; st['notify'] = det.notify + ctrl
            detailed = True
        else:
            print('container logs found but too few blocks matched; using the coarse breakdown')
    if not detailed:
        st['commit_wait'] = valid.status_ms + ctrl
else:
    st['ordering_commit'] = valid.ordering_commit_ms + ctrl
NAMES = {'http': 'Sensor to gateway', 'queue': 'Waiting at the gateway', 'endorse': 'Endorsement (chaincode runs on the peer)',
         'submit': 'Sending to the orderer', 'orderer': 'Orderer: cutting and writing the block',
         'delivery': 'Block delivery and checks at the peer', 'peer': 'Peer: committing the block to disk',
         'notify': 'Commit notification (gateway and controller)',
         'commit_wait': 'Orderer, delivery and commit (container logs missing)', 'ordering_commit': 'Ordering and commit (container logs missing)'}
stages = [c for c in ['http', 'queue', 'endorse', 'submit', 'orderer', 'delivery', 'peer', 'notify', 'commit_wait', 'ordering_commit'] if c in st.columns]
complete = st[stages].notna().all(axis=1) & valid.controller_received_ms.notna()
normal = st[complete & ~valid.in_stall]
bd = pd.DataFrame({'part of the flow': [NAMES[c] for c in stages], 'average (ms)': normal[stages].mean().values,
                   'median (ms)': normal[stages].median().values, '95th percentile (ms)': normal[stages].quantile(.95).values})
bd['share (%)'] = 100 * bd['average (ms)'].clip(lower=0) / max(bd['average (ms)'].clip(lower=0).sum(), 1e-9)
bd.round(1).to_csv(T('delay_breakdown.csv'), index=False)

# =============================================================== 4. age of information (AoI)
upd = rd.drop_duplicates('period')[['period', 'source_ms', 'controller_received_ms']].dropna().sort_values('controller_received_ms')
rr = upd.controller_received_ms.values.astype(float); gg = upd.source_ms.values.astype(float); cmg = np.maximum.accumulate(gg)


def age_at(t):
    t = np.asarray(t, float); idx = np.searchsorted(rr, t, side='right') - 1
    out = np.full(t.shape, np.nan); ok = idx >= 0; out[ok] = t[ok] - cmg[idx[ok]]
    return out


def in_stall_time(t):
    m_ = np.zeros(np.shape(t), bool)
    for e in episodes:
        m_ |= (t >= e['start']) & (t <= e['end'] + (period_ms or 0))
    return m_


grid = np.arange(rr[0], rr[-1], 10.0); ag = age_at(grid); gs = in_stall_time(grid)
delay = (upd.controller_received_ms - upd.source_ms).values
upd_stall = upd.period.map(valid.set_index('period').in_stall).fillna(False).astype(bool).values


def stats(ages, delays):
    return {'average AoI (ms)': np.nanmean(ages), 'peak AoI (ms)': np.nanmax(ages),
            'average update delay (ms)': np.mean(delays), '95th percentile update delay (ms)': np.percentile(delays, 95)}


aoi_tab = {'all periods': stats(ag, delay)}
if gs.any() and (~gs).any():
    aoi_tab['stall periods held back'] = stats(ag[~gs], delay[~upd_stall])
gtp = gt.set_index('period') if len(gt) and 'sent_ms' in gt else None


def gen_ms(per):
    if gtp is not None and per in gtp.index: return float(gtp.loc[per, 'sent_ms'])
    return float(src[per]) if per in src.index else np.nan


w_s, w_n = a.aoi_start, a.aoi_periods
if np.isnan(gen_ms(w_s)):
    w_s = int(upd.period.min()); print(f'period {a.aoi_start} not found; the AoI close-up starts at period {w_s}')
t_a = gen_ms(w_s); t_b = gen_ms(w_s + w_n)
if np.isnan(t_b): t_b = t_a + w_n * (period_ms or 1000.0)
wt = np.arange(t_a, t_b, 1.0); wa = age_at(wt)
win_stall = bool(in_stall_time(wt).any())
w_delays = [(r_ - g_) for r_, g_ in zip(rr, gg) if t_a <= g_ < t_b]
close_key = f'close-up: periods {w_s}-{w_s + w_n - 1}'
aoi_tab[close_key] = {'average AoI (ms)': np.nanmean(wa), 'peak AoI (ms)': np.nanmax(wa),
                      'average update delay (ms)': np.mean(w_delays) if w_delays else np.nan,
                      '95th percentile update delay (ms)': np.nan}
if win_stall:
    print(f'NOTE: the AoI close-up (periods {w_s}-{w_s + w_n - 1}) overlaps a stall; choose another start with --aoi-start')
aoi_df = pd.DataFrame(aoi_tab).round(1); aoi_df.to_csv(T('aoi_stats.csv'), index_label='metric')

fig, ax = plt.subplots(figsize=(11, 4.8))
ax.plot((wt - t_a) / 1000, wa, color='tab:blue', lw=1.6, label='age of the freshest update known at the controller')
for k in range(w_n + 1):
    gk = gen_ms(w_s + k)
    if np.isnan(gk) or gk > t_b: continue
    ax.axvline((gk - t_a) / 1000, color='grey', ls=':', lw=0.8)
    ax.text((gk - t_a) / 1000, 1.02, f'period {w_s + k}\nsensed', transform=ax.get_xaxis_transform(), ha='center', va='bottom', fontsize=8)
for r_, g_ in zip(rr, gg):
    if t_a <= r_ < t_b:
        before, after = age_at([r_ - 0.5])[0], age_at([r_ + 0.5])[0]
        ax.plot((r_ - t_a) / 1000, after, 'o', color='tab:green'); ax.plot((r_ - t_a) / 1000, before, 'v', color='tab:red')
        ax.annotate(f'delay {after:.0f} ms', ((r_ - t_a) / 1000, after), textcoords='offset points', xytext=(6, -14), fontsize=8, color='tab:green')
        if not np.isnan(before):
            ax.annotate(f'peak {before:.0f} ms', ((r_ - t_a) / 1000, before), textcoords='offset points', xytext=(-6, 6), fontsize=8, color='tab:red', ha='right')
ax.plot([], [], 'o', color='tab:green', label='update arrives (age drops to its delay)'); ax.plot([], [], 'v', color='tab:red', label='age just before the next arrival')
ax.set(xlabel=f'seconds since period {w_s} was sensed', ylabel='age of information (ms)', ylim=(0, float(np.nanmax(wa)) * 1.15))
ax.set_title(f'Age of information at the controller, periods {w_s} to {w_s + w_n - 1}   (average {np.nanmean(wa):.0f} ms, peak {np.nanmax(wa):.0f} ms)'
             + ('   [window contains a stall]' if win_stall else ''), pad=34, fontsize=11)
ax.legend(fontsize=8, loc='upper center', bbox_to_anchor=(0.5, -0.17), ncol=3, frameon=False); save(fig, 'aoi_window.png')

# =============================================================== 5. delay breakdown figure
FIG_HIDE = {'queue', 'notify'}                      # tiny parts left out of the graph (they stay in the report table)
shown = [c for c in stages if c not in FIG_HIDE]
COL = plt.get_cmap('tab10')
fig, ax = plt.subplots(figsize=(11, 3.4))
vals = normal[shown].mean(); left = 0.0; tot = max(float(vals.clip(lower=0).sum()), 1.0)
for j, c in enumerate(shown):
    v = max(float(vals[c]), 0.0)
    ax.barh(0, v, left=left, color=COL(j), edgecolor='white', lw=0.5, label=f'{NAMES[c]}: {v:.0f} ms')
    if v > 0.045 * tot: ax.text(left + v / 2, 0, f'{v:.0f}', ha='center', va='center', fontsize=10, color='white')
    left += v
ax.text(left + 0.01 * tot, 0, f'{left:.0f} ms', va='center', fontsize=11)
ax.set_xlim(0, tot * 1.15); ax.set_yticks([])
ax.set_xlabel('ms (numbers inside the bar: ms per part)')
ax.set_title('Where the delay of an update comes from (average per part of the flow)', fontsize=11)
ax.legend(fontsize=8, loc='upper center', bbox_to_anchor=(0.5, -0.3), ncol=2, frameon=False); save(fig, 'delay_breakdown.png')

# =============================================================== 6. delay over time
fig, ax = plt.subplots(figsize=(11, 4))
ax.plot(upd.period, delay, lw=0.7, color='tab:blue')
for e in episodes:
    ps = valid[(valid.received_ms >= e['start']) & (valid.received_ms <= e['end'])].period
    if len(ps): ax.axvspan(ps.min() - 0.5, ps.max() + 0.5, color='orange', alpha=0.3, lw=0)
ax.axhline(np.mean(delay[~upd_stall]) if (~upd_stall).any() else np.mean(delay), color='k', ls='--', lw=0.8, label='average, stalls held back')
ax.set(xlabel='period', ylabel='delay of the update (ms)', title='How long each update took to reach the controller (orange = stall)')
ax.legend(fontsize=8); save(fig, 'delay_over_time.png')

# =============================================================== 7. resources
def nice(name):
    if name == 'gateway': return 'Gateway (Node.js)'
    if name == 'controller': return 'Controller (Node.js)'
    if name.startswith('dev-peer0.org1'): return 'Chaincode container (Org1, endorsement)'
    if name.startswith('dev-peer0.org2'): return 'Chaincode container (Org2, idle)'
    if name.startswith('peer0.org1'): return 'Endorsing peer (Org1)'
    if name.startswith('peer0.org2'): return 'Committing peer (Org2)'
    if name.startswith('orderer'): return 'Orderer'
    return name


ORDER = ['Gateway (Node.js)', 'Controller (Node.js)', 'Endorsing peer (Org1)', 'Chaincode container (Org1, endorsement)', 'Orderer',
         'Committing peer (Org2)', 'Chaincode container (Org2, idle)']
res_tab = None
if os.path.exists(P('resource_samples.csv')):
    rs = pd.read_csv(P('resource_samples.csv'))
    UNIT = {'B': 1 / 2**20, 'KiB': 1 / 1024, 'kB': 1 / 1024, 'MiB': 1, 'MB': 1, 'GiB': 1024, 'GB': 1024}
    def mib(s):
        m_ = re.match(r'\s*([\d.]+)\s*([A-Za-z]+)', str(s).split('/')[0])
        return float(m_.group(1)) * UNIT.get(m_.group(2), 1) if m_ else np.nan
    rs['mem_mib'] = rs['memory_usage'].map(mib); rs['component'] = rs.container.map(nice)
    lo, hi = bm.received_ms.min(), bm.committed_ms.max()
    rs = rs[(rs.timestamp_ms >= lo) & (rs.timestamp_ms <= hi)].copy()
    if len(rs):
        rs['t_s'] = (rs.timestamp_ms - lo) / 1000
        res_tab = rs.groupby('component').agg(cpu_mean_pct=('cpu_percent', 'mean'), cpu_peak_pct=('cpu_percent', 'max'),
                                              mem_mean_mib=('mem_mib', 'mean'), mem_peak_mib=('mem_mib', 'max')).round(1)
        res_tab = res_tab.reindex([c for c in ORDER if c in res_tab.index] + [c for c in res_tab.index if c not in ORDER])
        res_tab.to_csv(T('resource_summary.csv'), index_label='component')
        fig, axr = plt.subplots(2, 1, figsize=(10, 6.5), sharex=True)
        for name in res_tab.index:
            grp = rs[rs.component == name]
            axr[0].plot(grp.t_s, grp.cpu_percent, label=name, lw=1.2); axr[1].plot(grp.t_s, grp.mem_mib, lw=1.2)
        axr[0].set_ylabel('CPU (% of one core)'); axr[1].set_ylabel('memory (MiB)'); axr[1].set_xlabel('seconds into the run')
        axr[0].set_title('Resource use of each component'); fig.legend(*axr[0].get_legend_handles_labels(), loc='lower center', ncol=3, fontsize=8, frameon=False)
        fig.tight_layout(rect=(0, 0.08, 1, 1)); fig.savefig(os.path.join(FIG, 'resources.png'), dpi=150); plt.close(fig)

# =============================================================== 8. sensors: reliability, confidence, consensus
full = np.arange(int(rd.period.min()), int(rd.period.max()) + 1)
R = rd.pivot(index='period', columns='sensor_id', values='reliability_score').sort_index().reindex(full)
V = rd.pivot(index='period', columns='sensor_id', values='value').sort_index().reindex(full)
per = rd.drop_duplicates('period').set_index('period').sort_index().reindex(full)
C, cons = per.confidence_score, per.consensus_estimate
is_time = 'recorded_time' in gt.columns
if is_time:
    tmap = pd.to_datetime(gt.set_index('period').recorded_time, utc=True)
    x = pd.DatetimeIndex(tmap.reindex(full).values)
else:
    x = full


def fmt(ax):
    if is_time:
        loc = mdates.AutoDateLocator(); ax.xaxis.set_major_locator(loc)
        ax.xaxis.set_major_formatter(mdates.ConciseDateFormatter(loc))


ts = R.copy(); ts.insert(0, 'confidence', C); ts.insert(0, 'consensus_estimate', cons); ts.insert(0, 'time', x)
ts.to_csv(T('timeseries.csv'))
stat = {}
for s in R.columns:
    r = R[s].dropna()
    stat[s] = {'mean': r.mean(), 'min': r.min(), 'share below 0.5': (r < .5).mean(), 'final': r.iloc[-1]}
rel_tab = pd.DataFrame(stat).T.round(3); rel_tab.to_csv(T('reliability_stats.csv'), index_label='sensor')
c_ = C.dropna()

n = len(R.columns); cols = 3; rws = int(np.ceil(n / cols))
fig, axs = plt.subplots(rws, cols, figsize=(14, 2.4 * rws), sharex=True, sharey=True)
for ax, s in zip(axs.ravel(), R.columns):
    ax.plot(x, R[s], lw=0.6, color='red' if s == faulty else 'tab:blue'); ax.set_ylim(0, 1.05)
    ax.set_title(f'{s}{" (faulty)" if s == faulty else ""}   mean {R[s].mean():.2f}', fontsize=9); fmt(ax); ax.tick_params(labelsize=7)
for ax in axs.ravel()[n:]: ax.axis('off')
fig.supylabel('reliability'); save(fig, 'reliability_by_sensor.png')

cmap = plt.get_cmap('tab20'); fig, ax = plt.subplots(figsize=(13, 5))
for i, s in enumerate(R.columns):
    ax.plot(x, R[s], lw=2.2 if s == faulty else 0.7, color='red' if s == faulty else cmap(i), ls='-' if i % 2 == 0 else '--',
            label=f'{s} (faulty)' if s == faulty else s)
ax.set(ylabel='reliability', ylim=(0, 1.05), title='Sensor reliability over time'); fmt(ax)
ax.legend(ncol=6, fontsize=7, loc='lower center'); save(fig, 'reliability_overview.png')

fig, axs = plt.subplots(2, 1, figsize=(13, 6), sharex=True)
axs[0].plot(x, C, lw=0.4, color='grey', alpha=.6, label='confidence')
axs[0].plot(x, C.rolling(a.window, min_periods=1).mean(), 'k', lw=1.2, label=f'rolling mean ({a.window} periods)')
axs[0].set(ylabel='consensus confidence', ylim=(0, 1.05), title='Consensus confidence'); axs[0].legend(fontsize=8, loc='lower right')
axs[1].plot(x, R.mean(axis=1), color='tab:green', lw=0.8); axs[1].set(ylabel='mean sensor reliability', ylim=(0, 1.05))
for ax in axs: fmt(ax)
save(fig, 'confidence_consensus.png')

fig, ax = plt.subplots(figsize=(13, 5))
for s in V.columns:
    ax.plot(x, V[s], lw=1.4 if s == faulty else 0.5, color='red' if s == faulty else 'lightgrey', zorder=1,
            label=f'{s} (faulty)' if s == faulty else None)
ax.plot(x, cons, color='k', lw=0.4, alpha=0.4, zorder=2)
sc_ = ax.scatter(x, cons, c=C, cmap='RdYlGn', vmin=0.0, vmax=1.0, s=9, zorder=3)
fig.colorbar(sc_, ax=ax, label='consensus confidence')
ax.plot([], [], color='lightgrey', label='individual sensors'); ax.plot([], [], 'o', color='tab:green', label='consensus (colour = confidence)')
ax.set(ylabel='temperature (°C)', title='Sensor readings and weighted-median consensus'); fmt(ax); ax.legend(fontsize=8, loc='upper right'); save(fig, 'readings_consensus.png')


# =============================================================== 9. plain-language report
def md(df, index=True, dec=1):
    def f_(v):
        if isinstance(v, (float, np.floating)):
            return '-' if np.isnan(v) else f'{v:,.{dec}f}'
        return str(v)
    d = df.reset_index() if index else df
    head = '| ' + ' | '.join(map(str, d.columns)) + ' |\n|' + '---|' * len(d.columns) + '\n'
    return head + '\n'.join('| ' + ' | '.join(f_(v) for v in r) + ' |' for r in d.itertuples(index=False)) + '\n'


setup = [f"scenario: {sc_file.get('scenario_name', 'unknown')}",
         f"time between readings: {period_ms / 1000:g} s" if period_ms else 'time between readings: unknown',
         f"alpha (reliability memory): {cfg.get('alpha', '?')}", f"h (confidence kernel width): {cfg.get('h', '?')}",
         f'sensors: {len(R.columns)}']
if faulty: setup.append(f"faulty sensor: {faulty} ({sc.get('type')})")
if notes: setup.append(f'notes: {notes}')
L = [f'# Run report: {os.path.basename(os.path.normpath(a.run))}\n', '## Setup\n', '\n'.join('- ' + s for s in setup) + '\n', '## What happened\n']
L.append(f"- batches of readings sent: {len(bm)}\n- committed: **{len(valid)}**\n"
         f"- dropped by the gateway (a newer batch was waiting): {len(dropped)}\n- lost to MVCC conflicts: {len(conflicts)}\n"
         f"- failed before commit: {int(bm.error.notna().sum())}\n"
         f"- stall episodes: **{len(episodes)}** ({int(valid.in_stall.sum())} batches took more than {stall_thr:.0f} ms in total; "
         f"typical total {med_t:.0f} ms). They are held back from the typical numbers below.\n")
L += ['## Age of information (AoI)\n',
      "AoI is how old the freshest information at the controller is. It drops to the update's delay when an update arrives and grows until "
      'the next one. With one update per period, the average AoI cannot be lower than about half a period plus the typical delay.\n',
      md(aoi_df.rename_axis('metric')), f'The close-up of periods {w_s} to {w_s + w_n - 1} is `figures/aoi_window.png`.\n',
      '## Where the delay comes from (average, stall periods held back)\n', md(bd.round(1), index=False)]
if not detailed:
    L.append('_The orderer, delivery and peer-commit times are one block because the container logs could not be read. Run this script before '
             'resetting the network (and with Docker running) to get the detailed split._\n')
L.append('## Stalls\n'); L.append(md(ep_df, index=False) if len(ep_df) else 'No stalls detected.\n')
L += ['## Sensor reliability and consensus\n', md(rel_tab.rename_axis('sensor'), dec=3),
      f'Consensus confidence: mean {c_.mean():.3f}, lowest {c_.min():.3f}, 5th percentile {c_.quantile(.05):.3f}.\n']
if res_tab is not None:
    L += ['## Resource use during the run\n', md(res_tab.rename_axis('component').rename(columns={
        'cpu_mean_pct': 'CPU mean (%)', 'cpu_peak_pct': 'CPU peak (%)', 'mem_mean_mib': 'memory mean (MiB)', 'mem_peak_mib': 'memory peak (MiB)'}))]
L.append('## Files\n')
L.append('- `figures/aoi_window.png`, `delay_breakdown.png`, `delay_over_time.png`: timing results\n'
         '- `figures/reliability_by_sensor.png`, `reliability_overview.png`, `confidence_consensus.png`, `readings_consensus.png`: algorithm results\n'
         '- `figures/resources.png`: CPU and memory of every component\n'
         '- `tables/`: the numbers above as CSV, plus `timeseries.csv` (consensus, confidence and every sensor\'s reliability per period)\n')
open(os.path.join(OUT, 'report.md'), 'w').write('\n'.join(L))

print(aoi_df.round(0).to_string()); print(); print(bd.round(1).to_string(index=False))
print(f'\n{len(episodes)} stall episode(s). Report: {os.path.join(OUT, "report.md")}')
