#!/bin/bash
set -euo pipefail
cd '/opt/oss4sg-study'
'/opt/oss4sg-study/.venv-collection/bin/python' '/opt/oss4sg-study/scripts/repository_collection/smoke.py' --output '/opt/oss4sg-study/results/repository-collection/smoke-20261007-v1' --scratch '/opt/oss4sg-study/repository-collection/smoke-20261007-v1'
