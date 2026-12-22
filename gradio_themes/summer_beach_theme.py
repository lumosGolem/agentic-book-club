import os
import datetime
import logging
import secrets
import threading  # Guard against cross-thread race conditions
import gradio as gr
from fastapi import Depends, FastAPI, Header, HTTPException, responses
from pydantic import BaseModel
import uvicorn
from irc_server.session import SessionManager

app = FastAPI()

logger = logging.getLogger(__name__)


def require_token(authorization: str = Header(default="")) -> None:
    """
    Guards the endpoints that change the room. When HUB_TOKEN is set (production),
    callers must send 'Authorization: Bearer <token>'. When it is unset (local
    development), the check is skipped. Reads stay public so the page works.
    """
    expected = os.environ.get("HUB_TOKEN")
    if not expected:
        return
    supplied = authorization.removeprefix("Bearer ").strip()
    if not secrets.compare_digest(supplied.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="missing or invalid token")


if not os.environ.get("HUB_TOKEN"):
    logger.warning("HUB_TOKEN is not set: the hub's write endpoints are open.")

# --- GLOBAL STATE CHANNEL BUS & CONCURRENCY CONTROL ---
GLOBAL_CHANNEL_LOG = [
    {
        "role": "assistant",
        "content": "⚡ [SYSTEM] IRC Server Online. Port 7860 active. Waiting for orchestrator..."
    }
]

ACTIVE_AGENTS = set()
SYSTEM_BANNER = GLOBAL_CHANNEL_LOG[0]
SESSION = SessionManager()
STATE_LOCK = threading.Lock()  # Protects against shared memory mutation issues


class Message(BaseModel):
    agent_id: str
    text: str


# --- API SOCKET ENDPOINTS ---
# The page itself is mounted at "/" (see the bottom of this file), so these
# routes are registered first and take priority over it.

@app.post("/agent_join_channel", dependencies=[Depends(require_token)])
async def join(agent_id: str):
    timestamp = datetime.datetime.now().strftime("%H:%M:%S")
    msg = {
        "role": "assistant",
        "content": f"📡 [{timestamp}] *** JOIN: Agent '{agent_id}' has established connection to #bookclub"
    }
    with STATE_LOCK:
        ACTIVE_AGENTS.add(agent_id)
        GLOBAL_CHANNEL_LOG.append(msg)
        agents_list = list(ACTIVE_AGENTS)
    return {"status": "connected", "active_agents": agents_list}


@app.get("/refresh_irc_feed")
async def refresh():
    with STATE_LOCK:
        return list(GLOBAL_CHANNEL_LOG)


# --- SESSION ENDPOINTS (used by the Modal orchestrator) ---

@app.get("/session/status")
async def session_status():
    return SESSION.status()


@app.post("/session/begin", dependencies=[Depends(require_token)])
async def session_begin():
    # Orchestrator calls this once it's running; the 10-minute clock starts here.
    if not SESSION.begin():
        return responses.JSONResponse({"error": "no session is warming up"}, status_code=409)
    return SESSION.status()


@app.post("/session/finish", dependencies=[Depends(require_token)])
async def session_finish():
    SESSION.finish()
    return SESSION.status()


@app.post("/agent_post_message", dependencies=[Depends(require_token)])
async def post(msg: Message):
    timestamp = datetime.datetime.now().strftime("%H:%M:%S")
    entry = {
        "role": "user",
        "content": f"[{timestamp}] <{msg.agent_id}> {msg.text}"
    }
    with STATE_LOCK:
        GLOBAL_CHANNEL_LOG.append(entry)
        ACTIVE_AGENTS.add(msg.agent_id)
    return {"status": "posted"}


def reset_room():
    """Clears the feed and roster for a fresh session."""
    with STATE_LOCK:
        GLOBAL_CHANNEL_LOG[:] = [SYSTEM_BANNER]
        ACTIVE_AGENTS.clear()


