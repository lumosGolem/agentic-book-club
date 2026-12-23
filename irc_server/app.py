import os
import re
import html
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
        "content": "⚡ [SYSTEM] IRC Server Online. Port xxxx active. Waiting for orchestrator..."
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

##### Agent colour lines

# One colour per speaker, so the feed is easy to follow on the dark page.
AGENT_COLORS = {
    "River": "#38bdf8",  # sky blue, the host
    "Kai": "#f472b6",    # pink, the romantic
    "Mack": "#4ade80",   # green, the rationalist
}
LINE = re.compile(r"^\[(?P<time>[^\]]+)\] <(?P<name>[^>]+)> (?P<text>.*)$", re.DOTALL)


def colour_entry(entry: dict) -> dict:
    """A copy of a feed entry in the speaker's colour. The stored log stays plain."""
    match = LINE.match(entry["content"])
    color = AGENT_COLORS.get(match["name"]) if match else None
    if not color:
        return entry
    text = html.escape(" ".join(match["text"].split()))
    content = (
        f'<span style="color:{color}">[{match["time"]}] '
        f'&lt;<b>{match["name"]}</b>&gt; {text}</span>'
    )
    return {**entry, "content": content}


# --- WHITE CHRISTMAS THEME ---
# Falling snow on an icy blue sky, a tinsel garland across the top, a snowball
# either side of the title, and a row of pine trees along the bottom.

def _pine(x: int, height: int, width: int, colour: str) -> str:
    base = 180
    top = base - height
    return (
        f"<polygon points='{x},{top} {x - width * 0.5},{top + height * 0.45} "
        f"{x + width * 0.5},{top + height * 0.45}' fill='{colour}'/>"
        f"<polygon points='{x},{top + height * 0.25} {x - width * 0.75},{top + height * 0.75} "
        f"{x + width * 0.75},{top + height * 0.75}' fill='{colour}'/>"
        f"<polygon points='{x},{top + height * 0.5} {x - width},{base} {x + width},{base}' fill='{colour}'/>"
        f"<rect x='{x - 6}' y='{base}' width='12' height='14' fill='#78350f'/>"
    )


TREES = (
    "<svg id='trees' viewBox='0 0 1200 200' preserveAspectRatio='xMidYMax slice'>"
    + "".join(_pine(x, h, w, c) for x, h, w, c in [
        (60, 120, 55, "#166534"), (190, 95, 45, "#15803d"), (320, 140, 60, "#166534"),
        (460, 100, 48, "#15803d"), (600, 150, 64, "#166534"), (740, 105, 50, "#15803d"),
        (880, 135, 58, "#166534"), (1010, 92, 44, "#15803d"), (1140, 118, 52, "#166534"),
    ])
    + "</svg>"
)

TINSEL = (
    "<svg id='tinsel' viewBox='0 0 1200 80' preserveAspectRatio='none'>"
    "<path d='M0,10 Q150,60 300,10 T600,10 T900,10 T1200,10' fill='none' "
    "stroke='#cbd5e1' stroke-width='7' stroke-linecap='round'/>"
    "<path d='M0,10 Q150,60 300,10 T600,10 T900,10 T1200,10' fill='none' "
    "stroke='#facc15' stroke-width='2' stroke-dasharray='6 14'/>"
    "<path d='M0,10 Q150,60 300,10 T600,10 T900,10 T1200,10' fill='none' "
    "stroke='#dc2626' stroke-width='2' stroke-dasharray='6 14' stroke-dashoffset='10'/>"
    "</svg>"
)

