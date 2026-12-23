"""Lessons for all agents: only inside the marks, byte for byte outside of them, and in files that everyone reads."""

import subprocess

import pytest

from synapse.host.git import Git
from synapse.host.lessons import END, START, Damaged, File, commit, known, places, read, write

NEW = f"{START}\n## Lessons from earlier work\n\n- One.\n{END}\n"


def test_a_section_at_the_end():
    assert write("", ["One."], set()) == NEW
    assert write("Mine.\n", ["One."], set()) == "Mine.\n\n" + NEW
    assert write("Mine, without an end", ["One."], set()) == "Mine, without an end\n\n" + NEW
    text = write("Mine.\r\n", ["One.", "One."], set())
    assert text == "Mine.\r\n\r\n" + NEW.replace("\n", "\r\n") and read(text) == ["One."]


def test_only_the_section_changes():
    before, after = "# Rules\r\n\r\n- One.\r\n\t trailing  \r\n", "\r\n\r\n<!-- x -->\r\n- Two.\r\nno end"
    old = f"{before}{START}\r\n## My own heading\r\n\r\nMy words.\r\n- One.\r\n* Two.\r\n{END}{after}"
    new = write(old, ["Three.", "One."], {"Two."})
    assert new.startswith(before + START) and new.endswith(END + after)
    assert "## My own heading\r\n\r\nMy words.\r\n- One.\r\n- Three.\r\n" in new and read(new) == ["One.", "Three."]
    assert new.count("\n") == new.count("\r\n") and write(new, [], set()) == new


@pytest.mark.parametrize("text", [f"x\n{START}\n- One.\n", f"- One.\n{END}\n", f"{END}\n{START}\n", f"{NEW}{NEW}", f"{START}{NEW}"])
def test_damaged_marks_are_left_alone(text):
    with pytest.raises(Damaged):
        write(text, ["Two."], set())


def files(**text):
    names = {"agents": "AGENTS.md", "claude": "CLAUDE.md", "hidden": ".claude/CLAUDE.md"}
    return {names[k].lower(): File(names[k], "120000" if v == "link" else "100644", v) for k, v in text.items()}


@pytest.mark.parametrize("there, clis, wanted", [
    ({}, {"claude"}, ["AGENTS.md"]),  # Claude Code reads it as long as there is no CLAUDE.md
    ({"agents": "x"}, {"claude", "codex"}, ["AGENTS.md"]),
    ({"claude": "x"}, {"claude"}, ["CLAUDE.md"]),
    ({"claude": "x"}, {"claude", "codex"}, ["AGENTS.md", "CLAUDE.md"]),
    ({"claude": "x"}, {"claude", "opencode"}, ["CLAUDE.md"]),  # a new AGENTS.md would hide your CLAUDE.md from OpenCode
    ({"claude": "x"}, {"codex", "opencode"}, ["CLAUDE.md"]),
    ({"agents": "x", "claude": "x"}, {"claude"}, ["AGENTS.md", "CLAUDE.md"]),
    ({"agents": "x", "claude": "See @AGENTS.md"}, {"claude"}, ["AGENTS.md"]),  # it is read through the other one
    ({"agents": "x", "hidden": "@../AGENTS.md\n"}, {"claude"}, ["AGENTS.md"]),
    ({"agents": "x", "hidden": "x"}, {"claude"}, ["AGENTS.md", ".claude/CLAUDE.md"]),
    ({"agents": "x", "claude": "link"}, {"claude"}, ["AGENTS.md"]),
    ({"agents": "link", "claude": "x"}, {"codex"}, ["CLAUDE.md"]),
])  # fmt: skip
def test_which_files_get_them(there, clis, wanted):
    assert [f.name for f in places(files(**there), clis)] == wanted


@pytest.fixture
def repo(tmp_path):
    def run(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    run("init", "-q", "-b", "main")
    for key, value in (("user.name", "t"), ("user.email", "t@example.invalid"), ("core.autocrlf", "true")):
        run("config", key, value)
    (tmp_path / "Agents.md").write_bytes(b"caf\xe9, not UTF-8\n")
    (tmp_path / "a.py").write_bytes(b"A = 1\n")
    run("add", "-A")
    run("commit", "-qm", "base")
    return Git(tmp_path)


def lesson(text, replaces=""):
    return {"text": text, "replaces": replaces, "by": "claude-opus-1234"}


def test_a_commit_without_touching_the_folder(repo, tmp_path):
    index, main = tmp_path / ".git" / "lessons", repo("rev-parse", "main")
    made = commit(repo, index, main, main, [lesson("One."), lesson("Two.")], {"codex"}, "T1: lessons")
    assert made.changed == ["Agents.md"] and [x["text"] for x in made.words] == ["One.", "Two."] and not made.problem, "the name as you spelled it"
    raw = subprocess.run(["git", "show", f"{made.head}:Agents.md"], cwd=tmp_path, capture_output=True).stdout
    assert raw.startswith(b"caf\xe9, not UTF-8\n\n<!-- synapse") and b"\r" not in raw
    assert known(repo, made.head) == ["One.", "Two."] and known(repo, main) == []
    assert repo("status", "--porcelain") == "" and repo("rev-parse", "main") == main

    more = commit(repo, index, made.head, main, [lesson("Three.", "One.")], {"codex"}, "T1: more")
    assert known(repo, more.head) == ["Two.", "Three."]
    same = commit(repo, index, more.head, more.head, [lesson("Three.")], {"codex"}, "T2: nothing new")
    assert same.head == more.head and not same.words and not same.changed


def test_a_commit_with_damaged_marks(repo, tmp_path):
    (tmp_path / "Agents.md").write_text(f"{START}\n- One.\n", encoding="utf-8", newline="\n")
    repo("commit", "-qam", "damaged")
    main = repo("rev-parse", "main")
    made = commit(repo, tmp_path / ".git" / "lessons", main, main, [lesson("Two.")], {"codex"}, "T1: lessons")
    assert made.head == main and not made.changed and not made.words and "Agents.md" in made.problem
