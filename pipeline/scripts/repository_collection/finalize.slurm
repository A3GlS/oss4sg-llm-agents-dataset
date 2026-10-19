#!/bin/bash
#SBATCH --account=def-researchgroup
#SBATCH --job-name=study-oss4sg-check
#SBATCH --cpus-per-task=5
#SBATCH --mem=16G
#SBATCH --time=06:00:00
set -euo pipefail
project='/opt/oss4sg-study'
run="$project/results/repository-collection/oss4sg-20261007-v1"
cd "$project"
export PYTHONUNBUFFERED=1
srun --cpu-bind=cores "$project/.venv-collection/bin/python" "$run/code/finalize_run.py" --run "$run" --workers 5
