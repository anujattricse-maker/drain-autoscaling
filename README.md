<h1 align="center">DRAIN</h1>
<p align="center"><b>Deadline-aware Request Admission and backlog-draINing for autoscaled inference</b></p>

<p align="center">
  <a href="LICENSE"><img alt="Code license: MIT" src="https://img.shields.io/badge/code-MIT-4C72B0"></a>
  <a href="LICENSE-DATA"><img alt="Data license: CC BY 4.0" src="https://img.shields.io/badge/data-CC%20BY%204.0-55A868"></a>
  <img alt="Python 3.11 or newer" src="https://img.shields.io/badge/python-3.11%2B-8172B3">
  <img alt="Kubernetes" src="https://img.shields.io/badge/Kubernetes-AKS-C44E52">
  <img alt="Requests logged" src="https://img.shields.io/badge/requests%20logged-56%2C388-DD8452">
</p>

Code and data for the paper **Cost, Latency, and SLA Trade-Offs in Autoscaling Bursty Multimodal Inference on
Azure: Measurements and a Backlog-Draining Controller** (CLOSER 2027 submission).

<p align="center"><img src="docs/assets/fig_arch.svg" alt="DRAIN architecture: one pod with a pooled FIFO queue, admission and expiry checks, and a controller that sizes and releases replicas through the Kubernetes API" width="100%"></p>

## In short

We served an INT8 CLIP model on CPU behind three Azure autoscaling options and sent open-loop Poisson traffic
that stepped from 1 to 10 requests per second for three minutes.

| Option | Median goodput within 2 s during the burst | Replica-seconds used after the burst |
|---|---|---|
| AKS + Horizontal Pod Autoscaler (HPA) | 51.8 % | 50 % |
| AKS + KEDA HTTP add-on | 51.2 % | 42 % |
| Azure Container Apps | 78.6 % | 46 % |

Request-level traces show four causes. Each replica serves one request at a time. The backlog stays on the
replica that received it. Replicas still compute requests whose clients have left. Scaling signals lag the burst
by 19 to 62 s.

DRAIN is one extra pod in front of an unmodified service. It keeps one shared queue, rejects requests that
cannot meet the client deadline, sizes scale-out for the backlog expected when new replicas become ready, and
releases spare replicas with a ski-rental rule.

| Where | DRAIN | HPA | Knative-like (KPA) |
|---|---|---|---|
| Simulator, burst, 30 seeds (goodput / replica-seconds) | 94.6 % / 1,444 | 58.4 % / 2,004 | 95.7 % / 1,580 |
| Azure AKS, 3 paired seeds (median goodput) | 91.0 % | 39.8 % | not run |

DRAIN does not beat every baseline. The Knative-like policy reaches slightly higher goodput (1.2 points on the
burst workload) at a higher cost, and KEDA-rate is cheaper under steady traffic. The paper reports both.

<p align="center"><img src="docs/assets/fig_azure.png" alt="Azure validation, burst seed 11: HPA reacts after 97 s and fails 936 requests; DRAIN reacts after 5 s and fails one" width="100%"></p>

## Repository map

| Folder | What is inside |
|---|---|
| `drain/` | `drain.py`, the DRAIN dispatcher and controller (about 300 lines, Python + aiohttp) |
| `service/` | The CLIP inference service (FastAPI + ONNX Runtime), its Dockerfile and the INT8 quantization script |
| `loadgen/` | Seeded open-loop Locust load generator, a fake replica for local tests, and run scripts |
| `deploy/` | Kubernetes manifests for HPA and DRAIN, and PowerShell scripts that create and delete the AKS cluster |
| `sim/` | The calibrated discrete-event simulator and its outputs (`sim/out/`) |
| `analysis/` | Scripts that turn the raw logs into every table, number and figure of the paper |
| `part1/` | Measurement study: 18 runs with per-request logs and replica traces, configs, pilot runs and scripts |
| `results2/` | Azure validation: 8 paired runs of HPA and DRAIN with per-request logs, replica traces and DRAIN logs |
| `docs/` | The project web page (GitHub Pages) |

