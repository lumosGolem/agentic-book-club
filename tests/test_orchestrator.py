import random
import re

import httpx
import pytest
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_response import LlmResponse
from google.genai import types

import club_members.orchestrator as orch
from book_store import library
import gradio_themes.app_generic_theme as hub_app
from irc_server.session import SessionManager

SPEAKER = re.compile(r'\] <(\w+)> ')


PROMPTS: list[tuple[str, str]] = []  # (model name, prompt text) for every call
REQUESTS: list = []                  # the raw LlmRequest for every call


def _prompt_text(llm_request) -> str:
    return "\n".join(
        part.text
        for content in llm_request.contents
        for part in (content.parts or [])
        if getattr(part, "text", None)
    )


class FakeLlm(BaseLlm):
    """Stand-in model: replies immediately, no network, no cost."""

    calls: int = 0

    async def generate_content_async(self, llm_request, stream=False):
        self.calls += 1
        PROMPTS.append((self.model, _prompt_text(llm_request)))
        REQUESTS.append(llm_request)
        yield LlmResponse(
            content=types.Content(
                role="model",
                parts=[types.Part(text=f"{self.model} says #{self.calls}")],
            ),
            partial=False,
            turn_complete=True,
        )


# --- turn selection (pure) ---

def test_river_opens_then_moderates_on_schedule():
    assert orch.pick_speaker(0, None, "") == ("River", "opening")
    name, role = orch.pick_speaker(4, "Kai", "plain text")
    assert (name, role) == ("River", "moderate")


def test_members_alternate_by_longest_wait():
    spoke = {"Kai": 1}
    assert orch.pick_speaker(2, "River", "hi", {"Kai": 1, "Mack": 0})[0] == "Mack"
    assert orch.pick_speaker(3, "Mack", "hi", {"Kai": 1, "Mack": 2})[0] == "Kai"
    assert orch.pick_speaker(5, "River", "hi", spoke)[0] == "Mack"


def test_member_turns_split_evenly_over_a_run():
    last, last_spoke, counts, text = None, {}, {"Kai": 0, "Mack": 0}, ""
    for turn in range(40):
        speaker, role = orch.pick_speaker(turn, last, text, last_spoke)
        if role == "member":
            counts[speaker] += 1
        last, last_spoke[speaker] = speaker, turn
    assert abs(counts["Kai"] - counts["Mack"]) <= 1


def test_mention_routes_next_turn():
    assert orch.pick_speaker(2, "Kai", "I disagree, @Mack.") == ("Mack", "member")
    # Mentioning the last speaker is ignored.
    assert orch.pick_speaker(2, "Kai", "@Kai is wrong") == ("Mack", "member")


def test_mention_of_river_triggers_moderation():
    assert orch.pick_speaker(2, "Kai", "@River what do you think?") == ("River", "moderate")


def test_member_prompt_has_passage_notes_and_transcript():
    p = orch.build_prompt(
        "Kai", "member", "BramStoker/Dracula.md", "THE PASSAGE TEXT", "MY OWN NOTES", ["<Mack> hi"]
    )
    assert "THE PASSAGE TEXT" in p
    assert "MY OWN NOTES" in p
    assert "<Mack> hi" in p
    assert "Dracula by Bram Stoker" in p
    assert "reading tools" in p and "Do not post it yourself" in p


def test_prompt_omits_notes_block_when_member_has_none():
    p = orch.build_prompt("Kai", "member", "BramStoker/Dracula.md", "PASSAGE", None, [])
    assert "Your own notes" not in p


def test_opening_prompt_asks_river_to_announce_the_book():
    p = orch.build_prompt("River", "opening", "WilliamShakespeare/RomeoJuliet.md", "PASSAGE", None, [])
    assert "Announce the book of the day" in p and "Romeo and Juliet by William Shakespeare" in p


# --- full run through the real hub with stand-in models ---

@pytest.fixture
def hub(monkeypatch):
    session = SessionManager(session_seconds=600, warmup_seconds=300, cooldown_seconds=900)
    monkeypatch.setattr(hub_app, "SESSION", session)
    with hub_app.STATE_LOCK:
        hub_app.GLOBAL_CHANNEL_LOG[:] = [hub_app.SYSTEM_BANNER]
        hub_app.ACTIVE_AGENTS.clear()
    transport = httpx.ASGITransport(app=hub_app.app)
    return session, httpx.AsyncClient(transport=transport, base_url="http://hub")


@pytest.fixture
def fake_models(monkeypatch):
    """Swap each member's model server for FakeLlm."""
    import club_members.member_one.agent as kai
    import club_members.member_three.agent as mack
    import club_members.member_two.agent as river

    def stand_in(module):
        return lambda: FakeLlm(model=module.MODEL_ID)

    for module in (river, kai, mack):
        monkeypatch.setattr(module, "build_member_model", stand_in(module))
    monkeypatch.setattr(orch, "MAX_TURNS", 6)
    monkeypatch.setattr(orch, "MIN_TURN_S", 0.01)
    PROMPTS.clear()
    REQUESTS.clear()


