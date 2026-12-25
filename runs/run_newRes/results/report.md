# Run report: run_newRes

## Setup

- scenario: normal
- time between readings: 0.5 s
- alpha (reliability memory): 0.9
- h (confidence kernel width): 0.5
- sensors: 12

## What happened

- batches of readings sent: 500
- committed: **500**
- dropped by the gateway (a newer batch was waiting): 0
- lost to MVCC conflicts: 0
- failed before commit: 0
- stall episodes: **2** (4 batches took more than 294 ms in total; typical total 94 ms). They are held back from the typical numbers below.

## Age of information (AoI)

AoI is how old the freshest information at the controller is. It drops to the update's delay when an update arrives and grows until the next one. With one update per period, the average AoI cannot be lower than about half a period plus the typical delay.

| metric | all periods | stall periods held back | close-up: periods 100-103 |
|---|---|---|---|
| average AoI (ms) | 346.9 | 344.3 | 345.5 |
| peak AoI (ms) | 1,012.0 | 730.0 | 598.0 |
| average update delay (ms) | 97.3 | 94.9 | 96.0 |
| 95th percentile update delay (ms) | 114.1 | 112.0 | - |

The close-up of periods 100 to 103 is `figures/aoi_window.png`.

## Where the delay comes from (average, stall periods held back)

| part of the flow | average (ms) | median (ms) | 95th percentile (ms) | share (%) |
|---|---|---|---|---|
| Sensor to gateway | 1.9 | 2.0 | 3.0 | 1.9 |
| Waiting at the gateway | 0.3 | 0.0 | 1.0 | 0.4 |
| Endorsement (chaincode runs on the peer) | 21.9 | 21.7 | 24.0 | 23.0 |
| Sending to the orderer | 4.4 | 4.2 | 5.4 | 4.6 |
| Orderer: cutting and writing the block | 5.5 | 4.4 | 14.2 | 5.7 |
| Block delivery and checks at the peer | 10.9 | 8.9 | 21.0 | 11.4 |
| Peer: committing the block to disk | 50.4 | 53.0 | 64.0 | 52.9 |
| Commit notification (gateway and controller) | -0.3 | -0.6 | 3.1 | 0.0 |

## Stalls

| episode | first_period | start (s) | duration (s) | slow batches | worst delay (ms) |
|---|---|---|---|---|---|
| 1 | 284 | 141.5 | 0.9 | 2 | 517 |
| 2 | 448 | 223.5 | 0.8 | 2 | 401 |

## Sensor reliability and consensus

| sensor | mean | min | share below 0.5 | final |
|---|---|---|---|---|
| RTD29 | 0.875 | 0.820 | 0.000 | 0.825 |
| RTD30 | 0.937 | 0.825 | 0.000 | 0.831 |
| RTD31 | 0.891 | 0.816 | 0.000 | 0.974 |
| RTD32 | 0.827 | 0.707 | 0.000 | 0.926 |
| RTD33 | 0.864 | 0.765 | 0.000 | 0.974 |
| RTD34 | 0.917 | 0.721 | 0.000 | 0.726 |
| RTD36 | 0.852 | 0.822 | 0.000 | 0.830 |
| RTD37 | 0.860 | 0.768 | 0.000 | 0.976 |
| RTD38 | 0.873 | 0.795 | 0.000 | 0.934 |
| RTD40 | 0.983 | 0.933 | 0.000 | 0.996 |
| RTD41 | 0.955 | 0.888 | 0.000 | 0.983 |
| RTD42 | 0.890 | 0.816 | 0.000 | 0.885 |

Consensus confidence: mean 0.915, lowest 0.895, 5th percentile 0.899.

## Resource use during the run

| component | CPU mean (%) | CPU peak (%) | memory mean (MiB) | memory peak (MiB) |
|---|---|---|---|---|
| Gateway (Node.js) | 2.5 | 6.1 | 97.5 | 108.0 |
| Controller (Node.js) | 0.3 | 0.6 | 63.5 | 64.3 |
| Endorsing peer (Org1) | 7.6 | 9.6 | 79.9 | 85.0 |
| Chaincode container (Org1, endorsement) | 2.9 | 4.1 | 9.6 | 10.3 |
| Orderer | 1.1 | 1.9 | 32.4 | 41.5 |
| Committing peer (Org2) | 3.9 | 5.6 | 79.5 | 84.5 |
| Chaincode container (Org2, idle) | 0.0 | 0.3 | 6.0 | 6.7 |

## Files

- `figures/aoi_window.png`, `delay_breakdown.png`, `delay_over_time.png`: timing results
- `figures/reliability_by_sensor.png`, `reliability_overview.png`, `confidence_consensus.png`, `readings_consensus.png`: algorithm results
- `figures/resources.png`: CPU and memory of every component
- `tables/`: the numbers above as CSV, plus `timeseries.csv` (consensus, confidence and every sensor's reliability per period)
