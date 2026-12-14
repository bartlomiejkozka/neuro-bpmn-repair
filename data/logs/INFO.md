# Demo event logs

Simulated with `experiments/generate_demo_logs.py` (seed 42) from sound models in this repo, so the generating model is the ground truth.
Every log is available as gzipped XES (`.xes.gz`) and as CSV (`case_id, activity, timestamp`).
Import either into the app with **Import → Event log**; the discovered BPMN model opens in the
editor and its subprocess hierarchy in the **Hierarchy** tab.

| Log | Source model | Character | Noise | Cases | Events | Variants | Activities |
|---|---|---|---|---:|---:|---:|---:|
| `complaint_handling` | `data/eval/v1.0/seeds/13.bpmn` | small: choices and optional steps | 0% | 300 | 2096 | 4 | 9 |
| `insurance_claim_small` | `data/eval/v1.0/seeds/50.bpmn` | small: loop in a sequence | 0% | 300 | 2928 | 7 | 7 |
| `customer_inquiry` | `data/eval/v1.0/seeds/01.bpmn` | small: parallel + nested optional | 0% | 500 | 2408 | 6 | 8 |
| `room_service` | `data/eval/v1.0/seeds/20.bpmn` | medium: nested parallelism | 0% | 800 | 9204 | 327 | 13 |
| `marketing_campaign_unstructured` | `data/eval/v1.0/seeds/04.bpmn` | medium: non-block-structured region | 0% | 800 | 7601 | 83 | 10 |
| `course_registration` | `data/eval/v1.0/seeds/18.bpmn` | large: 26 tasks, deep nesting | 0% | 1500 | 16372 | 346 | 26 |
| `helpdesk_tickets` | `data/eval/v1.0/seeds/17.bpmn` | large: 25 tasks, many optional parts | 0% | 1500 | 16423 | 211 | 25 |
| `medical_probe_procedure` | `data/eval/v1.0/seeds/55.bpmn` | large: 29 tasks, long sequence | 0% | 1500 | 54812 | 514 | 29 |
| `room_service_noisy` | `data/eval/v1.0/seeds/20.bpmn` | room_service + noise | 8% | 800 | 9176 | 369 | 13 |
| `synthetic_large_60` | `pm4py.generate_process_tree (seeded)` | large synthetic tree | 0% | 3000 | 29640 | 1629 | 60 |

Noise: in the given share of cases one event is dropped or swapped with its successor;
use a noise threshold of about 0.2 when importing to see IMfD filter it out.
