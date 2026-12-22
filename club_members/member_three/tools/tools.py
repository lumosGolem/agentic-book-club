"""Tools for Mack. The orchestrator posts messages, so members only read."""

import sys
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any, List

# Make the project root importable (book_store, club_members) wherever this runs.
PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from club_members.book_tools import get_book_excerpt, list_books, make_recall_tool  # noqa: E402

# Mack's own notes live with the book-summarisation skill: assets/{Title}/summary.md
NOTES_DIR = Path(__file__).resolve().parents[1] / "skills" / "book-summarisation" / "assets"

recall_book_summary = make_recall_tool(NOTES_DIR)


def get_bookclub_tools(exit_stack: AsyncExitStack) -> List[Any]:
    """Factory returning Mack's tools: read the library and recall own notes."""
    return [
        list_books,
        get_book_excerpt,
        recall_book_summary,
    ]
