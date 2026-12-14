#!/bin/bash
#SBATCH --account=def-researchgroup
#SBATCH --job-name=study-oss4sg-single
#SBATCH --cpus-per-task=2
#SBATCH --mem=8G
#SBATCH --time=24:00:00
set -euo pipefail
project='/opt/oss4sg-study'
run="$project/results/repository-collection/oss4sg-sequential-20261007-v2"
code="$project/results/repository-collection/code-20261007-v2"
cd "$project"
export PYTHONUNBUFFERED=1
export OMP_NUM_THREADS=1
srun --cpu-bind=cores "$project/.venv-collection/bin/python" -m unittest discover \
  -s "$code" -p 'test_*.py' -v \
  > "$project/logs/oss4sg-sequential-20261007-v2-server-tests.txt" 2>&1
srun --cpu-bind=cores "$project/.venv-collection/bin/python" "$code/parallel_run.py" prepare \
  --source "$project/results/repository-collection/input-manifest-20261007" \
  --run "$run" \
  --scratch '/opt/oss4sg-study/repository-collection/oss4sg-sequential-20261007-v2' \
  --workers 1 \
  --sizes "$project/results/repository-collection/oss4sg-sizes-20261007/sizes.csv" \
  --reuse-run "$project/results/repository-collection/oss4sg-20261007-v1"
cp -a "$code" "$run/code"
srun --cpu-bind=cores "$project/.venv-collection/bin/python" "$run/code/parallel_run.py" worker --run "$run" --index 0
