#!/bin/bash
#SBATCH --account=def-researchgroup
#SBATCH --job-name=study-oss4sg
#SBATCH --array=0-4%5
#SBATCH --cpus-per-task=2
#SBATCH --mem=8G
#SBATCH --time=24:00:00
set -euo pipefail
project='/opt/oss4sg-study'
run="$project/results/repository-collection/oss4sg-20261007-v1"
cd "$project"
export PYTHONUNBUFFERED=1
export OMP_NUM_THREADS=1
srun --cpu-bind=cores "$project/.venv-collection/bin/python" "$run/code/parallel_run.py" worker --run "$run" --index "$SLURM_ARRAY_TASK_ID"
