"""The three model servers the personas call.

main.py turns each `serve_*` function into a Modal web server on its own A10G.
vLLM listens on port 8000 with an OpenAI-compatible API, which EndpointModel
calls. Weights are cached on a Volume so the second session does not download
them again.

    River  Qwen/Qwen3-4B-Instruct-2507             4B, about 8 GB, fits easily
    Kai    google/gemma-4-E4B-it                   about 8B, fits easily
    Mack   mistralai/Mistral-7B-Instruct-v0.3      7B, about 14.5 GB in bf16
"""

import modal

# Shared by all three servers. The first start downloads; later starts read from here.
WEIGHTS = modal.Volume.from_name("book-club-model-weights", create_if_missing=True)

VLLM_IMAGE = (
    modal.Image.debian_slim(python_version="3.14")
    # Every package is pinned by hash in modal-requirements.txt; pip rejects anything that differs.
    .pip_install_from_requirements(
        "modal-requirements.txt",
        extra_options="--require-hashes --no-deps --only-binary=:all:",
    )
    .env({"HF_XET_HIGH_PERFORMANCE": "1", "HF_HOME": "/weights"})
    .add_local_python_source("model_servers")
)

# (function name, env var the agent reads, model id, extra vLLM arguments)
# Every server needs a tool-call parser: launch() turns on auto tool choice.
SERVERS = [
    (
        "serve_river",
        "RIVER_MODEL_URL",
        "Qwen/Qwen3-4B-Instruct-2507",
        ["--tool-call-parser", "hermes"],
    ),
    (
        "serve_kai",
        "KAI_MODEL_URL",
        "google/gemma-4-E4B-it",
        ["--tool-call-parser", "gemma4"],
    ),
    (
        "serve_mack",
        "MACK_MODEL_URL",
        "mistralai/Mistral-7B-Instruct-v0.3",
        [
            "--tokenizer-mode", "mistral",
            "--config-format", "mistral",
            "--load-format", "mistral",
            "--tool-call-parser", "mistral",
        ],
    ),
]


def launch(model_id: str, extra: list[str]) -> None:
    """Starts vLLM in the background. Modal keeps the container to serve the port."""
    import os
    import subprocess

    api_key = os.environ.get("MODEL_API_KEY")
    if not api_key:
        # Never start an open server: anyone who found the URL could spend the credit.
        raise RuntimeError("MODEL_API_KEY is not set; refusing to start an unauthenticated model server.")

    subprocess.Popen([
        "vllm", "serve", model_id,
        "--host", "0.0.0.0",
        "--port", "8000",
        "--api-key", api_key,
        "--enable-auto-tool-choice",
        # The club only ever sends a passage plus a few messages.
        "--max-model-len", "8192",
        "--gpu-memory-utilization", "0.90",
        *extra,
    ])