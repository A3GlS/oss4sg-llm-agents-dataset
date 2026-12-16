# Notes for coding agents

This file is for AI coding agents and the people who run them. Human contributors can start with [CONTRIBUTING.md](CONTRIBUTING.md); everything here applies to them too.

Agent-assisted pull requests are welcome. The person who opens the pull request is responsible for it: read the diff, run the checks and say in the pull request what you tested.

## What this repository is

A dataset of 359 open source projects built for social good, each tagged with UN Sustainable Development Goals, plus the pipeline that found and assessed them.

| Path | What it holds | Can you change it? |
| --- | --- | --- |
| `dataset/projects.csv`, `dataset/projects.json` | The published October 2026 snapshot | Not by hand. Corrections go through a "Fix an entry" issue so a maintainer can check the evidence. |
| `dataset/README.md` | Field guide for the dataset | Yes |
| `tests/` | Offline checks of the published data and READMEs | Yes. Standard library only. |
| `pipeline/` | Code that finds and assesses projects | Yes |
| `assets/` | Chart images used in the README | Yes, but keep the light and dark versions in step |
| `earlier-studies/` | Archived code from an earlier study | No. It is kept as it was. |
| `.github/` | Workflows, issue forms, pull request template | Yes |

## Setup

Python 3.10 or newer. The checks below need no network access, API key, GPU, model server or virtual machine.

## Checks to run before you open a pull request

Run from the repository root.

```sh
# Dataset and README checks (standard library only)
python3 -m unittest discover -s tests -v

# Pipeline controller, review and assessment checks (standard library only)
cd pipeline/scripts
python3 -B -m unittest -v repo_assessment.test_pipeline repo_assessment.test_latin_driver repo_assessment.test_voted_pipeline repo_assessment_resources.test_resources
```

The collection and community-analysis suites need extra packages. Use a virtual environment:

```sh
python3 -m venv .venv
. .venv/bin/activate
cd pipeline
python -m pip install -r scripts/repository_collection/requirements.txt -r scripts/fingerprint/requirements.txt
python -m unittest discover -s scripts/repository_collection -v
python -m unittest discover -s scripts/fingerprint -t . -v
```

Some tests skip on purpose: one needs private trial records and one needs Linux. A skip is not a failure.

## Rules that are easy to miss

- **New pipeline test modules must be registered.** The `core` job in [.github/workflows/checks.yml](.github/workflows/checks.yml) lists the `pipeline/scripts` test modules by name. If you add a new test module there, add it to that list too, or CI will not run it.
- **Keep `tests/` on the standard library.** The `core` job runs it on Python 3.10, 3.12 and 3.14 without installing anything.
- **Do not edit `dataset/` files to make a test pass.** If the data and a README disagree, fix the README or report the data problem in an issue.
- **Keep the CSV and JSON in sync.** Anything you document or test about one format should hold for the other.
- **No private material.** Do not add personal data, tokens, absolute local paths, cluster names or raw contributor histories to code, tests, issues or pull requests.
- **Keep pull requests small.** One issue per pull request is easiest to review.

## Opening a pull request

1. Pick an issue from the [good first issue list](https://github.com/MohamadAshrafSalama/oss4sg-llm-agents-dataset/issues?q=is%3Aissue%20is%3Aopen%20label%3A%22good%20first%20issue%22). Each one has a "First version" checklist and a "How to check" section. Treat those as the acceptance criteria.
2. Leave a short comment on the issue saying you are working on it, so two people do not do the same work.
3. Make the change on a branch, run the checks above and fill in the [pull request template](.github/PULL_REQUEST_TEMPLATE.md).
4. Put `Closes #N` in the pull request description.

A first-time contributor's CI run waits for a maintainer to approve it. That is normal, and it does not mean anything is wrong.
