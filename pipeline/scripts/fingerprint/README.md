# OSS4SG fingerprint pipeline

One collector-shaped input → 19 named analyses → project measurements, cohort
summaries, reusable reference scales, scientific figures, and local project pages.
The server is not needed to run this pipeline.

## Run locally

Give it a public GitHub project link and an output folder:

```bash
.venv-fingerprint/bin/python -m scripts.fingerprint run \
  --repository https://github.com/owner/project \
  --group predicted_OSS4SG \
  --output output/fingerprint/my-project \
  --reference output/fingerprint/local-demo/results/reference.json
```

This command clones, extracts, deletes the successful temporary clone, analyzes,
checks the computed arithmetic, and generates the project report. The compressed
export remains under the output's `exports/` folder. Repeat `--repository` to
process several projects sequentially. `owner/project` is also accepted. A group
defaults to `unlabeled`; `predicted_OSS4SG` is not reference ground truth.
Without `--reference`, a reference is fitted from the supplied roster, with its
size shown explicitly. A single project cannot provide meaningful cohort ranges
or estimate a two-group Cox model.

From the project root, use Python 3.12 or later:

```bash
python3 -m venv .venv-fingerprint
.venv-fingerprint/bin/python -m pip install -r scripts/fingerprint/requirements.txt -r scripts/repository_collection/requirements.txt
.venv-fingerprint/bin/python -m scripts.fingerprint run \
  --projects output/fingerprint/local-demo/projects.json \
  --exports output/fingerprint/local-demo/exports \
  --scratch output/fingerprint/local-demo/scratch \
  --output output/fingerprint/local-demo/results \
  --collect
```

`--collect` invokes the unchanged repository collector sequentially: clone →
extract → save → delete successful temporary clone → next repository. Existing
matching exports are reused. Failed collection attempts remain available under
scratch; the remaining projects continue. No export verifier is invoked.
Omit `--collect` to analyze existing exports directly.

The four local demonstration exports already exist. The command above can be
rerun without downloading them again. Open `output/fingerprint/local-demo/results/index.html`
after it finishes. PNG and SVG figures are saved alongside the tables.

The project list is JSON or CSV:

```json
[
  {"repository": "owner/project", "group": "OSS4SG", "label_provenance": "source and labeling decision"},
  {"repository": "owner/comparison", "group": "conventional_OSS", "label_provenance": "source-list membership"}
]
```

`--projects` restricts the roster and assigns groups. `--labels` assigns groups
without restricting the input roster. Missing labels become `unlabeled`.
Use `predicted_OSS4SG` for newly classified candidates; do not relabel these as
reference ground truth. The recognized reference/Cox groups are `OSS4SG` and
`conventional_OSS`. Membership in the conventional source list does not prove
absence of social-good purpose.

Repository labels and explicitly supplied URLs must identify the same project;
duplicate labels and malformed links are rejected before collection.

## Input contract

The collector's `manifest.json`, `commits.csv.gz`, `files.csv.gz`,
`comments.csv.gz`, and referenced compressed raw blobs are the common input.
Commit IDs are deduplicated; author emails are normalized, with a normalized-name
fallback when email is absent. Bots and post-cutoff commits are excluded, with
counts recorded. Names are not matched across different email addresses by ML.
All exported branch/tag history is used, including merges.

GitHub requests are limited to aggregate stars, forks, subscribers, issue counts,
and PR counts. Existing `GH_TOKEN`, `GITHUB_TOKEN`, or `gh auth token` enables a
single GraphQL totals query per project; otherwise the fallback uses repository
metadata and five search-count requests. Tokens are never saved in results.
Responses are cached; `--refresh-github` refreshes them and `--offline` forbids
requests. Missing/rate-limited totals remain null with their errors recorded.
Closed PR totals include merged PRs; merged totals are also reported separately.

`--cutoff 2026-10-08T00:00:00Z` gives every repository the same commit observation
cutoff. Without it, each export timestamp is used. A historical cutoff does not
backdate the HEAD source snapshot or GitHub totals; their dates/commit are saved.
Do not interpret these as historical source measurements.

For an eventual corpus run, the same interface accepts `--index /path/to/corpus-index.csv`
instead of `--exports`. It reads exported rows' `path`, `export_path`, or
`output_path`, including reused exports from older run directories. Paths must be
accessible on the machine running the analysis. This does not access or change
the server by itself.
Relative export paths in an index are resolved against the index's directory;
failed/unattempted rows are skipped.

## The 19 outputs

Every project receives `projects/<repository-key>/analyses/01.json` through
`19.json`. Each file contains its name, input provenance, method, status, reason,
and output. Status can be available, partial, unavailable, or proxy. An unavailable
analysis is retained as an explicit result, rather than omitted or replaced by zero.

