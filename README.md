# Decentralized real-time reliable monitoring: Fabric proof of concept

Prototype and experiment code for reliability-weighted sensor consensus on
Hyperledger Fabric: Go chaincode computes a weighted-median consensus,
per-sensor residuals, two-sided normal p-values and exponentially smoothed
reliability scores; a Node.js gateway batches readings into one transaction
per monitoring period and an Org2 peer listener records commits for
age-of-information and delay analysis.

## Dataset and sigma

The current dataset is derived from the Intel Berkeley Lab deployment
(54 motes, 31 s epochs): 10 nearby motes (20-29, within 8.9 m of MOTE23)
with synchronised complete epochs, prepared by `prepare_intel_lab.py` into
`data/intel_lab_prepared_final/`. Sensor values are **not calibrated**.
Each sigma_i is residual-based,
`sigma_i = 5 * winsorised RMS(reading_i - row median)` (kappa = 5) over the whole
957-epoch quality-screened window (see `sigma_table.csv`), with large
residuals winsorised so isolated natural spikes do not dominate and
naturally more variable sensors receive larger sigmas; faults are
injected only after sigma estimation. Kappa = 5 deliberately favours
stable high reliability under the dataset's natural variation over
sensitivity to very small faults: a bias or drift small compared with
sigma_i gives only a modest z-score and may not drive reliability below
0.5, which is a stated limitation of the method. Faults are therefore
injected into MOTE27, a relatively small-sigma sensor with stable normal
reliability. The chaincode then scores each period's residual against
that sigma.
Raw Intel Lab data contain natural spikes/faults and are not fault-free
ground truth, so preparation screens implausible values and epochs whose
sensor spread exceeds 5 C, and the paper treats the result as a nominally
healthy baseline with injected faults, not as certified fault-free data.
The raw download is not committed; fetch `data.txt.gz` and `mote_locs.txt`
from https://db.csail.mit.edu/labdata/labdata.html and rerun the script.

This is the smallest useful extension of the Fabric test network:

```
sensor_simulator.py -> gateway/app.js -> peer0.org1 (endorsement) -> orderer
                                                               -> peers
                                                                  -> controller/listener.js (Org2 peer)
```

The gateway collects HTTP readings for `BATCH_SECONDS` (default: 10), requests endorsement for one `ProcessBatch` transaction, submits it, then waits for commit. The controller is not a new Fabric component: it is an existing peer joined to the channel, here `peer0.org2.example.com`. It receives committed blocks like every peer.

## 1. Deploy the contract

Copy this project into your WSL Fabric samples directory (for example `~/fabric-samples/sensor-experiment`). From `test-network` while it is already running:

```bash
./network.sh deployCC -ccn sensor -ccp ../sensor-experiment/chaincode -ccl go -ccep "OR('Org1MSP.peer')"
```

The contract writes:

* `sensor:<sensor_id>`: `sensor_id`, `latest_reading`, `time_stamp`, `reliability_score`, `standard_deviation`, `last_participation_period`
* `consensus:<period_number>`: `consensus_estimate`, `time_stamp`, `period_number`

It also emits `BatchProcessed`; the controller listens for this event.

## 2. Start the gateway and controller

Run these from the copied project directory in WSL. They reuse the test-network crypto material and connection profile.

```bash
cd gateway && npm install && BATCH_SECONDS=10 node app.js
```

In another terminal:

```bash
cd controller && npm install && node listener.js
```

The gateway binds to port 8080. If the simulator runs in Windows rather than WSL, use `http://localhost:8080`; otherwise use the WSL address if localhost forwarding is unavailable.

Before replaying readings, initialize the run's fixed parameters and register every sensor with its pre-determined `sigma_i` value. These test-only endpoints are intentionally unauthenticated; restrict the gateway port in any non-test deployment.

```bash
curl -X POST localhost:8080/config -H 'content-type: application/json' -d '{"alpha":0.9,"h":1.0}'
curl -X POST localhost:8080/sensors -H 'content-type: application/json' -d '{"sensor_id":"s1","standard_deviation":0.2}'
```

Repeat the second request for each sensor. `alpha`, `h`, and `sigma_i` are parameters to choose for a run; replace the example values before your experiment. The contract initializes each registered sensor with reliability `1.0`.

## 3. Replay readings and evaluate

```bash
python3 -m pip install -r requirements.txt
python3 sensor_simulator.py setup --config run_config.json --url http://localhost:8080
python3 sensor_simulator.py run --config run_config.json --url http://localhost:8080 --scenario normal --out runs/intel_normal_01
python3 evaluation/plot_results.py --run runs/intel_normal_01
```

The gateway/controller write per-batch metrics, commits and ground truth into the run directory; `evaluation/plot_results.py` turns them into figures, tables and `results/report.md`. The deployment command explicitly makes Org1 the sole endorser, leaving Org2 exclusively as the controller peer. Pass `FIRST_PERIOD` when restarting a gateway, so it does not reuse an existing consensus period number.

For resource consumption, sample the Fabric containers during a run:

```bash
./evaluation/sample_resources.sh 2
```

It writes CPU and memory samples to `evaluation/resource_samples.csv`.

Record the orderer parameters alongside every run: `BatchTimeout` and `BatchSize` are defined in Fabric's `configtx/configtx.yaml`; they are not application-level gateway settings. On the stock test network, inspect the active file with `grep -A12 'BatchTimeout:' ../configtx/configtx.yaml` and save those values with the results.

## What is deliberately minimal

There is one batch transaction rather than a transaction for every reading, one endorsing organization, and the controller is an existing peer. For fault model, vary the outlier rate, batch period, endorsement policy, peer count, and offered load independently.