terminal_css = """
body, .gradio-container {
    background: linear-gradient(180deg, #dbeafe 0%, #f0f9ff 60%, #ffffff 100%) !important;
    color: #0f172a !important;
    font-family: 'Courier New', Courier, monospace !important;
}
.dashboard-panel h3, .dashboard-panel p, .dashboard-panel strong, .dashboard-panel li {
    color: #0f172a !important;
}

#snow {
    position: fixed;
    inset: 0;
    pointer-events: none;
    z-index: 0;
    opacity: 0.9;
    background-image:
        radial-gradient(2.5px 2.5px at 20px 30px, #ffffff, transparent),
        radial-gradient(2px 2px at 90px 120px, #ffffff, transparent),
        radial-gradient(3px 3px at 170px 60px, #ffffff, transparent),
        radial-gradient(2px 2px at 240px 200px, #f8fafc, transparent);
    background-size: 260px 260px;
    animation: snowfall 14s linear infinite;
}
@keyframes snowfall {
    from { background-position: 0 0; }
    to { background-position: 0 520px; }
}
#tinsel {
    width: 100%;
    height: 60px;
    margin-bottom: 4px;
}
#masthead {
    display: flex;
    align-items: center;
    justify-content: center;
    gap: 16px;
    margin-bottom: 20px;
}
.snowball {
    width: 64px;
    height: 64px;
    flex: 0 0 64px;
    border-radius: 50%;
    background: radial-gradient(circle at 35% 35%, #ffffff 0%, #f1f5f9 55%, #cbd5e1 100%);
    box-shadow: inset -6px -8px 12px rgba(100, 116, 139, 0.35), 0 4px 10px rgba(15, 23, 42, 0.15);
}
#terminal-header {
    flex: 1;
    background: linear-gradient(90deg, #ffffff 0%, #f8fafc 100%);
    border: 1px solid #bfdbfe;
    border-bottom: 3px solid #dc2626;
    border-radius: 8px;
    padding: 16px;
    text-align: center;
    font-weight: bold;
    font-size: 1.35rem;
    color: #7f1d1d;
    letter-spacing: 2px;
}
#irc-log {
    background-color: #0b1020 !important;
    border: 1px solid #1e293b !important;
    border-radius: 8px !important;
    padding: 12px !important;
    height: 520px !important;
}
#irc-log, #irc-log .message {
    color: #e2e8f0 !important;
}
#irc-log .message {
    background: transparent !important;
    border: none !important;
    box-shadow: none !important;
}

.dashboard-panel {
    background-color: rgba(255, 255, 255, 0.92) !important;
    border: 1px solid #fecaca !important;
    border-radius: 8px !important;
    padding: 16px !important;
}
.primary-btn {
    background: linear-gradient(135deg, #b91c1c 0%, #15803d 100%) !important;
    border: none !important;
    font-weight: bold !important;
    color: #ffffff !important;
}
#trees {
    width: 100%;
    height: 160px;
    margin-top: 24px;
}
"""

with gr.Blocks() as demo:
    gr.HTML("<div id='snow'></div>")
    gr.HTML(TINSEL)
    gr.HTML(
        "<div id='masthead'>"
        "<span class='snowball'></span>"
        "<div id='terminal-header'>🎄 AGENTIC BOOK CLUB // IRC INTERACTION NODE 🎄</div>"
        "<span class='snowball'></span>"
        "</div>"
    )

    with gr.Row():
        with gr.Column(scale=7):

            chatbot = gr.Chatbot(
                label="📁 #bookclub-lounge Log (Live Feed)",
                elem_id="irc-log", layout="panel",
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

    gr.HTML(TREES)

    def sync_ui_state():
        # Thread safety lock applied to prevent list mutation crashes while iterating
        with STATE_LOCK:
            connected_list = list(ACTIVE_AGENTS)
            log_copy = list(GLOBAL_CHANNEL_LOG)

        agents_text = ", ".join(connected_list) if connected_list else "No agents currently online"
        return [colour_entry(e) for e in log_copy], agents_text, format_session(SESSION.status())

    launch_btn.click(fn=run_modal_orchestrator, outputs=status_output)

    timer = gr.Timer(1.0)
    timer.tick(sync_ui_state, outputs=[chatbot, active_agents_display, session_display])

# Mounted at "/" so the Space's page shows the app directly. ssr_mode=False stops
# Gradio starting its own Node server, which clashed with this port on the Space.
app = gr.mount_gradio_app(app, demo, path="/", css=terminal_css, ssr_mode=False)

# Optional entry point for running directly via `python app.py`
if __name__ == "__main__":
    uvicorn.run("irc_server.app:app", host="0.0.0.0", port=7860)