<h1 align="center">OSS4SG Dataset</h1>

<p align="center">
  <b>Discover open source projects for social good.<br>
  Explore their goals, review the evidence and study their contributor communities.</b>
</p>

<p align="center">
  <a href="https://oss4sg.tunedtiger1024.chatgpt.site/"><img alt="Browse the dataset" src="https://img.shields.io/badge/browse-the%20dataset-257de0"></a>
  <a href="https://github.com/MohamadAshrafSalama/oss4sg-llm-agents-dataset/actions/workflows/checks.yml"><img alt="Automated checks" src="https://github.com/MohamadAshrafSalama/oss4sg-llm-agents-dataset/actions/workflows/checks.yml/badge.svg?branch=main"></a>
  <a href="https://github.com/MohamadAshrafSalama/oss4sg-llm-agents-dataset/labels/good%20first%20issue"><img alt="Good first issues" src="https://img.shields.io/github/issues/MohamadAshrafSalama/oss4sg-llm-agents-dataset/good%20first%20issue?label=good%20first%20issues"></a>
  <img alt="359 projects" src="https://img.shields.io/badge/projects-359-257de0">
  <img alt="Snapshot October 2026" src="https://img.shields.io/badge/snapshot-October%202026-257de0">
  <a href="LICENSE-DATA"><img alt="Data licence CC BY 4.0" src="https://img.shields.io/badge/data-CC%20BY%204.0-00b894"></a>
  <a href="LICENSE"><img alt="Code licence MIT" src="https://img.shields.io/badge/code-MIT-00b894"></a>
</p>

<p align="center">
  <a href="https://oss4sg.tunedtiger1024.chatgpt.site/">Website</a> ·
  <a href="https://github.com/MohamadAshrafSalama/oss4sg-llm-agents-dataset/releases/latest">Download</a> ·
  <a href="CONTRIBUTING.md">Contribute</a> ·
  <a href="#use-it">Use it</a> ·
  <a href="#how-a-project-gets-in">Method</a> ·
  <a href="#get-your-project-vetted">Submit a project</a> ·
  <a href="HISTORY.md">History</a>
</p>

**The 19 October 2026 snapshot contains 359 candidate projects.** An LLM agent inspected each repository and five voters agreed on its social purpose. Of these projects, 350 have at least one UN Sustainable Development Goal (SDG) label. All 359 await human review.

