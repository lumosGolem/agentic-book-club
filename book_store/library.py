"""The club library: books on disk, split into excerpts, plus each member's own notes.

Layout under book_store/books:

    {Author}/{Title}.md       the original text. This is what counts as a "book".
    {Author}/{Title}/*.md     optional chapter summaries for that book. They are
                              not books themselves; the summariser uses them as
                              a cheaper source than the full text.

Everything here is plain Python so the orchestrator, the agent tools and the
summariser all share one definition of "a book" and "an excerpt".
"""

import random
import re
from functools import lru_cache
from pathlib import Path
from typing import Optional

BOOK_ROOT = Path(__file__).resolve().parent / "books"

EXCERPT_CHARS = 1200       # size of one excerpt ("part")
PASSAGE_PARTS = 3          # parts shown to the club per session (~3.6k chars)
MAX_PASSAGE_PARTS = 5      # cap for tools, so a model can't pull a whole book
SKIP_FRONT_PARTS = 2       # random passages skip contents lists and headers...
SKIP_BACK_PARTS = 3        # ...and trailing licence text

# Display names that can't be derived from the file name.
TITLE_OVERRIDES = {
    "RomeoJuliet": "Romeo and Juliet",
    "theMeditations": "The Meditations",
}


# --- naming -----------------------------------------------------------------

def _split_camel(name: str) -> str:
    spaced = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name)
    return spaced[:1].upper() + spaced[1:]


def title_of(book: str) -> str:
    stem = Path(book).stem
    return TITLE_OVERRIDES.get(stem) or _split_camel(stem)


def author_of(book: str) -> str:
    return _split_camel(Path(book).parent.name)


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


# --- finding books ----------------------------------------------------------

def list_books() -> list[str]:
    """Books in the library as 'Author/Title.md'. Chapter-summary folders are not books."""
    return sorted(
        p.relative_to(BOOK_ROOT).as_posix()
        for p in BOOK_ROOT.glob("*/*.md")
        if p.is_file()
    )


def resolve_book(book: str) -> str:
    """
    Maps what a caller typed to a canonical path from list_books().
    Accepts 'BramStoker/Dracula.md', 'Dracula', 'romeo and juliet', etc.
    Anything that isn't a known book is rejected, so this also blocks path tricks.
    """
    books = list_books()
    if book in books:
        return book
    key = _norm(book)
    for candidate in books:
        names = {
            _norm(Path(candidate).stem),
            _norm(title_of(candidate)),
            _norm(Path(candidate).with_suffix("").as_posix()),
            _norm(candidate),
        }
        if key in names:
            return candidate
    raise ValueError(f"Unknown book: {book!r}. Choose one of: {', '.join(books)}")


# --- reading books ----------------------------------------------------------

@lru_cache(maxsize=8)
def _parts(book: str) -> tuple[str, ...]:
    text = (BOOK_ROOT / book).read_text(encoding="utf-8")
    paragraphs = [p.strip() for p in text.split("\n\n") if p.strip()]
    parts: list[str] = []
    current = ""
    for para in paragraphs:
        if current and len(current) + len(para) > EXCERPT_CHARS:
            parts.append(current)
            current = ""
        current = f"{current}\n\n{para}" if current else para
    if current:
        parts.append(current)
    return tuple(parts)


def book_parts(book: str) -> list[str]:
    """The whole book as excerpts of roughly EXCERPT_CHARS, split on paragraphs."""
    return list(_parts(resolve_book(book)))


def body_parts(book: str) -> list[str]:
    """Excerpts without the front matter and trailing licence text."""
    parts = book_parts(book)
    end = max(SKIP_FRONT_PARTS, len(parts) - SKIP_BACK_PARTS)
    return parts[SKIP_FRONT_PARTS:end] or parts


def get_passage(book: str, part: int = 0, count: int = 1) -> str:
    """Excerpts [part, part+count) with a header naming the book and position."""
    book = resolve_book(book)
    parts = _parts(book)
    if not parts:
        raise ValueError(f"{title_of(book)} is empty.")
    if not 0 <= part < len(parts):
        raise ValueError(
            f"part must be between 0 and {len(parts) - 1} for {title_of(book)}."
        )
    count = max(1, min(count, MAX_PASSAGE_PARTS))
    end = min(part + count, len(parts))
    span = f"{part + 1}" if end - part == 1 else f"{part + 1}-{end}"
    header = f"[{title_of(book)} by {author_of(book)}, part {span} of {len(parts)}]"
    return header + "\n\n" + "\n\n".join(parts[part:end])


# --- picking what the club reads --------------------------------------------

def pick_book(rng: random.Random, featured: Optional[str] = None) -> str:
    """
    Book of the day. Uniform over titles, so every book is equally likely,
    unless `featured` names a book: then that book is always chosen.
    """
    if featured:
        return resolve_book(featured)
    return rng.choice(list_books())


def pick_passage_start(
    rng: random.Random, book: str, count: int = PASSAGE_PARTS
) -> int:
    """A random start part that avoids front matter and the licence tail."""
    total = len(_parts(resolve_book(book)))
    low = min(SKIP_FRONT_PARTS, max(0, total - count))
    high = max(low, total - SKIP_BACK_PARTS - count)
    return rng.randint(low, high)


# --- chapter summaries and member notes -------------------------------------

def _natural_key(path: Path) -> list:
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", path.name)]


def chapter_summary_files(book: str) -> list[Path]:
    """Chapter summaries that ship with a book, in reading order (may be empty)."""
    folder = (BOOK_ROOT / resolve_book(book)).with_suffix("")
    if not folder.is_dir():
        return []
    return sorted(folder.glob("*.md"), key=_natural_key)


def summary_file(notes_dir: Path, book: str) -> Path:
    """Where a member's own notes on a book live: {notes_dir}/{Title}/summary.md."""
    return Path(notes_dir) / Path(resolve_book(book)).stem / "summary.md"


def read_summary(
    notes_dir: Optional[Path], book: str, max_chars: Optional[int] = None
) -> Optional[str]:
    """A member's notes on a book, or None if they haven't written any."""
    if notes_dir is None:
        return None
    path = summary_file(notes_dir, book)
    if not path.is_file():
        return None
    text = path.read_text(encoding="utf-8").strip()
    if max_chars is not None and len(text) > max_chars:
        text = text[:max_chars].rsplit(" ", 1)[0] + " ..."
    return text or None
