# Decentralized Real-Time Reliable Monitoring — Experiment Guide

This document describes the complete Hyperledger Fabric proof-of-concept
experiment for the paper *Decentralized Real-Time Reliable Monitoring in a
Trustless Environment*: the system, the dataset and how it is filtered, how
the per-sensor sigma values are calculated, the algorithm parameters, the
exact steps to run a new experiment, the outputs and figures produced, and
the limitations that must be stated when reporting the results.

Repository: https://github.com/Armandavarii/sensor-reliability-experiment

\---

## 1\. Purpose and scope

The Fabric experiment is a **limited-environment proof of concept**. Its job
is to show that the reliability algorithm can run inside chaincode on a real
permissioned blockchain network and to measure the systems quantities that
only a running network can provide:

* end-to-end delay of one monitoring period (endorsement, ordering, commit);
* age of information (AoI) of the committed consensus at the controller;
* CPU and memory consumption of every component;
* reliability, consensus and confidence behaviour on real sensor data.

The algorithm itself (detection delay, false alarms, fault-magnitude sweeps,
parameter sensitivity) is evaluated separately in offline Python, where many
scenarios can be run quickly. The Fabric run is not a throughput benchmark:
by construction there is exactly one transaction per monitoring period.

## 2\. System architecture

```
sensor\_simulator.py -> gateway/app.js -> peer0.org1 (endorsement) -> orderer
                                                              -> peers
                                                                 -> controller/listener.js (Org2 peer)
```

* **Hyperledger Fabric 2.5 test network**: two organisations (Org1, Org2),
one peer each, one Raft orderer, channel `mychannel`.
* **Chaincode** (`chaincode/sensor.go`, Go): implements the reliability
algorithm. For each period it computes the reliability-weighted median
consensus, each sensor's residual from the consensus, a two-sided normal
p-value, the exponentially smoothed reliability update, and a
Gaussian-weighted consensus confidence score. It stores
`sensor:<sensor\_id>` and `consensus:<period\_number>` state and emits a
`BatchProcessed` event.
* **Endorsement policy** `OR('Org1MSP.peer')`: only Org1 endorses. Org2
validates and commits blocks and hosts the controller listener. This is a
deliberate simplification and a limitation for any strong
"trustless/decentralised" claim (see Section 9).
* **Gateway** (`gateway/app.js`, Node.js): receives one already-batched
monitoring period over HTTP (port 8080), submits exactly one
`ProcessBatch` transaction, waits for commit, and records client-side
timings in `metrics.csv` and full results in `batch\_results.jsonl`.
While a batch is in flight, only the newest waiting batch is kept; older
waiting batches are dropped as stale (`DROPPED\_STALE`) unless
`DROP\_STALE=0` is set. `PIPELINE=1` disables waiting for commits and is
not used for reported runs (MVCC conflicts are expected in that mode).
* **Controller** (`controller/listener.js`, Node.js): listens to the Org2
peer for committed `BatchProcessed` events and records commit times in
`commits.csv`. This is the observation point for AoI.
* **Simulator** (`sensor\_simulator.py`, Python): replays the prepared
dataset, one row per monitoring period, stamping all readings of a period
with the real send time. It can inject faults (outlier, bias, noise) into
one sensor. It writes `ground\_truth.csv`, `scenario\_used.json` and a copy
of `run\_config.json` into the run directory.
* **Evaluation** (`evaluation/plot\_results.py`): turns one run directory
into figures, tables and a plain-language `report.md`.
`evaluation/sample\_resources.sh` samples CPU/memory of the Fabric
containers and the gateway/controller processes during a run.

Block cutting: `MaxMessageCount` is 1 in the test-network configuration, so
each transaction forms its own block and `BatchTimeout` does not apply.

## 3\. Dataset

### 3.1 Source

Intel Berkeley Lab deployment: 54 motes in one laboratory, temperature
readings every 31 seconds, a common epoch counter (the same epoch is the
same sampling round for every mote), and published x/y coordinates.
Official source: https://db.csail.mit.edu/labdata/labdata.html
(`data.txt.gz` and `mote\_locs.txt`). The raw download is not committed to
the repository; the prepared dataset is.

### 3.2 Why this dataset

