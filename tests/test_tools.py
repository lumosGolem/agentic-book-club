from pathlib import Path

import pytest
from google.adk.skills import load_skill_from_dir

import club_members.member_one.agent as kai
import club_members.member_three.agent as mack
import club_members.member_two.agent as river
from club_members import book_tools
from book_store import library

ROOT = Path(__file__).resolve().parents[1]


def tool_names(toolset):
    return [getattr(t, "__name__", type(t).__name__) for t in toolset]


def test_river_reads_but_does_not_post_or_invite():
    names = tool_names(river.river_skill_toolset)
    assert names == ["SkillToolset", "list_books", "get_book_excerpt"]


@pytest.mark.parametrize("module, attr", [(kai, "kai_skill_toolset"), (mack, "mack_skill_toolset")])
def test_members_can_read_and_recall_but_not_post(module, attr):
    names = tool_names(getattr(module, attr))
    assert names == ["SkillToolset", "list_books", "get_book_excerpt", "recall_book_summary"]
    assert "agent_post_message" not in names and "agent_join_channel" not in names


@pytest.mark.parametrize("skill_dir", sorted(ROOT.glob("club_members/*/skills/*/")))
def test_every_skill_loads(skill_dir):
    # Guards against invalid SKILL.md frontmatter, which would crash an agent at import.
    if (skill_dir / "SKILL.md").exists():
        assert load_skill_from_dir(skill_dir).name == skill_dir.name


def test_member_skills_are_identical():
    for skill in ("irc-etiquette", "book-summarisation"):
        one = (ROOT / "club_members/member_one/skills" / skill / "SKILL.md").read_text()
        three = (ROOT / "club_members/member_three/skills" / skill / "SKILL.md").read_text()
        assert one == three


def test_no_skill_or_prompt_hardcodes_a_book():
    text = " ".join(p.read_text() for p in ROOT.glob("club_members/**/SKILL.md"))
    text += " ".join(p.read_text() for p in ROOT.glob("club_members/*/prompts/prompts.py"))
    assert "ALWAYS" not in text
    assert "invite_members_to_room" not in text


def test_excerpt_tool_returns_passages_and_readable_errors():
    assert book_tools.get_book_excerpt("Dracula", 3).startswith("[Dracula by Bram Stoker, part 4 of")
    assert book_tools.get_book_excerpt("nope").startswith("Error: Unknown book")
    assert book_tools.get_book_excerpt("Dracula", 99999).startswith("Error: part must be")
    assert book_tools.list_books() == library.list_books()


def test_recall_tool_reads_the_members_own_notes(tmp_path):
    recall = book_tools.make_recall_tool(tmp_path)
    assert recall.__name__ == "recall_book_summary"
    assert "no notes on Dracula" in recall("Dracula")
    assert recall("nope").startswith("Error: Unknown book")
    path = library.summary_file(tmp_path, "Dracula")
    path.parent.mkdir(parents=True)
    path.write_text("my notes", encoding="utf-8")
    assert recall("Dracula") == "my notes"


def test_each_member_recalls_from_their_own_folder():
    import club_members.member_one.tools.tools as k
    import club_members.member_three.tools.tools as m
    assert k.NOTES_DIR != m.NOTES_DIR
    assert k.NOTES_DIR.parts[-4:-1] == ("member_one", "skills", "book-summarisation")
    assert m.NOTES_DIR.parts[-4:-1] == ("member_three", "skills", "book-summarisation")
