"""Offline book summarisation: each member writes private notes on each book.

The books are too long for a member to hold in context during a conversation, so
each member reads a book once, section by section, in their own voice, and keeps
a short summary. At runtime they recall it with `recall_book_summary`.

Run once (it skips books that already have notes):

    uv run python -m club_members.summarise
    uv run python -m club_members.summarise --member Kai --book Dracula
    uv run python -m club_members.summarise --force

Needs the members' model servers reachable (RIVER_MODEL_URL, KAI_MODEL_URL,
MACK_MODEL_URL). Notes are written to
club_members/member_*/skills/book-summarisation/assets/{Title}/summary.md.
"""

import argparse
import asyncio
import importlib
import logging
from pathlib import Path
from typing import Awaitable, Callable, Optional

from google.adk.agents import Agent

from book_store import library
from club_members.orchestrator import Seat

logger = logging.getLogger(__name__)

SECTION_CHARS = 12_000       # source text per section
GROUP_SIZE = 8               # section notes merged per reduce step
REDUCE_BUDGET_CHARS = 10_000  # merge until all notes together fit under this
FINAL_WORDS = 350
CONCURRENCY = 4

# Which package holds each member's agent and notes.
MEMBER_PACKAGES = {
    "Kai": "club_members.member_one",
    "Mack": "club_members.member_three",
}

Ask = Callable[[str], Awaitable[str]]


# --- sources ----------------------------------------------------------------

def sections_for(book: str) -> list[str]:
    """
    The text to read, in order. Books that ship with chapter summaries use
    those (cheap and already condensed); otherwise the body of the full text,
    grouped into sections of about SECTION_CHARS.
    """
    summaries = library.chapter_summary_files(book)
    if summaries:
        return [p.read_text(encoding="utf-8").strip() for p in summaries]

    sections: list[str] = []
    current = ""
    for part in library.body_parts(book):
        if current and len(current) + len(part) > SECTION_CHARS:
            sections.append(current)
            current = ""
        current = f"{current}\n\n{part}" if current else part
    if current:
        sections.append(current)
    return sections


# --- prompts ----------------------------------------------------------------

def _map_prompt(title: str, author: str, index: int, total: int, text: str) -> str:
    return (
        f"You are keeping private notes on '{title}' by {author}. "
        f"Below is section {index} of {total}.\n\n"
        "Write 3-4 sentences in your own voice. Keep the facts and their order; "
        "do not invent anything that is not in the text. You may show how you feel "
        "about what happens.\n\n"
        f"SECTION:\n{text}"
    )


def _group_prompt(title: str, notes: list[str]) -> str:
    joined = "\n\n".join(notes)
    return (
        f"These are your notes on consecutive sections of '{title}'. Merge them, in order, "
        "into one set of notes of at most 200 words. Keep the facts and their order, in "
        f"your own voice.\n\nNOTES:\n{joined}"
    )


def _final_prompt(title: str, author: str, notes: list[str]) -> str:
    joined = "\n\n".join(notes)
    return (
        f"Write your final recollection of '{title}' by {author} in about {FINAL_WORDS} "
        "words, in your own voice. Keep the facts and their order, and let your own view "
        "of the book show. Do not invent events. Reply with the summary only.\n\n"
        f"NOTES:\n{joined}"
    )


# --- the job ----------------------------------------------------------------

async def summarise_book(ask: Ask, book: str) -> tuple[str, int]:
    """Reads a book through `ask` and returns (summary, sections_read)."""
    book = library.resolve_book(book)
    title, author = library.title_of(book), library.author_of(book)
    sections = sections_for(book)
    gate = asyncio.Semaphore(CONCURRENCY)

    async def limited(prompt: str) -> str:
        async with gate:
            return (await ask(prompt)).strip()

    notes = list(
        await asyncio.gather(
            *(
                limited(_map_prompt(title, author, i, len(sections), text))
                for i, text in enumerate(sections, start=1)
            )
        )
    )

    # Merge in order until everything fits in one final prompt.
    while len(notes) > 1 and sum(len(n) for n in notes) > REDUCE_BUDGET_CHARS:
        groups = [notes[i : i + GROUP_SIZE] for i in range(0, len(notes), GROUP_SIZE)]
        notes = list(await asyncio.gather(*(limited(_group_prompt(title, g)) for g in groups)))

    return await limited(_final_prompt(title, author, notes)), len(sections)


def write_summary(
    notes_dir: Path, book: str, member: str, summary: str, sections: int
) -> Path:
    book = library.resolve_book(book)
    path = library.summary_file(notes_dir, book)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"# {library.title_of(book)}\n"
        f"- Author: {library.author_of(book)}\n"
        f"- Written by: {member}\n"
        f"- Sections: {sections}\n\n"
        f"{summary}\n",
        encoding="utf-8",
    )
    return path


class _Plain:
    """Adapts a plain ADK agent to the interface Seat expects."""

    def __init__(self, delegate):
        self._initialized_agent_delegate = delegate

    async def _ensure_initialized(self) -> None:
        return None


async def make_asker(root_agent) -> Ask:
    """
    A function that sends one prompt to a member's own model, in their persona,
    with no tools. Each call is a fresh conversation.
    """
    await root_agent._ensure_initialized()
    configured = root_agent._initialized_agent_delegate
    plain = Agent(
        name=f"{configured.name}_notes",
        model=configured.model,
        instruction=configured.instruction,
    )
    return Seat(configured.name, _Plain(plain)).reply


async def run(
    members: list[str],
    books: Optional[list[str]] = None,
    force: bool = False,
    output_root: Optional[Path] = None,
) -> list[Path]:
    """
    Writes notes for each member and book, skipping notes that already exist.
    By default notes go into each member's skill folder; `output_root` writes to
    {output_root}/{member}/ instead.
    """
    written: list[Path] = []
    titles = [library.resolve_book(b) for b in books] if books else library.list_books()

    for member in members:
        package = MEMBER_PACKAGES[member]
        module = importlib.import_module(f"{package}.agent")
        if output_root is not None:
            notes_dir = Path(output_root) / member.lower()
        else:
            notes_dir = Path(module.__file__).resolve().parent / "skills" / "book-summarisation" / "assets"
        ask = await make_asker(module.root_agent)

        for book in titles:
            if library.summary_file(notes_dir, book).exists() and not force:
                logger.info("%s: notes on %s already exist, skipping", member, library.title_of(book))
                continue
            logger.info("%s: reading %s ...", member, library.title_of(book))
            summary, sections = await summarise_book(ask, book)
            path = write_summary(notes_dir, book, member, summary, sections)
            logger.info("%s: wrote %s", member, path)
            written.append(path)
    return written


def main() -> None:
    parser = argparse.ArgumentParser(description="Write each member's private notes on the books.")
    parser.add_argument("--member", choices=sorted(MEMBER_PACKAGES), help="only this member")
    parser.add_argument("--book", help="only this book (a name from the library)")
    parser.add_argument("--force", action="store_true", help="rewrite notes that already exist")
    parser.add_argument("--out", type=Path, help="write to this folder instead of the skill folders")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    members = [args.member] if args.member else sorted(MEMBER_PACKAGES)
    books = [args.book] if args.book else None
    written = asyncio.run(run(members, books, args.force, args.out))
    print(f"Done. Wrote {len(written)} file(s).")


if __name__ == "__main__":
    main()
