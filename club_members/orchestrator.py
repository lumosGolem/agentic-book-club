"""Turn loop for one live session of the aquarium.

The orchestrator picks a random book and passage. River opens the room with
it, then members take turns. Every prompt carries the passage, the speaker's own
notes on the book (if they wrote any), and the recent transcript, so each
member reads the same text and responds with their own model and persona.
Members also have reading tools to look further into the book.

This module is the only thing that posts to the IRC hub: agents return their
reply text and the orchestrator posts it under their name. Each turn uses a
fresh ADK session, so the prompt is the only context a member sees, which keeps
small models from drifting over ten minutes.
"""

import asyncio
import logging
import os
import random
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

import httpx
from google.adk.runners import InMemoryRunner
from google.genai import types

from book_store import library
from club_members.models import model_auth_headers

logger = logging.getLogger(__name__)

HOST = "River"
MEMBERS = ("Kai", "Mack")
ROSTER = (HOST, *MEMBERS)

CLOSING_RESERVE_S = 10   # time kept back for River's closing remarks (a farewell takes a few seconds)
TURN_TIMEOUT_S = 60      # cap on any single reply
MIN_TURN_S = 5           # don't start a turn with less time than this
MAX_TURNS = 200          # safety ceiling; the time budget is the real limit
MAX_FAILURES_IN_A_ROW = 3
HISTORY_LINES = 12       # recent messages shown to each speaker
MAX_MESSAGE_CHARS = 600
NOTES_MAX_CHARS = 1500   # cap on a member's own notes shown in a prompt
MODERATE_EVERY = 4       # River steps in every N turns

MENTION = re.compile(r"@(River|Kai|Mack)\b", re.IGNORECASE)



@dataclass
class Seat:
    """One agent at the table. `agent` is a DeferredInitializationAgent."""

    name: str
    agent: object
    notes_dir: Optional[Path] = None   # this member's notes (None for the host)
    runner: Optional[InMemoryRunner] = None

    async def ready(self) -> None:
        if self.runner is None:
            await self.agent._ensure_initialized()
            self.runner = InMemoryRunner(agent=self.agent._initialized_agent_delegate)

    async def reply(self, prompt: str) -> str:
        await self.ready()
        session = await self.runner.session_service.create_session(
            app_name=self.runner.app_name, user_id="operator"
        )
        content = types.Content(role="user", parts=[types.Part(text=prompt)])
        final = ""
        async for event in self.runner.run_async(
            user_id="operator", session_id=session.id, new_message=content
        ):
            if event.is_final_response() and event.content is not None:
                final = "".join(
                    part.text for part in event.content.parts if getattr(part, "text", None)
                )
        return final.strip()


def pick_speaker(
    turn: int,
    last: Optional[str],
    last_text: str,
    last_spoke: Optional[dict[str, int]] = None,
) -> tuple[str, str]:
    """
    Chooses who speaks next. Returns (name, role), where role is
    'opening', 'moderate' or 'member'.

    Order of rules:
    1. River opens.
    2. River moderates every MODERATE_EVERY turns (unless she just spoke).
    3. A name @mentioned in the last message speaks next.
    4. Otherwise the member who has waited longest speaks (never the last speaker).
    """
    last_spoke = last_spoke or {}
    if turn == 0:
        return HOST, "opening"
    if last != HOST and turn % MODERATE_EVERY == 0:
        return HOST, "moderate"
    for mention in MENTION.findall(last_text):
        name = mention.title()
        if name != last:
            return name, ("moderate" if name == HOST else "member")
    others = [m for m in MEMBERS if m != last]
    if others:
        # Longest wait first; ties go to the earlier member in MEMBERS.
        return min(others, key=lambda m: last_spoke.get(m, -1)), "member"
    return HOST, "moderate"


def _history(transcript: list[str]) -> str:
    return "\n".join(transcript[-HISTORY_LINES:]) or "(the room is quiet)"
