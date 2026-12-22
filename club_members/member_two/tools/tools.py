"""Tools for River, the Host. The orchestrator posts messages, so River only reads."""

import sys
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any, List

# Make the project root importable (book_store, club_members) wherever this runs.
PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from club_members.book_tools import get_book_excerpt, list_books  # noqa: E402


def get_bookclub_tools(exit_stack: AsyncExitStack) -> List[Any]:
    """Factory returning River's tools. The Host reads the library but keeps no notes."""
    return [
        list_books,
        get_book_excerpt,
    ]