[Download the CSV](https://github.com/MohamadAshrafSalama/oss4sg-llm-agents-dataset/releases/download/v1.0.0/projects.csv) · [Download the JSON](https://github.com/MohamadAshrafSalama/oss4sg-llm-agents-dataset/releases/download/v1.0.0/projects.json) · [Find a good first issue](https://github.com/MohamadAshrafSalama/oss4sg-llm-agents-dataset/labels/good%20first%20issue)

| 359 projects | 17 goals covered | 343 not in the earlier list | 5 of 5 votes |
| :---: | :---: | :---: | :---: |
| in the October 2026 snapshot | every SDG has at least two projects | by Huang, Ford and Zimmermann (ICSE 2021) | needed for a project to be accepted |

## Use it

To list the 35 health projects, run this from the repository root with Python 3.10 or newer. No packages or API keys are needed.

```python
import csv

with open("dataset/projects.csv", encoding="utf-8", newline="") as stream:
    health = [row["repository"] for row in csv.DictReader(stream)
              if "3" in row["sdgs"].split(";")]

print(len(health), "health projects")
print(*health[:5], sep="\n")
```

<details>
<summary>Use pandas instead</summary>

```python
import pandas as pd

projects = pd.read_csv("dataset/projects.csv")
goals = projects["sdgs"].fillna("").str.split(";")
health = projects[goals.apply(lambda values: "3" in values)]
print(len(health), "health projects")
```

</details>

The files are in [`dataset/`](dataset/):

- `projects.csv` has one row per project: repository, URL, category, SDGs, a short description, the reason it was accepted, and community measures such as contributor retention and bus factor.
- `projects.json` has the same projects with the reasoning for each SDG and the monthly commit history.

Column descriptions are in [`dataset/README.md`](dataset/README.md).

## What is in the snapshot

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/sdg-projects-dark.svg">
  <img alt="Bar chart of projects per Sustainable Development Goal. Quality education has 240 projects; every other goal has 41 or fewer. The table below lists every value." src="assets/sdg-projects-light.svg" width="760">
</picture>

<details>
<summary>Show the numbers as a table</summary>

| SDG | Goal | Projects |
| --- | --- | ---: |
| 1 | No poverty | 6 |
| 2 | Zero hunger | 7 |
| 3 | Good health and well-being | 35 |
| 4 | Quality education | 240 |
| 5 | Gender equality | 2 |
| 6 | Clean water and sanitation | 6 |
| 7 | Affordable and clean energy | 4 |
| 8 | Decent work and economic growth | 5 |
| 9 | Industry, innovation and infrastructure | 27 |
| 10 | Reduced inequalities | 41 |
| 11 | Sustainable cities and communities | 19 |
| 12 | Responsible consumption and production | 12 |
| 13 | Climate action | 21 |
| 14 | Life below water | 4 |
| 15 | Life on land | 23 |
| 16 | Peace, justice and strong institutions | 40 |
| 17 | Partnerships for the goals | 40 |

</details>

A project can have more than one goal, so the column adds up to more than 359. Education is heavily represented in this snapshot; later snapshots will widen the search in the other areas.

Of the 359 projects, 343 are not in the earlier OSS4SG list by Huang, Ford and Zimmermann (ICSE 2021). The other 16 appear in both.

## How a project gets in

We search GitHub for Open Source Software for Social Good (OSS4SG) and inspect the evidence in each repository. Maintainers can also suggest projects for assessment.

```mermaid
flowchart LR
    A[GitHub search] --> B[Agent inspects the repository<br>in a fresh virtual machine]
    B --> C[Agent reviews<br>its own answer]
    C --> D{Five voters<br>read the evidence}
    D -- all five say yes --> E[Accepted<br>SDG kept at 3 of 5]
    D -- otherwise --> F[Not included]
    E --> G[Check by hand]
```

1. A repository is found through GitHub search.
2. An agent clones it into a fresh virtual machine and looks around with ordinary shell commands: the README, the docs, the code, the commit log. It then answers two questions: is this project built for a social purpose, and which SDGs does it serve?
3. The agent reviews its own answer and may look again before confirming it.
4. Five separate voters read the evidence the agent collected. A project is accepted only if all five say yes. An SDG is kept if at least three of the five agree.

All of this runs on an open-weight model (GPT-OSS-120B), so the process can be repeated without a paid API.

Every project in this snapshot passed the five-of-five vote. The `human_review` column shows where a project stands, and it reads `pending` until a person has confirmed it. If you need a stricter set today, treat the list as strong candidates and check the ones you depend on.

## The code

The code that finds and assesses projects is in [`pipeline/`](pipeline/). It was written for a Slurm cluster with a self-hosted model, so running it takes some setup. Its README explains what each part does and what you need to change.

## The research behind it

This dataset continues a line of studies on how OSS4SG communities differ from conventional open source. The community measures in the pipeline are ports of the analysis code from those studies:

- [oss4sg-community-analysis](https://github.com/MohamadAshrafSalama/oss4sg-community-analysis): community and coding patterns in OSS4SG and conventional open source (ICSE 2026). Its code and commit history are also kept here in [`earlier-studies/community-analysis`](earlier-studies/community-analysis/).
- [oss-newcomer-transitions](https://github.com/MohamadAshrafSalama/oss-newcomer-transitions): how newcomers become core contributors in OSS and OSS4SG (EASE 2026).
- [oss4sg-thesis-replication](https://github.com/MohamadAshrafSalama/oss4sg-thesis-replication): the MASc thesis that brings the studies together (Queen's University, 2026).

## Contribute

New here? Try [explaining missing data](https://github.com/MohamadAshrafSalama/oss4sg-llm-agents-dataset/issues/2), [writing a two-goal example](https://github.com/MohamadAshrafSalama/oss4sg-llm-agents-dataset/issues/1) or [testing the charts](https://github.com/MohamadAshrafSalama/oss4sg-llm-agents-dataset/issues/3). The [contributor guide](CONTRIBUTING.md) walks through a first pull request and the offline tests.

For a larger change, help [test the voting thresholds](https://github.com/MohamadAshrafSalama/oss4sg-llm-agents-dataset/issues/4) or [build the human review queue](https://github.com/MohamadAshrafSalama/oss4sg-llm-agents-dataset/issues/5).

## Get your project vetted

If you maintain a project that belongs here, or know of one, there are two ways to ask:

- [Open a "Vet my project" issue](https://github.com/MohamadAshrafSalama/oss4sg-llm-agents-dataset/issues/new?template=vet-my-project.yml) in this repository.
- Use the [submission form](https://oss4sg.tunedtiger1024.chatgpt.site/submit/) on the website.

We run the same assessment on it and add it to the next snapshot if it passes.

Found a project that is mislabeled or should not be here? [Open a "Fix an entry" issue](https://github.com/MohamadAshrafSalama/oss4sg-llm-agents-dataset/issues/new?template=fix-an-entry.yml).

## What comes next

The next priorities are manual review of the current candidates, broader discovery outside education and reproducible exports. Follow the [open work](https://github.com/MohamadAshrafSalama/oss4sg-llm-agents-dataset/issues) or suggest a change.

[`HISTORY.md`](HISTORY.md) records when the research was done and when each part was published here.

## License

- Data in `dataset/`: [CC BY 4.0](LICENSE-DATA). Use it for anything, with credit.
- Code: [MIT](LICENSE).
- Third-party material is listed in [NOTICE](NOTICE).

The projects listed here belong to their own authors and carry their own licenses.

## Citing

A paper describing the method is under review. Until it is out, please cite this repository:

```
Mohamed Ouf. OSS4SG Dataset, October 2026 snapshot.
https://github.com/MohamadAshrafSalama/oss4sg-llm-agents-dataset
```
