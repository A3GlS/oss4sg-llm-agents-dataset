# Dataset files

`projects.csv` and `projects.json` hold the same 359 projects. The CSV is the flat version for spreadsheets and pandas. The JSON adds the per-goal reasoning and the monthly commit history.

Snapshot: 19 October 2026.

## projects.csv

| Column | Meaning |
| --- | --- |
| `repository` | `owner/name` on GitHub, lower case |
| `url` | Repository URL |
| `assessed_commit` | Commit the agent looked at. Empty for 9 projects. |
| `category` | Topic area the project was found under, e.g. education, health, biodiversity |
| `sdgs` | Sustainable Development Goal numbers, separated by `;`. Empty for 9 projects. |
| `sdg_targets` | UN target numbers, separated by `;` |
| `about` | One-line description of the project |
| `rationale` | The agent's written reason for the decision. Empty for 25 projects. |
| `yes_votes`, `valid_votes` | Votes for "this is OSS4SG" out of the votes cast. Every project here has 5 of 5. |
| `human_review` | `pending` or `confirmed`. All are `pending` in this snapshot. |
| `commits`, `contributors`, `core_contributors`, `age_years` | Size of the project at measurement time |
| `core_contributor_share` | Share of contributors in the core group |
| `repeat_contributor_share` | Share of contributors with more than one commit |
| `recently_active_share` | Share of contributors active recently |
| `monthly_core_transition_rate` | Rate at which contributors enter the core group per month |
| `joining_rate`, `leaving_rate` | Average quarterly share of contributors who joined or left (91.25-day windows) |
| `gini` | Inequality of commits across contributors (0 = equal) |
| `bus_factor` | Commit-based bus factor |
| `measured_at` | When the commit history was read |

Community measures are empty when a project is too small or too young to measure. A project needs at least 10 commits and three contributors, and joining and leaving rates need at least one full quarter. That leaves 166 projects with the structural measures, 198 with joining and leaving rates, and 124 with a core transition rate.

## projects.json

Same projects, with these extra fields:

- `goal_rationales`: the reason given for each SDG
- `review.automated.rule`: the voting rule that was applied
- `history.monthly`: commits per month, for the 241 projects whose history was saved
- `summary`: the short text shown on the website

Contributor names are left out on purpose.
