# Contributing to OSS4SG

You can help with one repository, one example or one test. Most contributions only need Git and Python 3.10 or newer. The live discovery pipeline runs separately on a research cluster.

First contribution to open source? You are welcome here. Every open issue is a starter task with a checklist and a way to check your work, and questions on any issue are welcome. Using a coding agent? Point it at [AGENTS.md](AGENTS.md).

## Choose a first task

| If you like… | Start here |
| --- | --- |
| Writing examples | [Issues labelled `examples`](https://github.com/MohamadAshrafSalama/oss4sg-llm-agents-dataset/issues?q=is%3Aissue%20is%3Aopen%20label%3A%22examples%22) |
| Explaining data | [Issues labelled `documentation`](https://github.com/MohamadAshrafSalama/oss4sg-llm-agents-dataset/issues?q=is%3Aissue%20is%3Aopen%20label%3A%22documentation%22) |
| Python tests | [Issues labelled `tests`](https://github.com/MohamadAshrafSalama/oss4sg-llm-agents-dataset/issues?q=is%3Aissue%20is%3Aopen%20label%3A%22tests%22) |
| Accessibility | [Issues labelled `accessibility`](https://github.com/MohamadAshrafSalama/oss4sg-llm-agents-dataset/issues?q=is%3Aissue%20is%3Aopen%20label%3A%22accessibility%22) |

See [open starter tasks](https://github.com/MohamadAshrafSalama/oss4sg-llm-agents-dataset/labels/good%20first%20issue) or [all requests for help](https://github.com/MohamadAshrafSalama/oss4sg-llm-agents-dataset/labels/help%20wanted). Check recent comments for work in progress. A short comment about what you plan to try helps avoid duplicate work. Questions and draft pull requests are welcome.

## Suggest a project or correct a label

* [Suggest a repository](https://github.com/MohamadAshrafSalama/oss4sg-llm-agents-dataset/issues/new?template=vet-my-project.yml) with a public link, who it serves and what it does for them.
* [Report a correction](https://github.com/MohamadAshrafSalama/oss4sg-llm-agents-dataset/issues/new?template=fix-an-entry.yml) with the project key, the disputed field and a public source. A link to the relevant paragraph at the assessed commit is particularly useful.
* [Report a reproducible bug](https://github.com/MohamadAshrafSalama/oss4sg-llm-agents-dataset/issues/new?template=bug-report.yml) with the smallest example you can share.

The snapshot records automated decisions. A maintainer checks submitted evidence before changing a label or marking an entry as confirmed. Please use issues for individual corrections so the CSV and JSON stay in sync. Keep personal details, tokens, raw contributor histories and private run logs out of issues and pull requests.

## Make a change

1. [Fork this repository](https://github.com/MohamadAshrafSalama/oss4sg-llm-agents-dataset/fork), then clone your fork. Replace YOUR-USERNAME below.
2. Create a branch for a single change and run the quick checks from the repository root.

```sh
git clone https://github.com/YOUR-USERNAME/oss4sg-llm-agents-dataset.git
cd oss4sg-llm-agents-dataset
git switch -c improve-example
python3 -m unittest discover -s tests -v
```

3. Make your change. Rerun the checks and any example you edited. For pipeline changes, use the commands below.
4. Review `git diff` and `git status`. Commit the intended files, push the branch to your fork, and open a pull request against `main`. Link the issue and include what you tested.

## Test the pipeline locally

On Linux or macOS, the following checks use temporary repositories and simulated workers. Run each block from the repository root. No API key, GPU or VM is required.

```sh
cd pipeline/scripts
python3 -B -m unittest -v repo_assessment.test_pipeline repo_assessment.test_latin_driver repo_assessment.test_voted_pipeline repo_assessment_resources.test_resources
```

The private trial test skips when its original records are unavailable. One process test needs Linux. Passing these checks verifies software behavior, not the accuracy of the model's labels.

The collection and community-analysis suites use extra packages. CI runs them on Python 3.12. Use a virtual environment for these tests.

```sh
python3.12 -m venv .venv
. .venv/bin/activate
cd pipeline
python -m pip install -r scripts/repository_collection/requirements.txt -r scripts/fingerprint/requirements.txt
python -m unittest discover -s scripts/repository_collection -v
python -m unittest discover -s scripts/fingerprint -t . -v
```

## Where changes belong

* [Dataset guide](dataset/README.md) explains the fields and missing values.
* [Pipeline guide](pipeline/README.md) maps collection, assessment and community analysis to their source directories.
* [Earlier studies](earlier-studies/community-analysis/) preserves the original analysis. Make current pipeline changes in `pipeline/`.
* [Project history](HISTORY.md) explains the snapshot dates and earlier research.