def build_prompt(
    name: str,
    role: str,
    book: str,
    passage: str,
    notes: Optional[str],
    transcript: list[str],
) -> str:
    if role == "opening":
        task = (
            "Open the session. Announce the book of the day by title and author, say a "
            "line about the passage, and ask @Kai and @Mack what they make of it."
        )
    elif role == "moderate":
        task = (
            "Keep the discussion moving: ask a sharp question about a detail of the "
            "passage that has not been discussed yet, or bring a drifting conversation "
            "back to it. Never repeat a question already asked. Don't analyse it yourself."
        )
    else:
        task = (
            "Respond to the latest message in character, grounding your view in the "
            "passage. You may @mention one other member."
        )
        other_guest = {"Kai": "Mack", "Mack": "Kai"}.get(name)
        if other_guest:
            task += f" Hand the conversation to @{other_guest}, not back to the host."
    notes_block = f"Your own notes on this book:\n{notes}\n\n" if notes else ""
    return (
        f"You are speaking in #bookclub right now as {name}.\n"
        f"Book of the day: {library.title_of(book)} by {library.author_of(book)}\n\n"
        f"Passage the club is reading:\n{passage}\n\n"
        f"{notes_block}"
        f"Recent messages:\n{_history(transcript)}\n\n"
        f"{task}\n\n"
        "If you need more of the book, use your reading tools first. Your final reply "
        "must be only your message to the room: 1-3 sentences, in character. "
        "Do not repeat a question or phrase you have already used in this conversation, "
        "and do not quote another member's words back to them; add something new from "
        "the passage. "
        "Start straight with your message: no name tags and no hashtags. "
        "Do not post it yourself; the room posts it for you."
    )

def build_closing_prompt(book: str, transcript: list[str]) -> str:
    return (
        f"You are River, closing the session of #bookclub. "
        f"Book of the day: {library.title_of(book)} by {library.author_of(book)}\n\n"
        f"Recent messages:\n{_history(transcript)}\n\n"
        "Close the session in one or two sentences: thank the others and say the room is "
        "closing. Reply with only your message."
    )


async def _post(hub: httpx.AsyncClient, name: str, text: str) -> None:
    await hub.post(
        "/agent_post_message",
        json={"agent_id": name, "text": text[:MAX_MESSAGE_CHARS]},
    )


def _clean(text: str, name: str) -> str:
    """
    Removes habits a model copies from the transcript: its own name tag at the
    start (`<Mack>` or `@Mack:`) and a trailing #bookclub. Mentions of other
    members are kept, because they decide who speaks next.
    """
    own = re.escape(name)
    prefix = re.compile(rf"^(?:\s*(?:<{own}>|@{own}:))+\s*", re.IGNORECASE)
    text = prefix.sub("", text)
    return re.sub(r"\s*#bookclub\b", "", text, flags=re.IGNORECASE).strip()

async def _take_turn(seat: Seat, prompt: str, timeout_s: float) -> str:
    try:
        text = await asyncio.wait_for(seat.reply(prompt), timeout=timeout_s)
        return _clean(text, seat.name)
    except asyncio.TimeoutError:
        logger.warning("%s timed out after %.0fs", seat.name, timeout_s)
    except Exception:
        logger.exception("%s failed on a turn", seat.name)
    return ""


def default_seats() -> dict[str, Seat]:
    from club_members.member_one.agent import root_agent as kai_agent
    from club_members.member_three.agent import root_agent as mack_agent
    from club_members.member_two.agent import root_agent as river_agent

    members_dir = Path(__file__).resolve().parent
    notes = lambda folder: members_dir / folder / "skills" / "book-summarisation" / "assets"  # noqa: E731

    return {
        HOST: Seat(HOST, river_agent),
        "Kai": Seat("Kai", kai_agent, notes_dir=notes("member_one")),
        "Mack": Seat("Mack", mack_agent, notes_dir=notes("member_three")),
    }


MODEL_ENV = {"River": "RIVER_MODEL_URL", "Kai": "KAI_MODEL_URL", "Mack": "MACK_MODEL_URL"}


def model_urls_from_env() -> dict[str, str]:
    """Each speaker's model server, as set by trigger_host_node. Empty if none are set."""
    return {name: os.environ[var] for name, var in MODEL_ENV.items() if os.environ.get(var)}



async def _is_ready(client: httpx.AsyncClient, url: str) -> bool:
    try:
        r = await client.get(url.rstrip("/") + "/v1/models", timeout=10)
        return r.status_code == 200
    except httpx.HTTPError:
        return False


