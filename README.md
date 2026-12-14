# OSS4SG Dataset

A list of open source projects that exist to help people: tools for health, education, climate, civic participation, accessibility and more. Each project is tagged with the UN Sustainable Development Goals (SDGs) it works toward.

Open Source Software for Social Good (OSS4SG) is hard to study because nobody keeps a full list. The lists that exist depend on someone nominating a project. This dataset goes the other way: we search GitHub, look inside each repository, and keep the ones whose purpose is clearly social.

**Current snapshot: 359 projects, 19 October 2026.** Browse them at [oss4sg.tunedtiger1024.chatgpt.site](https://oss4sg.tunedtiger1024.chatgpt.site/).

## Use it

```python
import pandas as pd

projects = pd.read_csv("dataset/projects.csv")

# every project tagged with SDG 3 (good health and well-being)
health = projects[projects["sdgs"].fillna("").str.split(";").apply(lambda goals: "3" in goals)]
print(len(health), "health projects")
```

The files are in [`dataset/`](dataset/):

- `projects.csv` has one row per project: repository, URL, category, SDGs, a short description, the reason it was accepted, and community measures such as contributor retention and bus factor.
- `projects.json` has the same projects with the reasoning for each SDG and the monthly commit history.

Column descriptions are in [`dataset/README.md`](dataset/README.md).

## What is in the snapshot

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

A project can have more than one goal, so the column adds up to more than 359. Education is heavily represented in this snapshot; later snapshots will widen the search in the other areas.

Of the 359 projects, 343 are not in the earlier OSS4SG list by Huang, Ford and Zimmermann (ICSE 2021). The other 16 appear in both.

## How a project gets in

1. A repository is found through GitHub search.
2. An agent clones it into a fresh virtual machine and looks around with ordinary shell commands: the README, the docs, the code, the commit log. It then answers two questions: is this project built for a social purpose, and which SDGs does it serve?
3. The agent reviews its own answer and may look again before confirming it.
4. Five separate voters read the evidence the agent collected. A project is accepted only if all five say yes. An SDG is kept if at least three of the five agree.

All of this runs on an open-weight model (GPT-OSS-120B), so the process can be repeated without a paid API.

Every project in this snapshot passed the five-of-five vote. We are also checking each one by hand. The `human_review` column shows where a project stands, and it reads `pending` until a person has confirmed it. If you need a stricter set today, treat the list as strong candidates and check the ones you depend on.

## The code

The code that finds and assesses projects is in [`pipeline/`](pipeline/). It was written for a Slurm cluster with a self-hosted model, so running it takes some setup. Its README explains what each part does and what you need to change.

## Get your project vetted

If you maintain a project that belongs here, or know of one, there are two ways to ask:

- [Open a "Vet my project" issue](../../issues/new?template=vet-my-project.yml) in this repository.
- Use the [submission form](https://oss4sg.tunedtiger1024.chatgpt.site/submit/) on the website.

We run the same assessment on it and add it to the next snapshot if it passes.

Found a project that is mislabeled or should not be here? [Open a "Fix an entry" issue](../../issues/new?template=fix-an-entry.yml).

## What comes next

The dataset is updated in snapshots. Each one adds newly vetted projects and records the results of manual review.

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