The algorithm assumes nearby sensors measuring roughly the same temperature,
so that deviation from the group consensus is meaningful. Intel Lab is one
of the few public datasets with many synchronised, co-located temperature
sensors and known positions. The raw data are **not fault-free**: they
contain missing readings, spikes and natural faults. The prepared dataset
is therefore a quality-screened, nominally healthy baseline with faults
injected on top — it must not be described as certified fault-free ground
truth.

### 3.3 Filtering and selection procedure

Implemented in `prepare\_intel\_lab.py`. Exact command used for the final
dataset:

```bash
python prepare\_intel\_lab.py \\
  --data data/intel\_lab/data.txt.gz \\
  --locs data/intel\_lab/mote\_locs.txt \\
  --start 2004-02-28 --days 7 --search-total-days 35 \\
  --sensors 10 --max-radius 10 --kappa 5 \\
  --baseline-rows 957 --max-row-spread 5 \\
  --outdir data/intel\_lab\_prepared\_final
```

Steps performed by the script:

1. **Load and clean.** Readings from 28 Feb 2004 onward; keep temperatures
in a plausible indoor range (10–35 °C); collapse duplicate
epoch/mote readings by their median; pivot to one row per epoch and one
column per mote.
2. **Slide the window.** A 7-day window is moved through the first 35 days
in one-day steps.
3. **Candidate motes.** In each window, a mote is a candidate if it reports
in at least 25% of epochs and its robust residual scale against the
all-mote median is at most 2.5 °C (it is not wildly inconsistent with
the lab as a whole).
4. **Compact clusters.** For every possible centre mote, take its 10
nearest candidate motes; reject the cluster if its radius exceeds 10 m.
5. **Rank by usable epochs.** Clusters/windows are ranked first by the
number of *usable* epochs — epochs where all 10 motes reported **and**
the spread (max − min temperature across the 10 motes) is at most
5 °C — then by complete epochs, then by smaller radius. Ranking by
usable rather than merely complete epochs prevents selecting a window
full of natural spikes.
6. **Quality screen.** Epochs with spread above 5 °C are dropped. These
are epochs where at least one mote is almost certainly spiking or
faulty; keeping them would contaminate both sigma estimation and the
"normal" scenario.

### 3.4 Selected dataset (final)

* Window: 7 days starting 2004-03-03 21:05:28, 19,509 epochs.
* Sensors: motes 20–29 (MOTE20…MOTE29), centred on MOTE23, cluster radius
8.9 m.
* Complete epochs (all 10 motes reporting): 1,398.
* After the spread ≤ 5 °C screen: **957 epochs**. These 957 rows are the
dataset (`data/intel\_lab\_prepared\_final/intel\_lab\_wide.csv`), used as one
part — there is no baseline/evaluation split.
* The selected rows are **not consecutive epochs**: the median gap between
successive selected rows is 6 epochs (≈186 s of original time) and only
about 15% are adjacent epochs. In the experiment, successive selected
rows are treated as successive monitoring periods. This is acceptable
for per-period reliability dynamics but must not be reported as
consecutive 31-second sampling.
* Replay: one selected row per **1 second** monitoring period
(`period\_seconds: 1.0`), a 31× speed-up relative to the original epoch,
before accounting for the gaps between selected rows. A full run is
957 periods, about 16 minutes.

## 4\. Sigma calculation

Sensor values are **not calibrated**. A sensor that naturally sits above
its neighbours, or varies more because of its position or characteristics,
keeps that behaviour in its readings; instead, it receives a larger sigma.
Sigma is a per-sensor characterisation parameter, estimated once from the
whole selected window before any fault injection, so injected faults never
leak into sigma.

For each of the 957 epochs `t`, compute the ordinary median temperature
across the 10 sensors, `m(t)`. For sensor `i` the residual is

```
r\_i(t) = x\_i(t) - m(t)
```

Then:

1. **Robust scale** (median absolute deviation, converted to an equivalent
standard deviation for normal data):

```
   s\_robust\_i = median|r\_i(t)| / 0.6745
   ```

2. **Winsorised RMS**: residuals are clipped to `±3 \* s\_robust\_i` so that
really large offsets — isolated natural spikes or problems — cannot
dominate the estimate, and the RMS of the clipped residuals is taken:

```
   s\_wins\_i = sqrt(mean(clip(r\_i, -3\*s\_robust\_i, +3\*s\_robust\_i)^2))
   ```

3. **Sigma**:

```
   sigma\_i = max(kappa \* s\_wins\_i, 0.15 °C),   kappa = 5
   ```

