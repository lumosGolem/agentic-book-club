import asyncio
import random

import pytest

import club_members.summarise as summ
from book_store import library
from tests.test_orchestrator import FakeLlm, PROMPTS, REQUESTS


def make_ask(note="a note", calls=None):
    async def ask(prompt: str) -> str:
        if calls is not None:
            calls.append(prompt)
        return note

    return ask


# --- what gets read ---

def test_romeo_and_juliet_is_read_from_its_chapter_summaries():
    sections = summ.sections_for("Romeo and Juliet")
    assert len(sections) == 5
    assert sections[0].startswith("**THE PROLOGUE**")


def test_long_books_are_cut_into_bounded_sections():
    sections = summ.sections_for("Dracula")
    assert 60 <= len(sections) <= 90
    # A section may overshoot by at most one part.
    assert all(len(s) <= summ.SECTION_CHARS + library.EXCERPT_CHARS * 2 for s in sections)
    # The contents list is skipped; reading starts at chapter one.
    assert sections[0].startswith("DRACULA\n\nCHAPTER I")


# --- map and reduce ---

async def test_short_book_is_one_map_per_section_plus_a_final_pass():
    calls = []
    summary, sections = await summ.summarise_book(make_ask("note", calls), "Romeo and Juliet")
    assert sections == 5
    assert len(calls) == 5 + 1
    assert "section 1 of 5" in calls[0] and "section 5 of 5" in calls[4]
    assert calls[-1].count("note") >= 5  # the final prompt carries every section's note
    assert summary == "note"


async def test_long_book_merges_notes_before_the_final_pass():
    calls = []
    ask = make_ask("x" * 400, calls)  # 70+ sections x 400 chars is well over the budget
    summary, sections = await summ.summarise_book(ask, "Dracula")
    merges = [c for c in calls if c.startswith("These are your notes")]
    assert sections > 60
    assert merges, "notes should be merged once they exceed the budget"
    assert len(calls) == sections + len(merges) + 1
    # Merged notes stay in reading order: the final prompt is built last.
    assert calls[-1].startswith("Write your final recollection")


async def test_merging_terminates_even_if_the_model_is_wordy():
    summary, _ = await summ.summarise_book(make_ask("y" * 20_000), "Dracula")
    assert summary == "y" * 20_000


async def test_requests_are_limited_to_a_few_at_once():
    running, peak = 0, 0

    async def ask(prompt: str) -> str:
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0.01)
        running -= 1
        return "n"

    await summ.summarise_book(ask, "Dracula")
    assert 1 < peak <= summ.CONCURRENCY


# --- files ---

def test_notes_file_format_and_location(tmp_path):
    path = summ.write_summary(tmp_path, "Dracula", "Kai", "A tale of woe.", 71)
    assert path == tmp_path / "Dracula" / "summary.md"
    text = path.read_text()
    assert text.startswith("# Dracula\n- Author: Bram Stoker\n- Written by: Kai\n- Sections: 71")
    assert text.rstrip().endswith("A tale of woe.")
    # The same file is what the recall tool reads.
    assert "A tale of woe." in library.read_summary(tmp_path, "Dracula")


# --- the whole job, with a stand-in model ---

@pytest.fixture
def stand_in_models(monkeypatch):
    import club_members.member_one.agent as kai
    import club_members.member_three.agent as mack

    for module in (kai, mack):
        monkeypatch.setattr(module, "build_member_model", lambda m=module: FakeLlm(model=m.MODEL_ID))
    PROMPTS.clear()
    REQUESTS.clear()


async def test_job_writes_each_members_notes_and_skips_existing(tmp_path, stand_in_models):
    written = await summ.run(["Kai", "Mack"], ["Romeo and Juliet"], output_root=tmp_path)
    assert sorted(p.relative_to(tmp_path).as_posix() for p in written) == [
        "kai/RomeoJuliet/summary.md",
        "mack/RomeoJuliet/summary.md",
    ]
    model_calls = len(PROMPTS)
    assert model_calls == 2 * (5 + 1)

    # Second run: everything exists, so nothing is written and no model is called.
    assert await summ.run(["Kai", "Mack"], ["Romeo and Juliet"], output_root=tmp_path) == []
    assert len(PROMPTS) == model_calls

    # --force rewrites.
    forced = await summ.run(["Kai"], ["Romeo and Juliet"], force=True, output_root=tmp_path)
    assert len(forced) == 1


async def test_summariser_speaks_as_the_member_and_has_no_tools(tmp_path, stand_in_models):
    await summ.run(["Mack"], ["Romeo and Juliet"], output_root=tmp_path)
    assert REQUESTS, "the stand-in model should have been called"
    for request in REQUESTS:
        persona = str(request.config.system_instruction)
        assert "You are 'Mack'" in persona, "the note-taker should speak in Mack's persona"
        assert not request.config.tools, "note-taking must not expose any tools or skills"