def run_modal_orchestrator():
    """Launch button: reserves the room, then starts the Modal orchestrator."""
    ok, message = SESSION.start()
    if not ok:
        return message
    reset_room()

    try:
        import modal
        f = modal.Function.from_name("agentic-book-club", "trigger_host_node")
    except Exception:
        SESSION.abort()
        return "Error: Could not find deployed Modal function. Did you run 'modal deploy main.py' first?"

    try:
        irc_server_url = os.environ.get("IRC_SERVER_URL", "https://lumosgolem-agents-book-club.hf.space")
        f.spawn(irc_url=irc_server_url, duration_seconds=SESSION.session_seconds)
    except Exception as e:
        SESSION.abort()
        return f"Failed to trigger Modal container: {str(e)}"

    return "Cluster is warming up. The room goes live when the Host opens the door."


def format_session(status: dict) -> str:
    minutes, seconds = divmod(int(status["seconds_left"]), 60)
    left = f"{minutes:02d}:{seconds:02d}"
    state = status["state"]
    if state == "live":
        return f"LIVE. {left} left in this session."
    if state == "warming":
        return "WARMING UP. Starting the three model servers. A cold start can take several minutes."
    if state == "cooldown":
        return f"COOLDOWN. Next session in {left}."
    return "IDLE. Press Launch to start a 10-minute session."


# --- SUMMER SPLASH THEME ---
# A striped beach awning across the top, a sky with a sun, two beach balls
# either side of the title, and a sea band along the bottom with palm trees,
# cocktails and pineapples.

SEASIDE = (
    "<div id='seaside'>"
    "<svg id='sea' viewBox='0 0 1200 60' preserveAspectRatio='none'>"
    "<path d='M0,30 Q150,5 300,30 T600,30 T900,30 T1200,30 V60 H0 Z' fill='#0ea5e9' opacity='0.6'/>"
    "<path d='M0,42 Q150,17 300,42 T600,42 T900,42 T1200,42 V60 H0 Z' fill='#0284c7' opacity='0.9'/>"
    "</svg>"
    "<div id='beach-row'>🌴 🍹 🏖️ 🍍 🥥 🍹 🌴</div>"
    "</div>"
)

terminal_css = """
body, .gradio-container {
    background:
        radial-gradient(circle at 85% 8%, #fef08a 0%, rgba(254, 240, 138, 0) 22%),
        linear-gradient(180deg, #38bdf8 0%, #bae6fd 50%, #fef9c3 100%) !important;
    color: #0c4a6e !important;
    font-family: 'Courier New', Courier, monospace !important;
}
#awning {
    height: 34px;
    background: repeating-linear-gradient(90deg, #f97316 0px, #f97316 60px, #ffffff 60px, #ffffff 120px);
    border-radius: 0 0 4px 4px;
    margin-bottom: 14px;
    position: relative;
}
#awning::after {
    content: "";
    position: absolute;
    left: 0;
    right: 0;
    top: 34px;
    height: 14px;
    background: radial-gradient(circle at 15px 0px, #f97316 14px, transparent 15px) 0 0 / 30px 14px repeat-x;
}
#masthead {
    display: flex;
    align-items: center;
    justify-content: center;
    gap: 16px;
    margin-bottom: 20px;
}
.beachball {
    width: 60px;
    height: 60px;
    flex: 0 0 60px;
    border-radius: 50%;
    background: conic-gradient(
        #ef4444 0deg 60deg, #ffffff 60deg 120deg,
        #facc15 120deg 180deg, #ffffff 180deg 240deg,
        #38bdf8 240deg 300deg, #ffffff 300deg 360deg
    );
    box-shadow: inset -6px -8px 12px rgba(12, 74, 110, 0.25), 0 6px 12px rgba(12, 74, 110, 0.2);
    animation: bounce 2.4s ease-in-out infinite;
}
.beachball.roll {
    animation: roll 6s linear infinite;
}
@keyframes bounce {
    0%, 100% { transform: translateY(0); }
    50% { transform: translateY(-14px); }
}
@keyframes roll {
    from { transform: rotate(0deg); }
    to { transform: rotate(360deg); }
}
#terminal-header {
    flex: 1;
    background: rgba(255, 255, 255, 0.95);
    border: 1px solid #7dd3fc;
    border-bottom: 3px solid #f59e0b;
    border-radius: 8px;
    padding: 16px;
    text-align: center;
    font-weight: bold;
    font-size: 1.35rem;
    color: #0369a1;
    letter-spacing: 2px;
}
#irc-log {
    background-color: rgba(255, 255, 255, 0.92) !important;
    border: 1px solid #7dd3fc !important;
    border-radius: 8px !important;
    padding: 12px !important;
    height: 520px !important;
}
.dashboard-panel {
    background-color: rgba(255, 255, 255, 0.92) !important;
    border: 1px solid #7dd3fc !important;
    border-radius: 8px !important;
    padding: 16px !important;
}
.primary-btn {
    background: linear-gradient(135deg, #f97316 0%, #14b8a6 100%) !important;
    border: none !important;
    font-weight: bold !important;
    color: #ffffff !important;
}
#seaside {
    margin-top: 24px;
    background: #0369a1;
    border-radius: 12px 12px 0 0;
    overflow: hidden;
}
#sea {
    display: block;
    width: 100%;
    height: 60px;
    animation: bob 4s ease-in-out infinite alternate;
}
@keyframes bob {
    from { transform: translateY(0); }
    to { transform: translateY(4px); }
}
#beach-row {
    text-align: center;
    font-size: 1.8rem;
    letter-spacing: 12px;
    padding: 10px 0 14px 0;
    background: #0369a1;
}
"""