| ID | Analysis | Input beyond shared preprocessing | Output |
| --- | --- | --- | --- |
| 01 | Popularity | Cached GitHub totals | Stars, forks, subscribers |
| 02 | Activity | Commits + GitHub totals | Commit count; open/closed issues and PRs; merged PRs |
| 03 | Community | Commit identities | Contributors; 80% core set count and share |
| 04 | Commit messages | Full messages | Mean stripped message length in Unicode characters |
| 05 | Current source | HEAD blobs and comment spans | Source/code/comment/README sizes and coverage gaps |
| 06 | Contributor overlap | Other supplied repositories | Within/between group overlap; cohort sensitivity at 1/5/10 commits |
| 07 | Joining/leaving | Identity first/last dates | Monthly rolling three-month rates and counts |
| 08 | Stability | 07 + common thresholds | Four quadrants; sticky and magnetic flags |
| 09 | Lifecycle retention | 07 + seven-year history | Early/middle/late join, departure and retention values |
| 10 | Annual activity | Commit dates + core membership | 366-bin core/casual day-of-year arrays |
| 11 | Weekend activity | Commit dates + core membership | UTC weekend counts and shares |
| 12 | Inequality | Contributor commit counts | Gini coefficient |
| 13 | Bus factor | Contributor commit counts | Smallest set reaching 50% of commits |
| 14 | One-time participation | Contributor commit counts | Exactly-one-commit count and share |
| 15 | Recent participation | Last dates + cutoff | Contributors active in preceding 90 days and share |
| 16 | Newcomer transitions | Weekly cumulative commits | New core entrants / prior contributors, including zero-event weeks |
| 17 | Time to core | 16 + censoring | Kaplan–Meier curve, events, median when estimable |
| 18 | Adjusted comparison | Eligible contributors in both reference groups | Log-rank, Cox group/commit-count coefficients, PH diagnostics |
| 19 | Affiliation proxy | Author email domains | Personal/anonymous, academic, unknown and nonpersonal domain shares |

Overlap and adjusted comparisons are cohort analyses. A single-project input
still emits their files and explains the missing comparison population. Frozen
radar references do not retain contributor identities or survival records, so
they cannot replace the original cohort for these analyses.

## Combined outputs and reference reuse

`project-metrics.csv` contains each project's measurements. `group-summary.csv`
and `.json` contain means, medians, quartiles, minima/maxima and eligible n for
each measure. `comparisons.csv` contains two-sided Mann–Whitney U, Cliff's delta,
and Bonferroni correction within each pair's metric family. Spearman results are
in `group-summary.json`. Missing values are excluded, with n retained.

`stability-profiles.json` contains quadrant counts and sticky/magnetic shares.
`lifecycle-comparison.json` contains stage/group summaries and the original local
recursive ANOVA rankings, pooling the six ecosystem-by-stage groups jointly.
`survival-comparison.json` contains the shared adjusted
analysis, including any failure to estimate it.

`correlations.csv` includes pairwise sample sizes and Bonferroni-adjusted p values.
`contributor-comparisons.csv` isolates contributor-count comparisons.
`normalization.csv` keeps the code-character denominator, count-per-code-character
measures and bus-factor/contributor ratio. `paper-eligibility.csv` reports the
original selection criteria (10 contributors, 500 commits, 50 closed PRs,
over one year of observation age and activity within the last year), including
unknown PR counts. It reports eligibility without removing projects silently.

The paper's two planned figure families are generated under `figures/`:

- `stability-quadrants.{svg,png}`: fixed common joining/departure thresholds;
  KDE contours are added only when enough nondegenerate observations exist.
- `fingerprint-radar.{svg,png}`: project medians for five axes: core contributor
  share, repeat contributor share, recently active share, commit equality, and
  commit-based bus factor. These are descriptive dimensions, not a quality score.

The reference stores pooled 5th/95th percentile bounds, group distributions,
repository roster and stability thresholds. New projects reuse these bounds;
they never refit the scale. Values outside the bounds are clipped; constant axes
plot at 0.5. Actual unscaled values remain in the tables. Reference groups are
fitted from the supplied labeled reference repositories, falling back to the
supplied roster when none are labeled.

```bash
.venv-fingerprint/bin/python -m scripts.fingerprint run \
  --exports /path/to/new-project-export \
  --output output/fingerprint/new-project \
  --reference output/fingerprint/local-demo/results/reference.json
```

The local HTML includes project radar/activity plots, all scalar measurements,
and links to all 19 analyses. It is a local results viewer, not a deployed
certificate service. Detailed research JSON retains contributor-level derived
records. Publication of those files is a separate decision.

The dashboard also includes:

- A searchable project directory and sortable project-versus-reference tables.
- A highlighted project star against reference stability points, medians and
  Q1–Q3 rectangles. These rectangles are descriptive ranges, not confidence regions.
- Recalculated early/middle/late retention with peer medians/IQR and eligible n.
- A separately labeled **reference-relative maturity** band. Current age is time
  since the first observed commit at cutoff. Early is below reference Q1, late is
  above Q3, and middle is between them; thresholds require at least two reference
  ages and remain frozen for new projects. Fewer than ten ages is flagged exploratory.
  This is an operational age comparison, not a prediction of total project lifetime.
- Annual core/casual patterns, contribution concentration, participation shares,
  newcomer transitions, Kaplan–Meier curves with 95% intervals, source/affiliation
  signals, metric distributions, correlation heatmaps and Cox coefficient plots.

