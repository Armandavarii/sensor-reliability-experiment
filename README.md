# Batched sensor-reliability experiment for Hyperledger Fabric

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
mkdir -p outputs
python3 sensor_simulator.py --input data/readings.csv --url http://localhost:8080/readings --speed 20
python3 evaluation/join_controller_latency.py
python3 evaluation/plot_results.py --metrics gateway/metrics.csv --out outputs
```

`metrics.csv` records per-batch endorsement, ordering-and-commit, and transaction validity. `controller/commits.csv` supplies the controller receipt time; run `evaluation/join_controller_latency.py` after the replay to populate controller latency and per-reading AoI. The deployment command explicitly makes Org1 the sole endorser, leaving Org2 exclusively as the controller peer. Pass `FIRST_PERIOD` when restarting a gateway, so it does not reuse an existing consensus period number.

For resource consumption, sample the Fabric containers during a run:

```bash
./evaluation/sample_resources.sh 2
```

It writes CPU and memory samples to `evaluation/resource_samples.csv`.

Record the orderer parameters alongside every run: `BatchTimeout` and `BatchSize` are defined in Fabric's `configtx/configtx.yaml`; they are not application-level gateway settings. On the stock test network, inspect the active file with `grep -A12 'BatchTimeout:' ../configtx/configtx.yaml` and save those values with the results.

## What is deliberately minimal

There is one batch transaction rather than a transaction for every reading, one endorsing organization, and the controller is an existing peer. For a publication-quality fault model, vary the outlier rate, batch period, endorsement policy, peer count, and offered load independently. Do not interpret the gateway's client-observed time as an orderer-only latency: it is submit-to-peer-commit latency.
