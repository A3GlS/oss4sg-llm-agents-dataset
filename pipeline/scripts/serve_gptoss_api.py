#!/usr/bin/env python3
"""Start the private GPT-OSS server inside its Slurm allocation."""
import importlib.metadata
import json
import os
import socket
import stat
import sys
from datetime import datetime, timezone
from pathlib import Path
from llm_config import load_profile

profile = load_profile()
port = int(os.environ.get("OSS4SG_MODEL_PORT", "8000"))

PROJECT = Path("/opt/oss4sg-study")
MODEL = "/opt/oss4sg-study/models/hf-cache/hub/models--openai--gpt-oss-120b/snapshots/" + profile["model_snapshot"]
KEY_FILE = Path("/global/home/researchuser/.config/study-model-api/api-key")

if not os.environ.get("SLURM_JOB_ID"):
    raise SystemExit("This server must run inside a Slurm allocation.")
key_stat = KEY_FILE.stat()
if key_stat.st_uid != os.getuid() or stat.S_IMODE(key_stat.st_mode) & 0o077:
    raise SystemExit("The API key file must be owned by this user and private.")
key = KEY_FILE.read_text().strip()
if len(key) < 32 or any(c.isspace() for c in key):
    raise SystemExit("The API key file contains an invalid key.")

args = [
    sys.executable, "-m", "vllm.entrypoints.openai.api_server",
    "--model", MODEL, "--served-model-name", profile["model"],
    "--host", "127.0.0.1", "--port", str(port),
    "--tensor-parallel-size", str(profile["tensor_parallel_size"]), "--pipeline-parallel-size", "1",
    "--dtype", "bfloat16", "--kv-cache-dtype", "auto",
    "--max-model-len", str(profile["context_tokens"]), "--gpu-memory-utilization", str(profile["gpu_memory_utilization"]),
    "--max-num-seqs", str(profile["max_active_sequences"]), "--max-num-batched-tokens", str(profile["max_batched_tokens"]),
    "--enable-chunked-prefill", "--no-enable-prefix-caching",
    "--max-cudagraph-capture-size", str(profile["max_cudagraph_capture_size"]),
    "--reasoning-parser", "openai_gptoss",
    "--enable-auto-tool-choice", "--tool-call-parser", "openai",
    "--generation-config", "vllm",
    "--no-enable-log-requests", "--disable-uvicorn-access-log", "--seed", "0",
]
versions = {}
for name in ("vllm", "torch", "transformers", "triton", "openai-harmony"):
    versions[name] = importlib.metadata.version(name)
template_hashes = {}
for name in ('config.json', 'tokenizer_config.json', 'chat_template.jinja'):
    path = Path(MODEL)/name
    if path.exists(): template_hashes[name] = __import__('hashlib').sha256(path.read_bytes()).hexdigest()
package = importlib.metadata.distribution('vllm')
for name in package.files or []:
    if str(name).endswith('.py') and ('harmony' in str(name) or 'gpt_oss' in str(name)):
        template_hashes[str(name)] = __import__('hashlib').sha256(package.locate_file(name).read_bytes()).hexdigest()
metadata = {
    "created_utc": datetime.now(timezone.utc).isoformat(),
    "job_id": os.environ["SLURM_JOB_ID"], "hostname": socket.gethostname(),
    "python_version": sys.version.split()[0], "versions": versions,
    "model_snapshot": MODEL, "served_model_name": profile["model"],
    "bind": f"127.0.0.1:{port}", "authentication": "VLLM_API_KEY from private file",
    "context_tokens": profile["context_tokens"], "max_active_sequences": profile["max_active_sequences"],
    "tensor_parallel_size": profile["tensor_parallel_size"], "gpu_memory_utilization": profile["gpu_memory_utilization"],
    "max_batched_tokens": profile["max_batched_tokens"], "max_cudagraph_capture_size": profile["max_cudagraph_capture_size"],
    "reasoning_parser": "openai_gptoss", "tool_call_parser": "openai",
    "auto_tool_choice": True, "prefix_caching": False,
    "request_logging": False, "output_logging": False, "access_logging": False,
    "argv_without_secrets": args, "profile": profile, "template_source_sha256": template_hashes,
    "harmony_date": profile["harmony_date"],
    "prompt_template_sha256": __import__("hashlib").sha256((Path(MODEL)/"chat_template.jinja").read_bytes()).hexdigest() if (Path(MODEL)/"chat_template.jinja").exists() else None,
}
out = Path(os.environ.get("OSS4SG_RUNTIME_DIR", str(PROJECT / "results"))) / f"gptoss_api_{os.environ['SLURM_JOB_ID']}_runtime.json"
out.write_text(json.dumps(metadata, indent=2) + "\n")
env = os.environ.copy()
env.update(VLLM_SYSTEM_START_DATE=profile["harmony_date"], VLLM_API_KEY=key, VLLM_LOGGING_LEVEL="INFO",
           VLLM_DEBUG_LOG_API_SERVER_RESPONSE="False", VLLM_NO_USAGE_STATS="1",
           VLLM_DO_NOT_TRACK="1")
print(f"[api] Launching loopback server; runtime metadata: {out}", flush=True)
os.execvpe(sys.executable, args, env)
