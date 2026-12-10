# DRAIN dataset

This file describes the measurement data in this repository. All times are in seconds unless a column name
says otherwise. Data license: CC BY 4.0 (see [LICENSE-DATA](LICENSE-DATA)).

## What was measured

* **Service.** CLIP ViT-B/32 exported to ONNX with dynamic INT8 quantization, served by FastAPI and one Uvicorn
  worker, so each replica serves one request at a time (about 5.1 requests per second at a 500m CPU limit).
* **Requests.** Each request uploads one of the 128 COCO128 images with eight text labels, on a fresh
  connection, and the client gives up after 30 s.
* **Load.** Open-loop Poisson arrivals. The burst pattern sends 1 request per second for 180 s, 10 per second for
  180 s, then 1 per second for 240 s. The steady pattern sends 3.7 per second for 600 s.
* **Region.** Azure Central India. The load generator ran on one Windows 11 PC in India.

In total the main runs log **56,388 requests** in **26 runs**: 18 in the measurement study and 8 in the
Azure validation.

## Folder `part1/` (measurement study, 12 October 2026)

`part1/results/` holds the 18 main runs: 3 variants x 2 patterns x 3 repetitions.

| Variant | Platform | Scaling signal |
|---|---|---|
| A | AKS with the Horizontal Pod Autoscaler | CPU, target 50 % of the 250m request, 1 to 5 replicas |
| B | AKS with the KEDA HTTP add-on | request rate, 3 per second per replica over 60 s, 0 to 5 replicas |
| C | Azure Container Apps | 2 concurrent requests per replica, 0 to 5 replicas |

Each run has the prefix `{variant}_{pattern}_r{repetition}`, for example `A_burst_r1`, and these files:

| File | Content |
|---|---|
| `*_req.csv` | One row per request: `send_epoch` (Unix time), `t_rel` (time since the run started), `phase` (`base1`, `burst`, `base2` or `steady`), `latency_ms`, `status` (HTTP status, 0 when no response arrived), `error` (exception text, for example `ReadTimeout` after 30 s) |
| `*_replicas.csv` | Replica count polled every 3 to 5 s: `epoch`, `replicas`, `ready`. A value of 0 marks a failed poll, and the analysis fills it from the neighbouring polls |
| `*_meta.txt` | Variant, pattern, repetition, start and end time |
| `*_stats.csv`, `*_stats_history.csv`, `*_failures.csv`, `*_exceptions.csv` | Aggregate statistics written by Locust |
| `*_locust.log` | Console output of the load generator |

Other files in `part1/results/`:

* `cold_B.csv` and `cold_C.csv`: cold starts from zero replicas (`rep`, `epoch`, `status`, `connect_s`,
  `total_s`, `waited_min`).
* `pilot/` and `pilot2/`: two trial runs of `A_burst_r1` made before the main runs.
* `results_per_run.csv`, `results_table.csv`, `results_phase_table.csv`, `phase_table.csv`,
  `summary_table.csv`: summary tables from the pilot analysis. The paper uses `analysis/part1_figures.py`
  instead.

`part1/pilots/` holds the pilot experiments that shaped the design of the main runs (Locust aggregate statistics
only). They showed that closed-loop users hide differences between variants, that keep-alive connections pin
clients to existing pods, and that an HTTP readiness probe fails under saturation. The paper's tables do not use
them.

`part1/config/` holds the Kubernetes and KEDA manifests of the variants, and `part1/scripts/` the scripts used
during the measurement study.

## Folder `results2/` (Azure validation of DRAIN)

Eight paired runs on a new AKS cluster with three Standard B2s v2 nodes. HPA and DRAIN ran in separate
namespaces on identical replica deployments, and both received the same arrival sequence for a given seed.

| Pattern | Seeds |
|---|---|
| burst | 11, 22, 33 |
| steady | 44 |

Each run has the prefix `{policy}_{pattern}_s{seed}`, for example `DRAIN_burst_s11`. The files are the same as in
`part1/results/`, with three additions:

* `*_req.csv` has an extra column `x_drain`, the value of the `X-Drain` response header (`ok`, `rejected`,
  `expired` or `error`).
* `DRAIN_*_drain.log`: the DRAIN log, one line per event (`wall_time,kind,fields`; kinds `start`, `tick`, `pods`,
  `scale`, `drop`, `error`).
* `DRAIN_*_drainstats.json`: DRAIN's counters at the end of the run.

Session files: `part2_runs.csv` (metrics per run, written by `analysis/part2_azure.py`), `cluster_state.txt` and
`events.txt` (kubectl output), `session_start.txt`, and `targets.json` (load balancer addresses during the
session, no longer in use).

## Folder `sim/out/` (simulator)

| File | Content |
|---|---|
| `matrix_runs.csv` | 2,310 simulated runs: 11 policies x 7 workloads x 30 seeds, one row of metrics per run |
| `validation_runs.csv` | 180 runs of HPA, KEDA-rate and ACA-conc that reproduce the measurement study |
| `validation_table.csv`, `paired.csv`, `tab_sim_*.csv` | Summary tables used in the paper |

Rerun them with `python sim/simulator.py all --seeds 30`.

## How the files map to the paper

| Paper item | Script | Input |
|---|---|---|
| Table 3, measurement results | `analysis/part1_figures.py` | `part1/results/[ABC]_*` |
| Tables 5 to 8, simulator | `sim/simulator.py`, `analysis/make_numbers.py` | none (seeded) |
| Table 9, Azure validation | `analysis/part2_azure.py` | `results2/` |
| Figures 1, 3 (bottom) and 4 | `analysis/figure_data.py` | `part1/results/`, `results2/`, simulator |