The dataset is described file by file in [DATASET.md](DATASET.md).

## Quick start: run DRAIN on your laptop (no cloud, about 2 minutes)

This starts two fake replicas that take 0.196 s per request, like the real service, and puts DRAIN in front
of them.

```bash
git clone https://github.com/YOUR-USERNAME/drain-autoscaling.git
cd drain-autoscaling
python -m venv .venv
# Windows: .venv\Scripts\activate      Linux and macOS: source .venv/bin/activate
pip install -r requirements.txt

# terminal 1 and 2: two fake replicas
python loadgen/fake_service.py 8001
python loadgen/fake_service.py 8002

# terminal 3: DRAIN in local mode (no Kubernetes)
#   Linux/macOS:  STATIC_BACKENDS=127.0.0.1:8001,127.0.0.1:8002 SCALE=0 python drain/drain.py
#   PowerShell:   $env:STATIC_BACKENDS="127.0.0.1:8001,127.0.0.1:8002"; $env:SCALE="0"; python drain/drain.py

# terminal 4: send 8 requests at once (needs one image in coco128/, see "Inputs" below)
python loadgen/smoke.py http://127.0.0.1:8080 8
curl http://127.0.0.1:8080/drain/stats
```

The 8 requests share one queue, so the two replicas finish them in pairs at about 0.2, 0.4, 0.6 and 0.8 s.

## Reproduce the paper

| Step | Command | Needs Azure | Time |
|---|---|---|---|
| Part I tables and numbers | `python analysis/part1_figures.py` | no | seconds |
| Simulator (all policies, 30 seeds) | `python sim/simulator.py all --seeds 30` | no | minutes |
| Simulator macros for the paper | `python analysis/make_numbers.py` | no | seconds |
| Azure validation tables | `python analysis/part2_azure.py` | no | seconds |
| Plotted data of the time-series figures | `python analysis/figure_data.py` | no | seconds |
| New Azure session (optional) | `deploy/azure/session_up.ps1`, `deploy_variants.ps1`, `loadgen/session_all.ps1`, `session_down.ps1` | yes | about 3.5 h, about US$1.30 |

Outputs go to `paper/generated/` and `paper/data/`. The first four rows read only files that are already in this
repository, so anyone can check every number without an Azure account.

Always run `deploy/azure/session_down.ps1` after an Azure session, because the cluster is billed while it exists.

### Inputs that are not stored here

* **COCO128 images.** The load generator sends the 128 images of COCO128. Download
  `https://github.com/ultralytics/assets/releases/download/v0.0.0/coco128.zip` and unzip it so that the images
  are in `coco128/coco128/images/train2017/`.
* **CLIP ONNX weights.** Export `openai/clip-vit-base-patch32` to ONNX as `service/clip-onnx/model.onnx` (for
  example with Hugging Face Optimum), then run `python quantize.py` inside `service/` to write
  `model_int8.onnx` (152.7 MB). The tokenizer and processor files are already in `service/clip-onnx/`.

## Dataset

56,388 requests from 26 runs, each with the send time, latency, HTTP status and error of every request, plus the
replica count polled every 3 to 5 s. See [DATASET.md](DATASET.md) for the columns, the file names and how the
runs map to the tables of the paper.

## Citation

If you use the code or the data, please cite the paper. GitHub shows a "Cite this repository" button from
[CITATION.cff](CITATION.cff).

```bibtex
@inproceedings{drain2027,
  title     = {Cost, Latency, and {SLA} Trade-Offs in Autoscaling Bursty Multimodal Inference on {Azure}:
               Measurements and a Backlog-Draining Controller},
  author    = {Attri, Anuj and Mukherjea, Sougata},
  booktitle = {Proceedings of the 17th International Conference on Cloud Computing and Services Science (CLOSER)},
  year      = {2027},
  note      = {Under review}
}
```

## License

Code: MIT ([LICENSE](LICENSE)). Measurement data in `part1/`, `results2/` and `sim/out/`: CC BY 4.0
([LICENSE-DATA](LICENSE-DATA)).