Eight cohort figure families and seven per-project families are exported in
both SVG and PNG. Each project retains `reference-comparison.json`, with mean,
median, quartiles, n and empirical midrank percentile for each comparable metric.
The same repository is omitted from its own peer table and stability ranges.
Radar normalization still uses the full frozen fit so new projects cannot change
its bounds. A schema-1 reference supports legacy radar comparisons; the added
maturity/peer context requires a newly fitted schema-2 reference.

To regenerate figures and HTML from saved derived results, with no cloning,
GitHub requests or raw-export reads:

```bash
.venv-fingerprint/bin/python -m scripts.fingerprint render \
  --output output/fingerprint/local-demo/results
```

For a large corpus, `run ... --no-plots` saves all analyses and reference data
first; `render` can generate the complete presentation afterward. `render.json`
records this separate presentation step. Existing run output directories should
be used for the same roster; use a fresh output directory when changing the study
roster to keep old project folders separate.

## Original methods and explicit differences

Exact source paths/functions and definition differences are saved in `run.json`.

- Core is the minimum descending-count set reaching 80% of commits. Ties use
  stable lexical identity ordering. The exact-50% bus-factor off-by-one in the
  original script is corrected.
- Stability retains first-to-last active spans, monthly three-month windows,
  150-day departure follow-up, and original fixed join/leave thresholds
  0.182/0.164. Both average rates use mature windows. Incomplete current windows
  and windows without full departure follow-up cannot lower the departure average.
- Lifecycle follows the paper's within-project age quartiles, eligible at seven
  years, with `(join−leave)/(join+leave)` retention. Conflicting fixed 7/3/3-year
  and across-repository quartiles in original scripts are documented. Adjacent
  quarter contributor overlap is separate and is not called the paper's retention.
- The original lifecycle helper named `scott_knott` is a recursive one-way ANOVA
  splitter. Its port is labeled as such; it is **not canonical Scott–Knott ESD**.
  Both original callers rank all six ecosystem-by-stage groups jointly. One
  recreation also changes the ratio to `join/(join+leave)`; this pipeline retains
  the other script's paper-retention formula and records that disagreement.
- Weekly core membership is recomputed cumulatively; contributors first entering
  core in the first 12 project weeks are excluded from newcomer success analyses.
  Original monthly/v2 exclusions differ and are recorded. Censored time ends at
  the cutoff. Core assessment is at week end, capped at cutoff.
- Active participation uses 90 days before observation cutoff, rather than 90
  days before the project's last commit. Annual dates use a leap calendar, and
  weekends use UTC rather than local author time.
- Source metrics use saved HEAD text/comment spans, not SciTools Understand.
  Parser gaps are reported. Snapshot MB is **not Git repository disk size**.
  Raw units and explicitly named count-per-code-character counterparts are saved;
  ratios are not divided by code size again.
- Corporate participation is a limited email-domain proxy, not confirmed
  employment. The original owner-list implementation and paper description differ.
- The original papers' selection filters are not applied automatically. Those
  papers used minimum contributors/commits/closed PRs, age and recent activity.
  A convenience sample or unfiltered corpus must not be described as a replication
  of their filtered population. Choose a comparable roster for the final paper.
- Cox is unpenalized and controls total individual commits. It reports convergence
  failure without inventing a result; it does not adjust standard errors for
  repository clustering. Total commits is a retrospective covariate, not a
  causal early-career explanation.

The pipeline recreates the **feasible analyses and documented definitions**;
conflicting source variants prevent a blanket claim of bit-for-bit replication.
Diff/churn analyses, detailed issue/PR/review trajectories, ML behavior prediction,
pathway clustering, and historical code-quality analyses are outside this input
contract and are not disguised as part of these 19 outputs.

Community similarity provides supporting descriptive evidence. It cannot by
itself establish SDG relevance or validate an OSS4SG classification.

## Checks and receipts

```bash
.venv-fingerprint/bin/python -m unittest discover -s scripts/fingerprint -t . -v
```

These small semantic tests cover identities/bots/cutoff, UTF-8 comment byte spans,
core/bus-factor/Gini arithmetic, transition timing and startup exclusions,
departure censoring/window boundaries, lifecycle stages, common reference reuse,
overlap, GitHub totals, KM censoring, an estimable Cox fit, and one-input/19-output
CLI behavior. They do not reread or verify a collected corpus.

Every analysis run also saves `analysis-checks.json`: in-memory consistency checks
of commit/contributor/core totals, annual bin totals, weekend counts, first-time
transitions, censoring durations, valid ratios, GitHub integer totals and source
size. These checks do not reload the exported CSVs/blobs or invoke the collector
verifier. An arithmetic failure makes the run partial with a nonzero exit code.
They complement hand-calculated fixture tests rather than proving semantic
correctness by themselves.

The synthetic integration fixture exercises **all 19** contracts with nonmissing
counts, source normalization, seven-year lifecycle eligibility, transitions and
an estimable Cox model. It is deliberately separate under
`output/fingerprint/synthetic-functional/`; none of those numbers are study data.

`run.json` records dependency versions, code hashes, cutoffs, methods, exclusions
and failures. `collection.json` records collector subprocess receipts.
