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
  <a href="#research-and-publications">Research</a> ·
  <a href="CONTRIBUTING.md">Contribute</a> ·
  <a href="#use-it">Use it</a> ·
  <a href="#how-a-project-gets-in">Method</a> ·
  <a href="#get-your-project-vetted">Submit a project</a> ·
  <a href="HISTORY.md">History</a>
</p>

**Open Source Software for Social Good (OSS4SG)** includes projects like [Cboard](https://github.com/cboard-org/cboard/tree/074972386a790b5dcb83a77799f676f457042abe), which turns symbols into speech for people with communication difficulties. Who keeps tools like Cboard running? How often do newcomers become regular contributors?

This dataset pairs evidence about each project's purpose with measures of its contributor community. The **19 October 2026 snapshot** contains 359 candidates. Five model votes supported each project’s inclusion, and 350 projects received at least one UN Sustainable Development Goal (SDG) label. **All 359 await human review.**

[Download the CSV](https://github.com/MohamadAshrafSalama/oss4sg-llm-agents-dataset/releases/download/v1.0.0/projects.csv) · [Download the JSON](https://github.com/MohamadAshrafSalama/oss4sg-llm-agents-dataset/releases/download/v1.0.0/projects.json) · [Find a good first issue](https://github.com/MohamadAshrafSalama/oss4sg-llm-agents-dataset/labels/good%20first%20issue)

## Why this dataset matters

**Which projects do researchers miss?** Our [ICSE study](https://doi.org/10.1145/3744916.3787782) drew on existing project catalogs. Here, we search GitHub directly and record why each candidate was selected. Comparing repository names with the list from [Huang, Ford and Zimmermann (ICSE 2021)](https://arxiv.org/abs/2104.12891), we found **16 projects in common and 343 additional candidates**. Researchers can check whether earlier findings hold across a wider set of projects.

**How concentrated is the work?** In **76 of the 166 projects** with a [commit-based bus factor](pipeline/scripts/fingerprint/community.py), a single contributor made at least half the recorded commits. That gives maintainers a starting point for asking who else can review changes or prepare a release. Commit counts alone cannot tell us who has that knowledge. [Reproduce the count](#count-projects-where-one-person-made-at-least-half-the-commits).

## Research and publications

These publications by Mohamed Ouf and collaborators at Queen’s University and the University of Ottawa explain why we track turnover, repeat contributions and entry into the core team. The studies drew on earlier samples. The October snapshot is available for follow-up work.

### Studies of OSS4SG communities

| Publication | Finding and connection to the dataset |
| --- | --- |
| **ICSE 2026** · [An Empirical Analysis of Community and Coding Patterns in OSS4SG vs. Conventional OSS](https://doi.org/10.1145/3744916.3787782) · [Open paper](https://arxiv.org/abs/2601.03430) · [Code](earlier-studies/community-analysis/) | Across 1,039 repositories, OSS4SG communities showed more stable participation over the year. Use `joining_rate` and `leaving_rate` to study turnover in the new sample. |
| **[EASE 2026](https://conf.researchr.org/details/ease-2026/ease-2026-research-papers/51/Do-Good-Stay-Longer-Temporal-Patterns-and-Predictors-of-Newcomer-to-Core-Transition)** · [Do Good, Stay Longer? Temporal Patterns and Predictors of Newcomer-to-Core Transitions in Conventional OSS and OSS4SG](https://arxiv.org/abs/2601.23142) · [Code](https://github.com/MohamadAshrafSalama/oss-newcomer-transitions) | The study followed 92,721 contributors across 375 projects. Newcomers in OSS4SG projects were more likely to reach the core team. The snapshot reports `monthly_core_transition_rate` for 124 projects. |
| **Queen’s University, MASc thesis, 2026** · [Not All Open Source Is Alike: How Mission Shapes Open Source Communities](https://doi.org/10.83197/5711) · [Replication materials](https://github.com/MohamadAshrafSalama/oss4sg-thesis-replication) | Mohamed Ouf brings together three studies of project mission, participation and maintenance. The replication materials map each research question to the scripts and results behind it. |

### Related research

- **[EASE 2026](https://conf.researchr.org/details/ease-2026/ease-2026-short-papers-and-emerging-results/10/Same-Project-Different-Start-How-Contribution-Events-Shape-Activity-and-Retention-i)** · [Same Project, Different Start: How Contribution Events Shape Activity and Retention in Open Source](https://arxiv.org/abs/2604.22120) · [Code](https://github.com/MohamadAshrafSalama/oss-event-newcomers). Across 330 projects, newcomers who joined through events stayed a median of 8.2 months, compared with 4.8 months for matched independent newcomers. How people join matters when interpreting retention.
- **[CASCON 2026](https://conf.researchr.org/details/cascon-2026/cascontechnical-papers2026/47/Open-Source-Is-Not-One-Thing-A-Typology-of-Open-Source-Software-Sub-Genres)** · [Open Source Is Not One Thing: A Typology of Open-Source Software Sub-Genres](https://arxiv.org/abs/2607.01750). The authors distinguish 14 types of open source, including OSS4SG. That distinction matters here because 240 of the 359 projects carry an education label. Check the [goal distribution](#what-is-in-the-snapshot) before generalizing to other domains.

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

### Count projects where one person made at least half the commits

A `bus_factor` of 1 means one contributor accounted for at least 50% of commits. Exclude blank measurements from the denominator.

```python
import csv

with open("dataset/projects.csv", encoding="utf-8", newline="") as stream:
    factors = [float(row["bus_factor"]) for row in csv.DictReader(stream)
               if row["bus_factor"]]

print(factors.count(1), "of", len(factors))  # 76 of 166
```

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

The [community measures guide](pipeline/scripts/fingerprint/README.md) documents how this pipeline adapts the [earlier community analysis](https://github.com/MohamadAshrafSalama/oss4sg-community-analysis).

## Contribute

New here? You are welcome. Pick any [good first issue](https://github.com/MohamadAshrafSalama/oss4sg-llm-agents-dataset/issues?q=is%3Aissue%20is%3Aopen%20label%3A%22good%20first%20issue%22): each one has a checklist and says how to check your work. The [contributor guide](CONTRIBUTING.md) walks through a first pull request and the offline tests, and [AGENTS.md](AGENTS.md) gives coding agents the same instructions.

Prefer a particular kind of task? Browse issues about [examples](https://github.com/MohamadAshrafSalama/oss4sg-llm-agents-dataset/issues?q=is%3Aissue%20is%3Aopen%20label%3A%22examples%22), [tests](https://github.com/MohamadAshrafSalama/oss4sg-llm-agents-dataset/issues?q=is%3Aissue%20is%3Aopen%20label%3A%22tests%22), [documentation](https://github.com/MohamadAshrafSalama/oss4sg-llm-agents-dataset/issues?q=is%3Aissue%20is%3Aopen%20label%3A%22documentation%22) or [accessibility](https://github.com/MohamadAshrafSalama/oss4sg-llm-agents-dataset/issues?q=is%3Aissue%20is%3Aopen%20label%3A%22accessibility%22).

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

If you use the data, cite the [versioned release](https://github.com/MohamadAshrafSalama/oss4sg-llm-agents-dataset/releases/tag/v1.0.0). If you build on a study's methods or findings, cite the corresponding [publication](#research-and-publications) as well.

```text
Mohamed Ouf (2026). OSS4SG Dataset, 19 October 2026 snapshot (v1.0.0).
https://github.com/MohamadAshrafSalama/oss4sg-llm-agents-dataset/releases/tag/v1.0.0
```