Why kappa: in the chaincode, `z\_i = |x\_i - consensus| / sigma\_i` and the
p-value is `p\_i = 2(1 - Φ(z\_i))`, with reliability updated as
`R\_i ← alpha R\_i + (1 - alpha) p\_i`. If sigma equalled the true residual
RMS and residuals were exactly normal, p-values would be uniform on
\[0, 1] with mean 0.5, so healthy reliability would settle near 0.5 and a
detection threshold such as `R < 0.5` would be meaningless. Multiplying by
kappa = 5 makes ordinary residuals produce high p-values; under the
idealised normal model the expected healthy reliability is approximately
`(2/π) arctan(kappa)` ≈ 0.87 for kappa = 5. This value was chosen
deliberately: the dataset's natural variation requires relatively large
sigmas if healthy sensors are to keep high, stable reliability in normal
conditions (offline normal-run mean reliability 0.81–0.90 across the ten
sensors, with only about 1.2% of sensor-periods below 0.5). Larger kappa gives
healthier-looking reliability but less sensitivity to small biases;
smaller kappa does the opposite. Kappa is therefore a
sensitivity/false-alarm trade-off parameter.

Why winsorised rather than plain RMS: plain residual RMS lets a few spikes
inflate sigma severely. On this dataset, plain RMS at kappa = 5 would give
MOTE22 sigma = 2.18 °C, versus 0.915 °C winsorised. Conversely, sensors
with genuinely larger natural variation still receive larger sigmas:
MOTE29 (sigma 3.188 °C) and MOTE26 (3.310 °C) drift naturally in this
window and are characterised accordingly, instead of false-alarming.

**Small-fault limitation.** The price of large sigmas is sensitivity.
Detection depends on fault size relative to sigma_i, through
`z_i = |residual_i| / sigma_i`. A bias or slow drift that remains small
compared with sigma_i produces only a modest z-score, a moderate p-value,
and a reliability equilibrium that may stay above the 0.5 threshold, so
very small drifts are not reliably detected. For example, on MOTE27
(sigma = 1.607 °C), a linear drift reaching only +1 °C by the end of the
run does not cross R < 0.5 offline (final R ≈ 0.54), whereas a drift
reaching +2 °C crosses after about 308 periods and +3 °C after about 164
periods. The paper must state this limitation explicitly. Faults are
therefore injected into MOTE27 — a relatively small-sigma sensor whose
normal reliability is stable — rather than into a large-sigma sensor,
where the same absolute fault would be an even smaller fraction of sigma.

Final sigmas (also in `data/intel\_lab\_prepared\_final/sigma\_table.csv` and
`run\_config.json`; the two must always match):

|Sensor|Median offset (°C)|Winsorised RMS (°C)|Sigma (°C)|
|-|-|-|-|
|MOTE23|0.451|0.634|3.170|
|MOTE27|0.162|0.321|1.607|
|MOTE22|−0.059|0.183|0.915|
|MOTE21|0.333|0.589|2.944|
|MOTE25|0.020|0.371|1.853|
|MOTE29|−0.176|0.638|3.188|
|MOTE26|−0.289|0.662|3.310|
|MOTE24|0.064|0.244|1.222|
|MOTE28|−0.583|1.006|5.031|
|MOTE20|−0.250|0.557|2.786|

## 5\. Algorithm and run parameters

From `run\_config.json`:

* `alpha = 0.9` — reliability smoothing. One period can reduce reliability
by at most 0.1, so reliability is a persistent-fault detector;
intermittent outliers are better detected from the instantaneous
p-value/residual.
* `h = 0.5` — Gaussian width in the consensus confidence score.
* `period\_seconds = 1.0`, `first\_period = 1`, rows 0–956 (all 957).
* `seed = 42` — fault-injection randomness (noise scenario).
* Scenarios (fault target MOTE27, a relatively small-sigma sensor with
  stable normal reliability; see the small-fault limitation in Section 4):

  * `normal`: no fault;
  * `outlier`: +3.0 °C every 20 periods from period 300;
  * `bias`: +2.0 °C from period 300;
  * `noise`: added Gaussian noise, std 1.0 °C, from period 300.

## 6\. Exact steps to run a new experiment

