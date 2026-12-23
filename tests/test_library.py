import random
from collections import Counter

import pytest

from book_store import library


def test_books_are_titles_not_files():
    books = library.list_books()
    assert books == [
        "BramStoker/Dracula.md",
        "MarcusAurelius/theMeditations.md",
        "WilliamShakespeare/RomeoJuliet.md",
    ]
    # Chapter summaries are a resource of the book, not books.
    assert not any("Chapter_" in b for b in books)


def test_display_names():
    assert library.title_of("BramStoker/Dracula.md") == "Dracula"
    assert library.author_of("BramStoker/Dracula.md") == "Bram Stoker"
    assert library.title_of("WilliamShakespeare/RomeoJuliet.md") == "Romeo and Juliet"
    assert library.title_of("MarcusAurelius/theMeditations.md") == "The Meditations"
    assert library.author_of("MarcusAurelius/theMeditations.md") == "Marcus Aurelius"


@pytest.mark.parametrize(
    "typed, expected",
    [
        ("BramStoker/Dracula.md", "BramStoker/Dracula.md"),
        ("Dracula", "BramStoker/Dracula.md"),
        ("dracula", "BramStoker/Dracula.md"),
        ("Romeo and Juliet", "WilliamShakespeare/RomeoJuliet.md"),
        ("RomeoJuliet", "WilliamShakespeare/RomeoJuliet.md"),
        ("The Meditations", "MarcusAurelius/theMeditations.md"),
    ],
)
def test_resolve_book_is_forgiving(typed, expected):
    assert library.resolve_book(typed) == expected


@pytest.mark.parametrize("bad", ["../../etc/passwd", "nope", "", "WilliamShakespeare/RomeoJuliet/Chapter_1.md"])
def test_resolve_book_rejects_unknown_and_tricks(bad):
    with pytest.raises(ValueError):
        library.resolve_book(bad)


def test_book_of_the_day_is_uniform_over_titles():
    rng = random.Random(0)
    counts = Counter(library.pick_book(rng) for _ in range(3000))
    assert set(counts) == set(library.list_books())
    assert all(850 <= n <= 1150 for n in counts.values()), counts


def test_passage_start_avoids_front_matter_and_tail():
    rng = random.Random(1)
    for book in library.list_books():
        total = len(library.book_parts(book))
        for _ in range(200):
            start = library.pick_passage_start(rng, book)
            assert library.SKIP_FRONT_PARTS <= start
            assert start + library.PASSAGE_PARTS <= total - library.SKIP_BACK_PARTS + 0


def test_passage_has_header_and_spans_parts():
    text = library.get_passage("Dracula", 10, 3)
    assert text.startswith("[Dracula by Bram Stoker, part 11-13 of ")
    single = library.get_passage("Dracula", 10)
    assert single.startswith("[Dracula by Bram Stoker, part 11 of ")
    assert len(text) > len(single)


def test_passage_count_is_capped():
    text = library.get_passage("Dracula", 0, 50)
    assert f"part 1-{library.MAX_PASSAGE_PARTS} of" in text


def test_passage_bounds():
    with pytest.raises(ValueError):
        library.get_passage("Dracula", 99999)
    with pytest.raises(ValueError):
        library.get_passage("Dracula", -1)


def test_body_parts_skip_front_matter_and_licence_tail():
    dracula = library.book_parts("Dracula")
    assert "CHAPTER I. Jonathan Harker" in dracula[1]  # the contents list
    assert library.body_parts("Dracula")[0].startswith("DRACULA\n\nCHAPTER I")

    romeo = library.body_parts("Romeo and Juliet")
    assert romeo[0].startswith("CHORUS.")  # the Prologue, not the cast list

    meditations = library.body_parts("The Meditations")
    assert not any("Copyright statement" in part for part in meditations)


def test_romeo_and_juliet_has_five_ordered_chapter_summaries():
    files = library.chapter_summary_files("Romeo and Juliet")
    assert [f.name for f in files] == [f"Chapter_{i}.md" for i in range(1, 6)]
    assert library.chapter_summary_files("Dracula") == []


def test_summary_round_trip(tmp_path):
    assert library.read_summary(tmp_path, "Dracula") is None
    assert library.read_summary(None, "Dracula") is None
    path = library.summary_file(tmp_path, "Dracula")
    assert path == tmp_path / "Dracula" / "summary.md"
    path.parent.mkdir(parents=True)
    path.write_text("word " * 1000, encoding="utf-8")
    assert library.read_summary(tmp_path, "Dracula")
    short = library.read_summary(tmp_path, "Dracula", max_chars=100)
    assert len(short) <= 110 and short.endswith("...")

def test_a_featured_book_is_always_picked():
    rng = random.Random(0)
    assert {library.pick_book(rng, "Dracula") for _ in range(50)} == {"BramStoker/Dracula.md"}