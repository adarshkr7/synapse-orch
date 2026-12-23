"""Workspaces, secrets and merging, on real git repositories."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys

import pytest

from synapse.host import github, scan
from synapse.host.checks import Runner
from synapse.host.git import Git, GitError
from synapse.host.github import Offline
from synapse.host.workspaces import Below, Order, SecretFound, Workspaces, compose

KEY = "AKIA" + "ABCDEFGHIJKLMNOP"
FILES = {"a.py": "A = 1\n\n\n\n\n\nZ = 26\n", "b.py": "B = 1\n", "data/big.txt": "big\n", ".gitignore": "__pycache__/\n.env\nshared/\n"}


@pytest.fixture(scope="session")
def template(tmp_path_factory):
    root = tmp_path_factory.mktemp("template") / "project"
    root.mkdir()
    git = Git(root)
    git("init", "-q", "-b", "main")
    for name, text in FILES.items():
        (root / name).parent.mkdir(exist_ok=True)
        (root / name).write_bytes(text.encode())
    git("add", "-A")
    git("commit", "-qm", "base")
    return root


@pytest.fixture(params=["false", "true"], ids=["lf", "crlf"])
def repo(tmp_path, request, template):
    root = tmp_path / "my project"
    shutil.copytree(template, root)
    git = Git(root)
    git("config", "core.autocrlf", request.param)
    data = tmp_path / "data"
    data.mkdir()
    return Workspaces(git, data)


def order(task="T1", attempt=1, agent="one", **more):
    return Order(agent, task, attempt, **more)


def main(ws):
    return ws.git.commit_of("main")


def show(ws, commit, name):
    return ws.git("show", f"{commit}:{name}")


def commit_on(ws, start, files, message="x"):
    """A commit made without touching any folder."""
    index = {"GIT_INDEX_FILE": str(ws.data / "index")}
    ws.git("read-tree", start, env=index)
    for name, text in files.items():
        blob = ws.git("hash-object", "-w", "--stdin", text=text)
        ws.git("update-index", "--add", "--cacheinfo", f"100644,{blob},{name}", env=index)
    return ws.git("commit-tree", ws.git("write-tree", env=index), "-p", start, "-m", message)


def test_your_own_folder_never_changes(repo):
    before = repo.git("status", "--porcelain")
    repo.prepare(order(), main(repo))
    (repo.of("one") / "a.py").write_text("A = 2\n")
    repo.save(repo.of("one"), "synapse/work/T1-1", "save")
    assert repo.git("status", "--porcelain") == before == ""
    assert repo.git("rev-parse", "--abbrev-ref", "HEAD") == "main"


def test_a_line_ending_setting_does_not_look_like_a_change(repo):
    repo.prepare(order(), main(repo))
    assert repo.changes(repo.of("one")) == []
    assert repo.save(repo.of("one"), "synapse/work/T1-1", "save") == main(repo)


def test_nothing_reaches_the_next_task(repo):
    folder = repo.of("one")
    repo.prepare(order(), main(repo))
    (folder / "b.py").write_text("B = 3\n")
    (folder / "stray.txt").write_text("late\n")
    result = repo.prepare(order("T2"), main(repo))
    assert (folder / "b.py").read_text() == "B = 1\n" and not (folder / "stray.txt").exists()
    assert set(result["stale"]) >= {"b.py"} and repo.holds(folder) == ("T2", 1)
    assert show(repo, "synapse/work/T1-1", "stray.txt") == "late", "it was saved to the old task first"


def test_a_new_attempt_continues_from_the_unsaved_work(repo):
    repo.prepare(order(), main(repo))
    (repo.of("one") / "b.py").write_text("B = 9\n")
    result = repo.prepare(order(attempt=2, base=main(repo)), main(repo))
    assert (repo.of("one") / "b.py").read_text() == "B = 9\n" and result["base"] == main(repo)


def test_another_agent_continues_from_the_last_save(repo):
    repo.prepare(order(), main(repo))
    (repo.of("one") / "b.py").write_text("B = 9\n")
    head = repo.save_left("one", "T1", aside=False)
    repo.prepare(order(attempt=2, agent="two", base=main(repo), saved=head), main(repo))
    assert (repo.of("two") / "b.py").read_text() == "B = 9\n"
    assert repo.save_left("one", "T7", aside=False) == "", "it never held T7"


def test_a_secret_is_never_committed(repo):
    folder = repo.of("one")
    repo.prepare(order(), main(repo))
    (folder / "b.py").write_text(f"B = 2\nKEY = '{KEY}'\n")
    with pytest.raises(SecretFound) as caught:
        repo.save(folder, "synapse/work/T1-1", "save")
    found = caught.value.found[0]
    assert (found.path, found.line) == ("b.py", 2) and KEY not in str(found.to_dict())
    with pytest.raises(SecretFound):
        repo.prepare(order("T2"), main(repo))
    assert KEY not in repo.git("log", "-p", "--all")
    repo.save(folder, "synapse/work/T1-1", "save", aside=True)
    assert KEY not in repo.git("log", "-p", "--all") and (folder / "b.py").read_text() == "B = 1\n"
    assert KEY in (repo.data / "set-aside" / "one" / "b.py").read_text(), "it is kept, but not in the project"


def test_you_can_allow_a_false_alarm(repo):
    folder = repo.of("one")
    repo.prepare(order(), main(repo))
    (folder / "b.py").write_text(f"EXAMPLE = '{KEY}'\n")
    repo.configure({}, [scan.fingerprint(KEY)])
    assert KEY in show(repo, repo.save(folder, "synapse/work/T1-1", "save"), "b.py")


def test_commits_made_by_the_agent_are_scanned_too(repo):
    folder = repo.of("one")
    repo.prepare(order(), main(repo))
    (folder / "b.py").write_text(f"KEY = '{KEY}'\n")
    repo.git("commit", "-qam", "sneaky", cwd=folder)
    with pytest.raises(SecretFound):
        repo.save(folder, "synapse/work/T1-1", "save")
    (folder / "b.py").write_text("B = 5\n")
    repo.git("switch", "-q", "-c", "elsewhere", cwd=folder)
    head = repo.save(folder, "synapse/work/T1-1", "save")
    assert show(repo, head, "b.py") == "B = 5" and repo.git("log", "--format=%s", f"main..{head}") == "save"
    assert repo.holds(folder) == ("T1", 1)


@pytest.mark.parametrize("text", [f"x = '{KEY}'", "-----BEGIN RSA " + "PRIVATE KEY-----", "ghp_" + "a1B2" * 9, "API_KEY = 'q8Zr1Lk9Wm2Xc7Vb4Nt6'", "postgres://me:hunter22pass@db.example/x"])
def test_what_looks_like_a_secret(text):
    assert scan.in_text(text) and "[removed]" in scan.redact(text)


@pytest.mark.parametrize("text", ["password = input('password')", "token = 'your-token-goes-here'", "secret = os.environ['SECRET_KEY_OF_APP']", "https://example.com/a:b@c", "sk-learn is a library", "key = 'aaaaaaaaaaaaaaaaaaaa'"])
def test_what_does_not(text):
    assert not scan.in_text(text)


def test_copied_and_linked_files_stay_out_of_git_and_survive_removal(repo):
    root = repo.git.root
    (root / ".gitignore").write_text((root / ".gitignore").read_text() + "*.db\n")
    repo.git("commit", "-qam", "ignore databases")
    (root / "local.db").write_text("one\n")
    (root / "shared").mkdir()
    (root / "shared" / "model.bin").write_text("weights")
    repo.configure({"copy": "local.db", "link": "shared, data"}, [])
    repo.prepare(order(), main(repo))
    folder = repo.of("one")
    assert (folder / "local.db").read_text() == "one\n" and (folder / "shared" / "model.bin").read_text() == "weights"
    (folder / "local.db").write_text("two\n")
    (folder / "b.py").write_text("B = 2\n")
    assert repo.changes(folder) == ["b.py"]
    head = repo.save(folder, "synapse/work/T1-1", "save")
    assert repo.git("diff", "--name-only", "main", head) == "b.py"
    runner = Runner(repo, repo.data)
    runner.place(head)
    runner.place(main(repo))
    repo.remove(folder)
    repo.remove(repo.check)
    assert not folder.exists() and (root / "shared" / "model.bin").read_text() == "weights" and (root / "data" / "big.txt").exists()


def test_a_move_cut_off_by_a_crash_is_completed(repo):
    folder = repo.of("one")
    repo.prepare(order(), main(repo))
    new = commit_on(repo, "main", {"b.py": "B = 7\n"})
    real = repo._finish_move
    repo._finish_move = lambda f: None  # the crash: written down, but not done
    repo._move(folder, "synapse/work/T1-1", new)
    repo._finish_move = real
    assert (folder / "b.py").read_text() == "B = 1\n"
    assert repo.save(folder, "synapse/work/T1-1", "save") == new and (folder / "b.py").read_text() == "B = 7\n"


def test_a_half_made_workspace_is_made_again(repo):
    repo.prepare(order(), main(repo))
    (repo.of("one") / ".git").unlink()
    repo.prepare(order(attempt=2), main(repo))
    assert (repo.of("one") / "a.py").exists() and repo.holds(repo.of("one")) == ("T1", 2)


def test_a_conflict_is_marked_in_the_file(repo):
    repo.prepare(order(), main(repo))
    folder = repo.of("one")
    (folder / "b.py").write_text("AGENT = 1\n")
    new = commit_on(repo, "main", {"b.py": "YOU = 1\n"})
    repo.git("update-ref", "refs/synapse/new", new)
    result = repo.prepare(order(attempt=2, base=main(repo), main=True), new)
    assert result["clash"] == ["b.py"] and repo.marks_left(folder, ["b.py", "gone.py"]) == ["b.py"]
    (folder / "b.py").write_text("YOU = 1\nAGENT = 1\n")
    assert repo.marks_left(folder, ["b.py"]) == []
    head = repo.save(folder, "synapse/work/T1-2", "save")
    assert repo.git.own_files(main(repo), head) == ["b.py"], "what came from main is not the agent's change"


def test_repeating_a_step_after_a_crash_gives_the_same_answer(repo):
    repo.prepare(order(), main(repo))
    (repo.of("one") / "b.py").write_text("AGENT = 1\n")
    new = commit_on(repo, "main", {"b.py": "YOU = 1\n"})
    o = order(base=main(repo), main=True)
    first = repo.merge_in(o, new)
    assert first["clash"] == ["b.py"] and first["stale"] == ["b.py"]
    assert repo.merge_in(o, new) == first, "the conflict must not be forgotten"
    o = order(attempt=2, base=main(repo), saved=first["saved"])
    assert repo.prepare(o, new) == repo.prepare(o, new)


def test_squash_merged_work_causes_no_false_conflict_and_loses_nothing(repo):
    git, start = repo.git, main(repo)
    one = commit_on(repo, start, {"a.py": FILES["a.py"].replace("A = 1", "A = 5")})
    two = commit_on(repo, one, {"a.py": FILES["a.py"].replace("A = 1", "A = 6")})
    moved = commit_on(repo, start, {"b.py": "B = 1000\n"})
    two, _ = git.merge(two, moved, "update from main")
    two = commit_on(repo, two, {"b.py": "B = 1\n"})  # puts back a line that main had changed
    squashed = commit_on(repo, moved, {"a.py": FILES["a.py"].replace("A = 1", "A = 5")})
    o = order("T2", base=one, has={"T1": one}, stack=[Below("T1", one, "done")])
    made = compose(git, o, two, squashed)
    assert made.clash == [] and made.stack == [] and show(repo, made.head, "b.py") == "B = 1" and "A = 6" in show(repo, made.head, "a.py")
    assert git.tree(made.under) == git.tree(squashed) and git.included(one, squashed)


def test_rejected_work_is_taken_out_again(repo):
    git, start = repo.git, main(repo)
    one = commit_on(repo, start, {"a.py": FILES["a.py"].replace("A = 1", "A = 99"), "only_t1.py": "X = 1\n"})
    two = commit_on(repo, one, {"a.py": FILES["a.py"].replace("A = 1", "A = 99").replace("Z = 26", "Z = 27")})
    o = order("T2", base=start, has={"T1": one}, stack=[Below("T1", one, "gone")], rebuild=True)
    # its own work starts after T1 was merged in
    o.base = one
    made = compose(git, o, two, start)
    text = show(repo, made.head, "a.py")
    assert "A = 1\n" in text and "Z = 27" in text and made.base == start and made.has == {}
    assert "only_t1.py" not in git("ls-tree", "--name-only", made.head)


def test_an_older_version_was_merged_than_the_one_built_on(repo):
    git, start = repo.git, main(repo)
    merged = commit_on(repo, start, {"b.py": "B = 2\n"})
    newer = commit_on(repo, merged, {"c.py": "not merged\n"})
    two = commit_on(repo, newer, {"d.py": "D = 1\n"})
    squashed = commit_on(repo, start, {"b.py": "B = 2\n"})
    made = compose(git, order("T2", base=newer, has={"T1": newer}, stack=[Below("T1", merged, "done")]), two, squashed)
    assert sorted(git.differs(squashed, made.head)) == ["d.py"], "c.py must not reach main through T2"


def test_the_check_workspace_holds_exactly_the_commit(repo, tmp_path):
    runner = Runner(repo, repo.data)
    runner.configure({"test": f'"{sys.executable}" -c "import b, os; assert b.B == 2; assert not os.path.exists(\'left.txt\')"'})
    good, bad = commit_on(repo, "main", {"b.py": "B = 2\n"}), main(repo)
    folder = runner.place(good)
    (folder / "left.txt").write_text("from an earlier run")
    assert not runner.try_it(folder).ok
    assert runner.try_it(runner.place(good)).ok
    second = (folder / "b.py").stat()
    runner.place(bad)
    os.utime(folder / "b.py", ns=(second.st_atime_ns, second.st_mtime_ns))  # changed within the same second, and still as long as before
    failed = runner.try_it(folder)
    assert not failed.ok and "AssertionError" in failed.text


def test_setup_runs_before_tests_and_its_failure_is_told(repo):
    runner = Runner(repo, repo.data)
    runner.configure({"setup": "echo ready> ready.txt", "test": "type ready.txt" if os.name == "nt" else "cat ready.txt"})
    assert runner.try_it(runner.place(main(repo))).ok
    runner.configure({"setup": "echo no packages && exit 3"})
    failed = runner.try_it(runner.place(main(repo)))
    assert not failed.ok and "setup command failed" in failed.text and "no packages" in failed.text


def test_work_branches_go_after_the_merge(repo):
    repo.prepare(order(), main(repo))
    (repo.of("one") / "b.py").write_text("B = 2\n")
    repo.prepare(order("T2"), main(repo))
    repo.sweep({"T1"})
    assert "T1" not in repo.git("branch", "--list") and "synapse/work/T2-1" in repo.git("branch", "--list")


def test_file_names_with_spaces_and_accents(repo):
    repo.prepare(order(), main(repo))
    name = "grüße und mehr.txt"
    (repo.of("one") / name).write_text("hi\n", encoding="utf-8")
    assert repo.changes(repo.of("one")) == [name]
    head = repo.save(repo.of("one"), "synapse/work/T1-1", "save")
    assert repo.git.own_files(main(repo), head) == [name]


def test_git_is_new_enough():
    out = subprocess.run(["git", "--version"], capture_output=True, text=True).stdout
    assert out.startswith("git version")


@pytest.mark.parametrize("script, kind", [
    ("sys.exit(1)", Offline),  # no reason given
    ("time.sleep(30)", Offline),
    ("sys.exit('error connecting to api.github.com')", Offline),
    ("sys.exit('HTTP 422: a pull request already exists')", GitError),
])  # fmt: skip
def test_what_is_tried_again_at_github_and_what_is_a_real_problem(tmp_path, monkeypatch, script, kind):
    monkeypatch.setenv("SYNAPSE_GH", json.dumps([sys.executable, "-c", f"import sys, time; {script}"]))
    monkeypatch.setattr(github, "TIMEOUT", 3)
    with pytest.raises(kind):
        github.GitHub(Git(tmp_path), "test/shop").open_ones()


def test_a_remote_that_cannot_be_read_is_tried_again(repo):
    repo.git("config", "remote.origin.url", str(repo.git.root / "nothing-here"))
    with pytest.raises(Offline):
        github.GitHub(repo.git, "test/shop").remote("fetch", "-q", "origin")
