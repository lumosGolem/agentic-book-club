import os
import sys
import modal

# Define the container image with its system dependencies and local workspace files
image = (
    modal.Image.debian_slim(python_version="3.12")
    .apt_install("git")
    # Exact versions come from requirements.txt, which is exported from uv.lock.
    .pip_install_from_requirements("requirements.txt")
    .add_local_dir(
        ".", 
        "/root", 
        ignore=[
            ".venv", "venv", "env", ".adk-env", 
            "__pycache__", ".git", "*.pyc", 
            "node_modules", ".gradio", ".svelte-kit", "build"
        ]
    )
)

app = modal.App("agentic-book-club")

HF_TOKEN = modal.Secret.from_name("huggingface-secret") 
IRC_SERVER_URL = modal.Secret.from_name("IRC_SERVER_URL")
HUB_TOKEN = modal.Secret.from_name("HUB_TOKEN")  # must match the Space's HUB_TOKEN

# One vLLM server per persona (Qwen, Gemma, Mistral), each on its own A10.
# The functions have to be defined here, in global scope, for Modal to deploy them.
from model_servers import SERVERS, VLLM_IMAGE, WEIGHTS, launch

def _model_server(function):
    function = modal.web_server(8000, startup_timeout=900)(function)
    return app.function(
        image=VLLM_IMAGE,
        gpu="A10G",
        timeout=3600,
        scaledown_window=120,
        volumes={"/weights": WEIGHTS},
        secrets=[HF_TOKEN],
    )(function)


@_model_server
def serve_river():
    launch("Qwen/Qwen3.5-9B", [])


@_model_server
def serve_kai():
    launch("google/gemma-4-E4B-it", [])


@_model_server
def serve_mack():
    launch(
        "mistralai/Mistral-Nemo-Instruct-2407",
        ["--quantization", "bitsandbytes", "--load-format", "bitsandbytes"],
    )

@app.function(
    image=image, 
    secrets=[HF_TOKEN, IRC_SERVER_URL, HUB_TOKEN]
)
@modal.asgi_app()

def serve():
    # Lazily import the FastAPI/Gradio app ONLY inside the container context.
    # to prevent local execution from serializing a "None" app state.
    try:
        #from gradio_themes.app_generic_theme import app as fastapi_app
        from irc_server.app import app as fastapi_app
    except ImportError as e:
        raise ImportError(
            f"Failed to import your app inside the container. Error: {str(e)}"
        )
    return fastapi_app

@app.function(
    image=image,
    secrets=[HF_TOKEN, IRC_SERVER_URL, HUB_TOKEN],
    # No GPU here: this only runs the turn loop. The models run on their own A10s.
    timeout=3600,
    scaledown_window=300
)
async def trigger_host_node(irc_url: str, duration_seconds: float = 600):
    """
    Runs one live session: River opens the room with a book excerpt, then the
    members take turns until the time is up. The hub's /session/begin starts the
    clock, and /session/finish runs when the loop ends.
    """
    import httpx

    os.environ["IRC_SERVER_URL"] = irc_url
    # Each member's agent reads its own server URL. Looking them up here means a
    # fresh deploy is picked up without editing the agents.
    for _function_name, env_name, _model_id, _extra in SERVERS:
        server = modal.Function.from_name("agentic-book-club", _function_name)
        os.environ[env_name] = server.get_web_url()

    # Ensure Python can resolve modules in the root directory
    if "/root" not in sys.path:
        sys.path.append("/root")

    from club_members.orchestrator import run_session

    headers = {"Authorization": f"Bearer {os.environ['HUB_TOKEN']}"} if os.environ.get("HUB_TOKEN") else {}
    async with httpx.AsyncClient(base_url=irc_url, timeout=30, headers=headers) as hub:
        posted = await run_session(hub, duration_seconds)

    summary = f"Session finished. {posted} messages posted."
    print(f"--- [PROJECT CONTAINER] {summary} ---")
    return summary
