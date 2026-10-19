#!/bin/bash
#SBATCH --account=def-researchgroup
#SBATCH --job-name=study-oss4sg-extract
#SBATCH --cpus-per-task=2
#SBATCH --mem=8G
#SBATCH --time=24:00:00
set -uo pipefail
project='/opt/oss4sg-study'
run="$project/results/repository-collection/oss4sg-sequential-20261007-v3"
export PYTHONUNBUFFERED=1 OMP_NUM_THREADS=1
srun --cpu-bind=cores "$project/.venv-collection/bin/python" "$run/code/parallel_run.py" worker --run "$run" --index 0
collection_exit=$?
srun --cpu-bind=cores "$project/.venv-collection/bin/python" "$run/code/finalize_run.py" --run "$run" --workers 1
summary_exit=$?
if [ "$collection_exit" -ne 0 ]; then exit "$collection_exit"; fi
exit "$summary_exit"
