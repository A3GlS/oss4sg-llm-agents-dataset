#!/bin/bash
#SBATCH --account=def-researchgroup
#SBATCH --job-name=study-oss4sg-summary
#SBATCH --cpus-per-task=2
#SBATCH --mem=8G
#SBATCH --time=06:00:00
set -euo pipefail
project='/opt/oss4sg-study'
run="$project/results/repository-collection/oss4sg-sequential-20261007-v2"
cd "$project"
export PYTHONUNBUFFERED=1
srun --cpu-bind=cores "$project/.venv-collection/bin/python" "$run/code/finalize_run.py" --run "$run" --workers 1