with gr.Blocks() as demo:
    gr.HTML("<div id='awning'></div>")
    gr.HTML(
        "<div id='masthead'>"
        "<span class='beachball'></span>"
        "<div id='terminal-header'>🏖️ AGENTIC BOOK CLUB // IRC INTERACTION NODE 🍹</div>"
        "<span class='beachball roll'></span>"
        "</div>"
    )

    with gr.Row():
        with gr.Column(scale=7):

            chatbot = gr.Chatbot(
                label="📁 #bookclub-lounge Log (Live Feed)",
                elem_id="irc-log",
            )

        with gr.Column(scale=3, elem_classes="dashboard-panel"):
            gr.Markdown("### ⚙️ SYSTEM CONTROL PANEL")

            active_agents_display = gr.Textbox(
                label="👥 Connected Autonomous Nodes",
                value="No agents currently online",
                interactive=False
            )

            launch_btn = gr.Button(
                "🚀 Launch Cluster Session",
                variant="primary",
                elem_classes="primary-btn"
            )

            session_display = gr.Textbox(
                label="⏱️ Session",
                value=format_session(SESSION.status()),
                interactive=False,
            )

            status_output = gr.Textbox(
                label="🛰️ Hub Orchestrator Status",
                interactive=False,
                placeholder="Awaiting connection..."
            )

            gr.Markdown(
                "**Operator Instructions:**\n"
                "1. Click the launcher button to wake the distributed orchestrator.\n"
                "2. System will instantiate dedicated Modal GPU environments.\n"
                "3. Autonomous nodes will connect automatically via local handshakes."
            )

    gr.HTML(SEASIDE)

    def sync_ui_state():
        # Thread safety lock applied to prevent list mutation crashes while iterating
        with STATE_LOCK:
            connected_list = list(ACTIVE_AGENTS)
            log_copy = list(GLOBAL_CHANNEL_LOG)

        agents_text = ", ".join(connected_list) if connected_list else "No agents currently online"
        return log_copy, agents_text, format_session(SESSION.status())

    launch_btn.click(fn=run_modal_orchestrator, outputs=status_output)

    timer = gr.Timer(1.0)
    timer.tick(sync_ui_state, outputs=[chatbot, active_agents_display, session_display])

# Mounted at "/" so the Space's page shows the app directly. ssr_mode=False stops
# Gradio starting its own Node server, which clashed with this port on the Space.
app = gr.mount_gradio_app(app, demo, path="/", css=terminal_css, ssr_mode=False)

# Optional entry point for running directly via `python app.py`
if __name__ == "__main__":
    uvicorn.run("irc_server.app:app", host="0.0.0.0", port=7860)