@pytest.mark.asyncio
async def test_full_session_posts_as_each_speaker(hub, fake_models):
    session, client = hub
    session.start()

    async with client:
        posted = await orch.run_session(
            client,
            duration_s=30,
            rng=random.Random(0),
            closing_reserve_s=0.05,
            turn_timeout_s=10,
        )
        feed = (await client.get("/refresh_irc_feed")).json()

    assert posted == 7  # six turns plus River's closing
    speakers = [SPEAKER.search(m["content"]).group(1) for m in feed if SPEAKER.search(m["content"])]
    assert speakers[0] == "River"
    assert speakers[-1] == "River"
    assert set(speakers) == {"River", "Kai", "Mack"}
    assert session.status()["state"] == "cooldown"


@pytest.mark.asyncio
async def test_run_refused_when_hub_not_warming(hub, fake_models):
    session, client = hub  # no session.start(): begin() should be refused
    async with client:
        posted = await orch.run_session(client, duration_s=5, closing_reserve_s=0.05)
    assert posted == 0
    assert session.status()["state"] == "idle"


@pytest.mark.asyncio
async def test_finish_runs_even_if_loop_crashes(hub, fake_models, monkeypatch):
    session, client = hub
    session.start()

    async def boom(*a, **k):
        raise RuntimeError("model host down")

    monkeypatch.setattr(orch.Seat, "reply", boom)
    async with client:
        posted = await orch.run_session(client, duration_s=5, closing_reserve_s=0.05)
    assert posted == 0
    assert session.status()["state"] == "cooldown"


PASSAGE_BLOCK = re.compile(r"Passage the club is reading:\n(.*?)\n\n(?:Your own notes|Recent messages)", re.S)


@pytest.mark.asyncio
async def test_every_member_sees_the_same_passage(hub, fake_models):
    session, client = hub
    session.start()
    async with client:
        await orch.run_session(
            client, duration_s=30, rng=random.Random(5), closing_reserve_s=0.05, turn_timeout_s=10
        )

    book = library.pick_book(random.Random(5))
    passages = {m.group(1) for _, text in PROMPTS if (m := PASSAGE_BLOCK.search(text))}
    assert len(passages) == 1, "all turns should carry the identical passage"
    (passage,) = passages
    assert passage.startswith(f"[{library.title_of(book)} by {library.author_of(book)}")
    # Every non-closing turn had a passage (the closing prompt has none).
    with_passage = [t for _, t in PROMPTS if PASSAGE_BLOCK.search(t)]
    assert len(with_passage) == len(PROMPTS) - 1


@pytest.mark.asyncio
async def test_member_notes_appear_in_that_members_prompt(hub, fake_models, tmp_path):
    session, client = hub
    session.start()
    book = library.pick_book(random.Random(11))
    seats = orch.default_seats()
    seats["Kai"].notes_dir = tmp_path
    path = library.summary_file(tmp_path, book)
    path.parent.mkdir(parents=True)
    path.write_text("KAI REMEMBERS THIS BOOK VIVIDLY", encoding="utf-8")

    async with client:
        await orch.run_session(
            client, duration_s=30, seats=seats, rng=random.Random(11),
            closing_reserve_s=0.05, turn_timeout_s=10,
        )

    assert any("KAI REMEMBERS THIS BOOK VIVIDLY" in text for _, text in PROMPTS)
    # Notes are private to the member who wrote them.
    mack_prompts = [t for _, t in PROMPTS if "Your own notes" not in t]
    assert mack_prompts


# --- members really can read and recall through ADK's tool loop ---

class ReadsThenReplies(FakeLlm):
    """Calls a reading tool first, then replies using what the tool returned."""

    tool: str = "get_book_excerpt"
    args: dict = {"book": "Dracula", "part": 3}

    async def generate_content_async(self, llm_request, stream=False):
        PROMPTS.append((self.model, _prompt_text(llm_request)))
        REQUESTS.append(llm_request)
        responses = [
            part.function_response
            for content in llm_request.contents
            for part in (content.parts or [])
            if getattr(part, "function_response", None)
        ]
        if not responses:
            call = types.FunctionCall(name=self.tool, args=self.args)
            parts = [types.Part(function_call=call)]
        else:
            result = str(responses[-1].response.get("result", responses[-1].response))
            parts = [types.Part(text=f"I just read: {result[:80]}")]
        yield LlmResponse(
            content=types.Content(role="model", parts=parts), partial=False, turn_complete=True
        )


def declared_tools(request) -> set[str]:
    return {
        d.name
        for tool in (request.config.tools or [])
        for d in (getattr(tool, "function_declarations", None) or [])
    }


@pytest.mark.asyncio
async def test_member_reads_more_of_the_book_mid_turn(monkeypatch):
    import club_members.member_one.agent as kai

    monkeypatch.setattr(kai, "build_member_model", lambda: ReadsThenReplies(model=kai.MODEL_ID))
    PROMPTS.clear()
    REQUESTS.clear()

    seat = orch.default_seats()["Kai"]
    reply = await seat.reply("Please read part 4 of Dracula and tell me what you see.")

    assert reply.startswith("I just read: [Dracula by Bram Stoker, part 4 of 799]")
    assert len(REQUESTS) == 2, "one request to call the tool, one to answer with its result"
    tools = declared_tools(REQUESTS[0])
    assert {"get_book_excerpt", "list_books", "recall_book_summary"} <= tools
    assert "agent_post_message" not in tools and "invite_members_to_room" not in tools


