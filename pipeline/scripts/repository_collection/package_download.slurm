#!/bin/bash
#SBATCH --account=def-researchgroup
#SBATCH --job-name=study-oss4sg-395-download
#SBATCH --cpus-per-task=2
#SBATCH --mem=4G
#SBATCH --time=24:00:00
set -euo pipefail
export PYTHONUNBUFFERED=1 OMP_NUM_THREADS=1
python3 "$OSS4SG_PACKAGE_RUN/package_download.py"