Prerequisites: WSL Ubuntu with Docker, the Fabric samples tree at
`\~/fabric-test/fabric-samples`, this project at
`\~/fabric-test/fabric-samples/sensor-reliability-experiment`, Node.js
dependencies installed in `gateway/` and `controller/` (`npm install`),
and the Python virtual environment (`.venv`) with `requirements.txt`
installed. Run everything inside WSL so all timestamps come from one clock.

### Step 0 — (only if regenerating the dataset)

Download `data.txt.gz` and `mote\_locs.txt` from
https://db.csail.mit.edu/labdata/labdata.html into `data/intel\_lab/`, run
the command in Section 3.3, and copy the resulting sigmas from
`sigma\_table.csv` into `run\_config.json`. Verify the two match before
running.

### Step 1 — Fresh network and chaincode (terminal 1)

A fresh ledger is required for every reported run, so that sensor
registrations, reliability state (initialised to 1.0) and period numbers
start clean:

```bash
cd \~/fabric-test/fabric-samples/test-network
./network.sh down
./network.sh up createChannel
./network.sh deployCC -ccn sensor \\
  -ccp ../sensor-reliability-experiment/chaincode \\
  -ccl go -ccep "OR('Org1MSP.peer')"
docker ps --format '{{.Names}}'
```

Expect five containers: `peer0.org1.example.com`, `peer0.org2.example.com`,
`orderer.example.com`, and two `dev-peer0...-sensor\_1.0-...` chaincode
containers. Do not continue if deployment reported an error.

### Step 2 — Smoke test (recommended before a long run)

From the project root, three terminals:

```bash
# Terminal A: controller (start first)
OUT\_DIR=$PWD/runs/intel\_smoke\_01 node controller/listener.js

# Terminal B: gateway
OUT\_DIR=$PWD/runs/intel\_smoke\_01 node gateway/app.js

# Terminal C: setup + 20 periods
source .venv/bin/activate
python sensor\_simulator.py setup --config run\_config.json --url http://localhost:8080
python sensor\_simulator.py run --config run\_config.json \\
  --url http://localhost:8080 --scenario normal \\
  --out runs/intel\_smoke\_01 --periods 20
```

Setup must return eleven `201` responses (1 config + 10 MOTE sensors with
the sigmas from Section 4). Then verify validity:

```bash
python3 - <<'EOF'
import pandas as pd
m = pd.read\_csv('runs/intel\_smoke\_01/metrics.csv')
print(m\['status\_code'].value\_counts().to\_dict())
print('valid:', int(m\['valid'].sum()), '/', len(m))
print(m\[\['endorsement\_ms','ordering\_commit\_ms']].describe().round(1).to\_string())
EOF
```

Expect 20/20 `VALID`. Stop controller and gateway with Ctrl-C. Note: the
smoke test writes state to the ledger, so repeat Step 1 (fresh network)
before the reported run.

### Step 3 — Full run

Repeat Step 1, then from the project root (use a new run directory name for
every run; gateway and controller refuse to reuse a directory that already
contains their output):

```bash
# Terminal A: controller
OUT\_DIR=$PWD/runs/intel\_normal\_01 node controller/listener.js

# Terminal B: gateway
OUT\_DIR=$PWD/runs/intel\_normal\_01 node gateway/app.js

# Terminal D: resource sampling (stop with Ctrl-C after the run)
./evaluation/sample\_resources.sh runs/intel\_normal\_01 2

# Terminal C: setup + full replay (957 periods, \~16 minutes)
source .venv/bin/activate
python sensor\_simulator.py setup --config run\_config.json --url http://localhost:8080
python sensor\_simulator.py run --config run\_config.json \\
  --url http://localhost:8080 --scenario normal \\
  --out runs/intel\_normal\_01
```

For a fault scenario, repeat from Step 1 with a fresh network and a new
run directory, changing only `--scenario` (e.g. `bias`, `outlier`,
`noise`). Never run two scenarios on the same ledger.

Also record with each run: machine specifications (CPU, RAM, WSL/Docker
versions), Fabric version, and the orderer parameters from
`../configtx/configtx.yaml` (`BatchTimeout`, `BatchSize`). A free-text
`notes.txt` placed in the run directory is copied into the report.

### Step 4 — Generate figures and report

Run this **before** resetting the network: `plot\_results.py` copies the
container logs into the run directory for the detailed
orderer/delivery/peer-commit delay split.

```bash
python evaluation/plot\_results.py --run runs/intel\_normal\_01
ls runs/intel\_normal\_01/results/figures
```