@pytest.mark.asyncio
async def test_member_recalls_their_own_notes_mid_turn(monkeypatch, tmp_path):
    import club_members.member_one.agent as kai
    import club_members.member_one.tools.tools as kai_tools

    # Point Kai's recall tool at a temporary notes folder containing a note.
    path = library.summary_file(tmp_path, "Dracula")
    path.parent.mkdir(parents=True)
    path.write_text("MY PRIVATE NOTES ON DRACULA", encoding="utf-8")
    monkeypatch.setattr(kai_tools, "NOTES_DIR", tmp_path)
    from club_members.book_tools import make_recall_tool

    recall = make_recall_tool(tmp_path)
    monkeypatch.setattr(kai, "kai_skill_toolset", [kai.kai_skill_toolset[0], recall])
    monkeypatch.setattr(
        kai, "build_member_model",
        lambda: ReadsThenReplies(model=kai.MODEL_ID, tool="recall_book_summary", args={"book": "Dracula"}),
    )
    PROMPTS.clear()
    REQUESTS.clear()

    reply = await orch.default_seats()["Kai"].reply("Remind yourself of Dracula, then answer.")
    assert reply == "I just read: MY PRIVATE NOTES ON DRACULA"


# --- the hub token: the orchestrator works with it and is refused without it ---

@pytest.mark.asyncio
async def test_session_runs_with_the_hub_token_and_not_without(hub, fake_models, monkeypatch):
    session, _ = hub
    monkeypatch.setenv("HUB_TOKEN", "s3cret")
    transport = httpx.ASGITransport(app=hub_app.app)

    # Without the token the hub refuses everything and nothing is posted.
    session.start()
    async with httpx.AsyncClient(transport=transport, base_url="http://hub") as anonymous:
        assert await orch.run_session(anonymous, duration_s=30, closing_reserve_s=0.05) == 0
    assert session.status()["state"] == "warming", "the session must not have started"

    # With the token (as main.py configures the client) it runs normally.
    headers = {"Authorization": "Bearer s3cret"}
    async with httpx.AsyncClient(transport=transport, base_url="http://hub", headers=headers) as client:
        posted = await orch.run_session(
            client, duration_s=30, rng=random.Random(0), closing_reserve_s=0.05, turn_timeout_s=10
        )
    assert posted == 7
    assert session.status()["state"] == "cooldown"


# --- model servers must be awake before the live clock starts ---

def _ready_after(failures: int):
    """A client whose model server returns 503 `failures` times, then 200."""
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(503 if calls["n"] <= failures else 200, json={"data": []})

    def factory(**kwargs):
        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    return factory, calls


@pytest.mark.asyncio
async def test_wait_for_models_returns_once_servers_answer():
    factory, calls = _ready_after(failures=2)
    ok = await orch.wait_for_models({"Kai": "http://kai"}, timeout_s=30, poll_s=0.01, client_factory=factory)
    assert ok and calls["n"] == 3


@pytest.mark.asyncio
async def test_wait_for_models_gives_up_after_the_timeout():
    factory, _ = _ready_after(failures=10**6)
    ok = await orch.wait_for_models({"Kai": "http://kai"}, timeout_s=0.05, poll_s=0.01, client_factory=factory)
    assert ok is False


@pytest.mark.asyncio
async def test_session_does_not_start_while_a_server_is_still_down(hub, fake_models):
    session, client = hub
    session.start()
    factory, _ = _ready_after(failures=10**6)

    real = orch.wait_for_models

    async def impatient(urls, timeout_s, **kwargs):
        return await real(urls, 0.05, poll_s=0.01, client_factory=factory)

    orch.wait_for_models = impatient
    try:
        async with client:
            posted = await orch.run_session(
                client, duration_s=30, closing_reserve_s=0.05,
                model_urls={"Kai": "http://kai"}, ready_timeout_s=0.05,
            )
    finally:
        orch.wait_for_models = real
    assert posted == 0
    assert session.status()["state"] == "cooldown"  # finish() ran, the live clock never did


def test_model_urls_come_from_the_environment(monkeypatch):
    for var in ("RIVER_MODEL_URL", "KAI_MODEL_URL", "MACK_MODEL_URL"):
        monkeypatch.delenv(var, raising=False)
    assert orch.model_urls_from_env() == {}
    monkeypatch.setenv("KAI_MODEL_URL", "https://kai.modal.run")
    assert orch.model_urls_from_env() == {"Kai": "https://kai.modal.run"}

def test_clean_removes_own_name_tags_and_hashtags_only():
    assert orch._clean("<Mack> <Mack> @Kai, hello #bookclub", "Mack") == "@Kai, hello"
    assert orch._clean("@Mack: this seems right", "Mack") == "this seems right"
    assert orch._clean("@Kai: look here", "Mack") == "@Kai: look here"