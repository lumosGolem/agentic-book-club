"""Reading tools shared by every club member.

The orchestrator already puts the day's passage in each prompt. These tools let
a member read beyond it (earlier or later parts, another book) and recall their
own notes. Tools return strings, including errors, so a model can recover.
"""

from pathlib import Path
from typing import Callable, List

from book_store import library


def list_books() -> List[str]:
    """
    Lists the books in the club library. Use one of these names with
    get_book_excerpt (and recall_book_summary, if you have it).
    """
    return library.list_books()


def get_book_excerpt(book: str, part: int = 0, count: int = 1) -> str:
    """
    Reads part of a book from the club library. Each part is about 1200
    characters. The header tells you the part number and how many parts the
    book has, so you can read on by asking for the next part.

    Args:
        book: A name from list_books, e.g. 'Dracula' or 'BramStoker/Dracula.md'.
        part: Zero-based part to start at. Use 0 for the start of the book.
        count: How many consecutive parts to read (1 to 5).
    """
    try:
        return library.get_passage(book, part, count)
    except (ValueError, OSError) as e:
        return f"Error: {e}"


def make_recall_tool(notes_dir: Path) -> Callable[[str], str]:
    """Builds recall_book_summary for one member, bound to that member's notes folder."""

    def recall_book_summary(book: str) -> str:
        """
        Recalls your own notes on a book: your summary of it, written earlier
        in your own voice. Use this to refresh your memory of the whole story
        when the passage on the table is only a small piece.

        Args:
            book: A name from list_books, e.g. 'Dracula'.
        """
        try:
            resolved = library.resolve_book(book)
        except ValueError as e:
            return f"Error: {e}"
        notes = library.read_summary(notes_dir, resolved)
        if notes is None:
            return (
                f"You have no notes on {library.title_of(resolved)} yet. "
                "Use get_book_excerpt to read it instead."
            )
        return notes

    return recall_book_summary