### Step 5 — Save the run

The `.gitignore` excludes `runs/\*` except `runs/run\_newRes/`. To commit a
new reported run, add an exception for it in `.gitignore`
(`!runs/intel\_normal\_01/` and `!runs/intel\_normal\_01/\*\*`) or force-add
its `results/` directory, then commit and push. Keep the raw run files
(metrics, commits, batch results, ground truth, resource samples) with the
figures so every figure can be regenerated.

## 7\. Outputs

Raw files in `runs/<name>/`:

* `metrics.csv` — per-period gateway timings (endorsement, submit, commit
status), validity, block number, dropped-stale markers.
* `commits.csv` — controller-side commit observations (AoI source).
* `batch\_results.jsonl` — full chaincode result per period (readings,
reliabilities, consensus, confidence).
* `ground\_truth.csv` — sent periods, reference median, fault flags.
* `resource\_samples.csv` — CPU/memory samples (if the sampler ran).
* `run\_config.json`, `scenario\_used.json` — exact configuration used.

Generated in `runs/<name>/results/` by `plot\_results.py`:

* `report.md` — plain-language summary with tables; start here.
* `figures/aoi\_window.png` — AoI over a few periods (default: 4 periods
from period 100).
* `figures/delay\_breakdown.png` — average time per part of the transaction
flow, stall periods held back.
* `figures/delay\_over\_time.png` — delay of every update, stalls shaded.
* `figures/reliability\_by\_sensor.png`, `reliability\_overview.png` —
reliability trajectories.
* `figures/confidence\_consensus.png`, `readings\_consensus.png` — consensus
and confidence behaviour.
* `figures/resources.png` — CPU and memory of gateway, controller, peers,
orderer and chaincode.
* `tables/` — `aoi\_stats.csv`, `delay\_breakdown.csv`,
`reliability\_stats.csv`, `resource\_summary.csv`, `timeseries.csv`.

A *stall* is a batch whose total delay (gateway receipt to commit status)
exceeds median + max(200 ms, 8 robust sigmas); batches less than 2 s apart
form one stall episode, and episode batches are held back from the
"typical" delay numbers. Report both typical and stall-inclusive figures,
with the stall rate — do not hide stalls.

## 8\. Troubleshooting

* **`python: command not found`** — activate the virtual environment
(`source .venv/bin/activate`) or use `python3`.
* **Gateway/controller exits saying the output file already exists** — use
a new `OUT\_DIR` run directory; never reuse one.
* **Setup returns 409** — sensors/config already registered on this
ledger; restart from Step 1 with a fresh network.
* **Period reuse / unexpected reliability values** — the ledger was not
reset; repeat Step 1. (`--first-period` exists for resuming, but
reported runs should start clean.)
* **Many `DROPPED\_STALE` rows** — commits are slower than the 1 s period,
so the gateway's newest-wins scheduler is dropping waiting batches.
Check for stalls (WSL2/Docker disk-flush latency is a known suspect);
consider a longer `period\_seconds` and report the drop rate.
* **No `resources.png`** — the resource sampler was not running, or was
started after the run; it must run concurrently (Step 3, terminal D).
* **Delay breakdown shows one block** — `plot\_results.py` was run after
the network was reset, so container logs were unavailable; rerun the
experiment or accept the coarser breakdown.

## 9\. Limitation

* Single endorsing organisation (`OR('Org1MSP.peer')`) and a single Raft
orderer: the prototype does not by itself demonstrate trustless
multi-party endorsement.
* One transaction per period by construction: delay/AoI results are for
this offered load, not a network capacity or throughput claim.
* The dataset is quality-screened real data, not certified fault-free
ground truth; screening (spread ≤ 5 °C, winsorised sigma) is part of the
method and is disclosed.
* Sigma is characterised offline over the same selected window that is
replayed; faults are injected only after sigma estimation. In a
deployment this corresponds to a characterisation/commissioning phase.
* Selected epochs are not consecutive, and replay at 1 s/period is a 31×
speed-up; results are per monitoring period, not per original 31 s
sample.
* Everything runs on one machine under WSL2/Docker; absolute delays and
resource numbers are environment-specific and should be reported with
the machine specifications.
* Features described in the paper draft but not implemented in the
prototype (off-chain provisional/validated store, per-sensor digital
signatures) 

