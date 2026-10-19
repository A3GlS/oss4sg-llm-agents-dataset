#!/bin/bash
#SBATCH --account=def-researchgroup
#SBATCH --job-name=study-oss4sg-fingerprint
#SBATCH --cpus-per-task=4
#SBATCH --mem=64G
#SBATCH --time=24:00:00
set -euo pipefail
module load python/3.12.4
export PYTHONUNBUFFERED=1 OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MPLBACKEND=Agg
export MPLCONFIGDIR="$SLURM_TMPDIR/matplotlib"
mkdir -p "$MPLCONFIGDIR"
cd "$OSS4SG_FINGERPRINT_RUN/code"
runtime="$OSS4SG_FINGERPRINT_RUN/runtime"
if [ ! -x "$runtime/bin/python" ]; then
    python -m venv "$runtime"
fi
"$runtime/bin/python" -m pip install --prefer-binary -r scripts/fingerprint/requirements.txt
"$runtime/bin/python" -m pip freeze > "$OSS4SG_FINGERPRINT_RUN/dependencies.txt"
srun --cpu-bind=cores "$runtime/bin/python" scripts/fingerprint/server_cohort_job.py
