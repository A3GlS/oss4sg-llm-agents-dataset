# Pipeline

This is the code that produced the dataset. It finds candidate repositories on GitHub, has an agent inspect each one inside a throwaway virtual machine, collects five votes on the result, and measures the project's contributor community.

It is research code. It was written for one Slurm cluster with QEMU/KVM and a self-hosted model server, and it still shows. You can read it to see exactly how a decision was made, and you can run it, but expect to change paths and scheduler settings first. See [Before you run anything](#before-you-run-anything).

## Layout

| Folder | What it does |
| --- | --- |
| `mining/` | Searches GitHub for candidate repositories and applies the eligibility checks (license, activity, size). |
| `scripts/repository_collection/` | Clones a repository and exports its commits, files, comments and documentation as compressed CSVs. Never runs project code. |
| `scripts/repo_assessment/` | The controller. Starts a VM per repository, runs the agent, runs the self-review and the five votes, saves everything, deletes the VM. |
| `scripts/repo_assessment_resources/` | The prompts, the answer schema, and the SDG goal and target texts the agent is given. |
| `scripts/mini_agent.py` | The agent loop, built on mini-SWE-agent. Its only tool is a shell inside the VM. |
| `scripts/sdg_voting.py` | Runs the five voters and combines their votes. |
| `scripts/ubuntu_vm.py`, `vm_manager.py`, `provision_ubuntu_minimal.py` | Create, reset and delete the Ubuntu VMs. |
| `scripts/serve_gptoss_api.py`, `lab_api.py` | Serve the model with vLLM and put a small gateway with API keys and a queue in front of it. |
| `scripts/fingerprint/` | Community measures: core and repeat contributors, joining and leaving rates, bus factor, and the rest. |

Each of the larger folders has its own README with the details.

## How a decision is made

1. The agent clones the repository inside its VM and reads what it needs. It answers yes or no on OSS4SG and on each of the 17 SDGs, with reasons.
2. It reviews its own answer in the same VM and may read more before confirming.
3. Five voters see both answers and everything the agent's commands printed. They cannot run commands or see each other.
4. A project counts as OSS4SG only with five yes votes out of five. Each SDG and target needs three of five.

The rule lives in `scripts/sdg_voting.py`. Five matching votes mean the voters agree on the evidence the agent gathered. They do not prove the label is right, which is why the dataset also tracks manual review.

## Before you run anything

You need:

- Linux with QEMU/KVM, Python 3.10 or newer, and Git.
- A GPU server that can serve GPT-OSS-120B through vLLM (`requirements-model.txt`). The scripts were run with two NVIDIA L40S cards.
- `pip install -r requirements.txt` for the agent and the analysis.

Not included: model weights, VM disk images, API keys, cloned repositories, and the browser chat page that `lab_api.py` can serve.

Things you must edit for your own machine:

- `/opt/oss4sg-study` is a stand-in for the project directory on the cluster. It is set as `PROJECT` near the top of `agent_vm.py`, `ubuntu_vm.py`, `serve_gptoss_api.py`, `provision_ubuntu_minimal.py` and `vms.py`, and in the `.slurm` files.
- `researchuser`, `researchgroup` and `def-researchgroup` are stand-ins for a cluster user, group and Slurm account.
- The API key path in `serve_gptoss_api.py`.

## Running it

Mine candidates (set `GITHUB_TOKEN`, or `GITHUB_TOKENS` with several separated by commas):

```bash
cd mining
python collect.py --run-reviewed
```

Assess a batch of repositories, from inside a Slurm allocation with the model server up:

```bash
cd scripts
python3 -m repo_assessment run \
  --input /absolute/path/batch.json \
  --run-dir /absolute/path/runs/batch-1 \
  --job "$SLURM_JOB_ID" --workers 5
```

`batch.json` is a JSON list of GitHub URLs. Check on a run, stop it cleanly, or build a comparison table:

```bash
python3 -m repo_assessment status /absolute/path/runs/batch-1
python3 -m repo_assessment stop /absolute/path/runs/batch-1
python3 -m repo_assessment report RUN_A RUN_B --output /absolute/path/comparison
```

Measure one project's community, from this folder:

```bash
python -m scripts.fingerprint run \
  --repository https://github.com/owner/project \
  --group predicted_OSS4SG \
  --output output/fingerprint/my-project
```

## Tests

From this directory, run the controller, voting, comparison and resource tests with Python and Git. They use simulated workers and temporary repositories.

```bash
cd scripts
python3 -B -m unittest -v repo_assessment.test_pipeline repo_assessment.test_latin_driver repo_assessment.test_voted_pipeline repo_assessment_resources.test_resources
```

See the [contributor guide](../CONTRIBUTING.md) for data checks and the two additional suites with dependencies.

## Known limits

- Passing the tests does not show that the labels are accurate. That takes people checking projects.
- The community measures describe how a project's contributors behave. They cannot tell you whether a project has a social purpose.
- Very large repositories were skipped in our runs.
- The joining and leaving thresholds (0.182 and 0.164) come from our earlier studies of OSS4SG communities, so new projects are placed on the same scale.
