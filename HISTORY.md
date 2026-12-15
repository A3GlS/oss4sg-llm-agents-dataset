# Project history

The repository went public on 14 December 2026 with a dataset captured on 19 October. The dates below come from research run logs, saved source files and the website’s Git history. The three October commits in this repository were reconstructed on 14 December from saved development snapshots. Each one holds only files that are byte-identical to files in the snapshot of that date, placed at their published paths. Their author dates are the snapshot times and their commit dates are 14 December.

## Earlier work this project builds on

The community measures in this pipeline are ports of analysis scripts from our earlier OSS4SG studies. Each study has its own public repository.

| Repository | On GitHub since | Study | What this pipeline takes from it |
| --- | --- | --- | --- |
| [oss4sg-community-analysis](https://github.com/MohamadAshrafSalama/oss4sg-community-analysis) | 16 May 2026 | Community and coding patterns in OSS4SG and conventional open source (ICSE 2026) | The joining and leaving thresholds (0.182 and 0.164), the lifecycle stages and the retention ratio in [stability.py](pipeline/scripts/fingerprint/stability.py). |
| [oss-newcomer-transitions](https://github.com/MohamadAshrafSalama/oss-newcomer-transitions) | 16 May 2026 | Newcomer-to-core transitions in OSS and OSS4SG (EASE 2026) | The core contributor, Gini, bus factor, weekly transition and time-to-core measures in [community.py](pipeline/scripts/fingerprint/community.py). |
| [oss4sg-thesis-replication](https://github.com/MohamadAshrafSalama/oss4sg-thesis-replication) | 28 July 2026 | MASc thesis that brings the studies together (Queen’s University, 2026) | The same stability analysis and thresholds, organised by thesis chapter. |

Where a port differs from the original script, the [measures guide](pipeline/scripts/fingerprint/README.md) records the difference. One example is the bus factor, where an off-by-one in the original script is corrected.

## Research milestones

| Date (UTC) | Milestone |
| --- | --- |
| 7 October 2026 | Collection began for a reference group of 435 repositories from an earlier OSS4SG list. We used this group to evaluate the method separately from the 359 projects in the published dataset. |
| 8 October 2026 | The first batch of community measures was available for the reference group. |
| 13 October 2026 | The voting stage completed a single-project trial. |
| 15 October 2026 | The evaluation run ended for eligible repositories. A source snapshot contains 45 files that match the published pipeline at the same paths. |
| 18 October 2026 | The same-path count reached 55, including the [voting rules](pipeline/scripts/sdg_voting.py), [assessment controller](pipeline/scripts/repo_assessment/pipeline.py) and [prompts](pipeline/scripts/repo_assessment_resources/prompts.py). |
| 19 October 2026 | The discovery snapshot recorded 359 projects. Of these, 350 had at least one Sustainable Development Goal label. All 359 awaited human review. |
| 20 October 2026 | The [project website](https://oss4sg.tunedtiger1024.chatgpt.site/) recorded the dataset in its own Git repository. |

## How the October files became the public release

**Pipeline.** The 19 October source snapshot contains byte-for-byte matches for 96 of the 107 pipeline files in the [initial import](https://github.com/MohamadAshrafSalama/oss4sg-llm-agents-dataset/tree/64fa1d5/pipeline), including 41 stored under different paths. Replaying the publication edits on the archived research package reproduces 10 more files. Those edits include removing cluster-specific run notes and revising instructions. The remaining file is the [public setup guide](pipeline/README.md).

**Dataset.** Rebuilding the [CSV](dataset/projects.csv) from the website’s October data produces an identical file. To reproduce the [JSON](dataset/projects.json), keep only monthly commit counts in each available history. This removes contributor names and other details from the histories of 241 projects. The [data dictionary](dataset/README.md) describes the published fields.

## Repository history

| Date | Change |
| --- | --- |
| 15 October 2026 | 45 pipeline files from the first snapshot: community measures, repository collection and assessment (`81b393f`). |
| 18 October 2026 | 15 more pipeline files, including SDG voting and mining scripts, plus the data license (`1b97edc`). |
| 19 October 2026 | 36 more files, including the virtual machine tooling and the model service (`7c65866`). |
| 14 December 2026 | Published the October dataset snapshot, licenses and issue forms (`fc9c9c7`). |
| 14 December 2026 | Published the 11 remaining pipeline files and the README (`64fa1d5`). |
| 14 December 2026 | Added this history page. |
| 14 December 2026 | Imported the code and the 102 commits of [oss4sg-community-analysis](https://github.com/MohamadAshrafSalama/oss4sg-community-analysis), dated 5 August 2024 to 13 January 2026, into [earlier-studies/community-analysis](earlier-studies/community-analysis/). The commits are unchanged and keep the hashes they have in that repository. |
| 14 December 2026 | Added offline checks for the snapshot and pipeline, enforced pinned revisions during comparisons, and fixed prompt variants. The published dataset stayed unchanged. |