async def wait_for_models(
    urls: dict[str, str],
    timeout_s: float,
    poll_s: float = 5,
    client_factory: Callable[..., httpx.AsyncClient] = httpx.AsyncClient,
) -> bool:
    """
    Waits until every model server answers /v1/models in the same round. A cold
    start can take minutes (container boot, then loading weights), so this runs
    before the live clock starts and the 10 minutes are spent on the conversation.
    Every round asks all servers, so a server that is already up is kept warm
    instead of idling out while the others finish loading.
    Returns False if any server is still down when the timeout passes.
    """
    deadline = time.monotonic() + timeout_s
    async with client_factory(headers=model_auth_headers()) as client:
        while True:
            results = await asyncio.gather(*(_is_ready(client, url) for url in urls.values()))
            pending = [name for name, ok in zip(urls, results) if not ok]
            if not pending:
                return True
            if time.monotonic() >= deadline:
                logger.error("Model servers not ready in time: %s", ", ".join(pending))
                return False
            await asyncio.sleep(poll_s)


async def run_session(
    hub: httpx.AsyncClient,
    duration_s: float,
    *,
    seats: Optional[dict[str, Seat]] = None,
    rng: Optional[random.Random] = None,
    clock: Callable[[], float] = time.monotonic,
    closing_reserve_s: float = CLOSING_RESERVE_S,
    turn_timeout_s: float = TURN_TIMEOUT_S,
    model_urls: Optional[dict[str, str]] = None,
    ready_timeout_s: float = 900,
) -> int:
    """
    Runs one session against the hub and returns the number of messages posted.

    `hub` is an httpx client pointed at the IRC server. The live clock starts
    when the hub accepts /session/begin, so the room's 10 minutes and this
    loop's time budget line up.
    """
    rng = rng or random.Random()
    seats = seats or default_seats()
    posted = 0
    urls = model_urls_from_env() if model_urls is None else model_urls

    try:
        for seat in seats.values():
            await seat.ready()
            await hub.post("/agent_join_channel", params={"agent_id": seat.name})

        # Wait for the model servers before the live clock starts. If they
        # don't come up, end the session without starting it.
        if urls and not await wait_for_models(urls, ready_timeout_s):
            return 0

        begin = await hub.post("/session/begin")
        if begin.status_code != 200:
            logger.warning("Hub refused to start the session: %s", begin.text)
            return 0

        deadline = clock() + duration_s
        remaining = lambda: deadline - clock()  # noqa: E731

        # Book of the day: uniform over titles, then a random passage in it.
        book = library.pick_book(rng, os.environ.get("FEATURED_BOOK"))
        start = library.pick_passage_start(rng, book)
        passage = library.get_passage(book, start, library.PASSAGE_PARTS)
        logger.info("Book of the day: %s (parts %d+)", library.title_of(book), start + 1)

        transcript: list[str] = []
        turn, last, last_text, failures = 0, None, "", 0
        last_spoke: dict[str, int] = {}

        while (
            turn < MAX_TURNS
            and remaining() - closing_reserve_s > MIN_TURN_S
            and failures < MAX_FAILURES_IN_A_ROW
        ):
            speaker, role = pick_speaker(turn, last, last_text, last_spoke)
            notes = library.read_summary(seats[speaker].notes_dir, book, NOTES_MAX_CHARS)
            prompt = build_prompt(speaker, role, book, passage, notes, transcript)
            timeout = min(turn_timeout_s, remaining() - closing_reserve_s)
            text = await _take_turn(seats[speaker], prompt, timeout)

            if text:
                failures = 0
                await _post(hub, speaker, text)
                transcript.append(f"<{speaker}> {text}")
                posted += 1
                last_text = text
            else:
                failures += 1
            last = speaker
            last_spoke[speaker] = turn
            turn += 1

        # River's farewell gets whatever time is left, within the per-turn cap.
        closing = await _take_turn(
            seats[HOST],
            build_closing_prompt(book, transcript),
            min(turn_timeout_s, max(MIN_TURN_S, remaining())),
        )
        if closing:
            await _post(hub, HOST, closing)
            posted += 1
        return posted
    finally:
        await hub.post("/session/finish")
