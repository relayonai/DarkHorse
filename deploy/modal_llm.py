"""Serve an open-source LLM for the DarkHorse agents on Modal, with vLLM's OpenAI-compatible API.

One-time setup (on your computer):
    pip install modal
    modal setup                                                     # log in to Modal
    modal secret create darkhorse-llm-key VLLM_API_KEY=<make-up-a-long-random-string>
    modal deploy deploy/modal_llm.py                               # prints the endpoint URL

Then point the pipeline at it (config/pipeline.yaml: agents.provider: open_model):
    LLM_BASE_URL=https://<your-workspace>--darkhorse-llm-serve.modal.run/v1
    LLM_API_KEY=<the same random string>

Smoke test:
    curl $LLM_BASE_URL/models -H "Authorization: Bearer $LLM_API_KEY"

Cost: you pay for GPU time while a container is up. It scales to zero after SCALEDOWN_MINUTES idle; the
first request after that waits for a cold start (loading the model takes a few minutes on first deploy,
less once the weights are cached in the volume).
"""
import subprocess

import modal

# Model choice: an Apache-2.0 model with solid JSON and tool calling that fits on one 80 GB GPU.
# Swap in another Hugging Face model id if you prefer (check its licence, size and vLLM tool parser).
MODEL_ID = "Qwen/Qwen3-32B"
SERVED_NAME = "darkhorse"          # what config/pipeline.yaml calls the model (open_model.model)
GPU = "H100"                       # 80 GB; "A100-80GB" also works for a 32B model
MAX_MODEL_LEN = 32768              # system prompt + context JSON + answer fit comfortably
TOOL_PARSER = "hermes"             # Qwen-family tool-call format
SCALEDOWN_MINUTES = 15
VLLM_VERSION = "0.35.0"

image = (
    modal.Image.debian_slim(python_version="3.12")
    .uv_pip_install(f"vllm=={VLLM_VERSION}", "huggingface_hub[hf_transfer]")
    .env({"HF_HUB_ENABLE_HF_TRANSFER": "1"})
)
hf_cache = modal.Volume.from_name("darkhorse-hf-cache", create_if_missing=True)
vllm_cache = modal.Volume.from_name("darkhorse-vllm-cache", create_if_missing=True)

app = modal.App("darkhorse-llm")


@app.function(
    image=image,
    gpu=GPU,
    scaledown_window=SCALEDOWN_MINUTES * 60,
    timeout=60 * 60,
    volumes={"/root/.cache/huggingface": hf_cache, "/root/.cache/vllm": vllm_cache},
    secrets=[modal.Secret.from_name("darkhorse-llm-key")],   # provides VLLM_API_KEY
)
@modal.concurrent(max_inputs=16)
@modal.web_server(port=8000, startup_timeout=20 * 60)
def serve():
    cmd = [
        "vllm", "serve", MODEL_ID,
        "--served-model-name", SERVED_NAME,
        "--host", "0.0.0.0", "--port", "8000",
        "--max-model-len", str(MAX_MODEL_LEN),
        "--enable-auto-tool-choice", "--tool-call-parser", TOOL_PARSER,
        "--api-key", "$VLLM_API_KEY",                  # every request needs Authorization: Bearer <key>
    ]
    subprocess.Popen(" ".join(cmd), shell=True)
