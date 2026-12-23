"""Your .env files: read and changed without harm, and agents get exactly what you chose."""

import json
import os

import pytest
from test_real import compiled, git, make, template  # noqa: F401  (fixtures)

from synapse.core.kernel import Refused
from synapse.host import envfiles
from synapse.host.envfiles import MARK, EnvFiles, entries, plain, quoted
from synapse.host.git import Git
from synapse.host.workspaces import Order, SecretFound, Workspaces

SECRET = "hunter2-but-much-longer"
TEXT = f"""# the old one was {SECRET}-old
export DATABASE_URL="postgres://me:{SECRET}@db/shop" # production!
LOG_LEVEL=info
STRIPE_KEY='sk_test_1234567890abcdef'
EMPTY=
PEM="-----BEGIN
line two=x
-----END"
"""


@pytest.fixture
def project(tmp_path):
    root, data = tmp_path / "my shop", tmp_path / "data"
    root.mkdir()
    data.mkdir()
    g = Git(root)
    g("init", "-q", "-b", "main")
    (root / ".gitignore").write_text(".env\nnode_modules/\ndata/\n")
    (root / "a.py").write_text("A = 1\n")
    (root / "backend").mkdir()
    (root / "backend" / "b.py").write_text("B = 1\n")
    (root / ".env.example").write_text("LOG_LEVEL=\nSENTRY_DSN=\n")
    g("add", "-A")
    g("commit", "-qm", "base")
    (root / ".env").write_bytes(TEXT.encode())
    ws = Workspaces(g, data)
    yield ws
    g.close()


def given(ws, file=".env"):
    return {n: plain(m["value"]) for n, m in entries(ws.env.for_agents()[file]).items()}


# ---- reading and writing the file ----


def test_every_common_way_to_write_a_variable_is_understood():
    found = {n: plain(m["value"]) for n, m in entries(TEXT).items()}
    assert found == {"DATABASE_URL": f"postgres://me:{SECRET}@db/shop", "LOG_LEVEL": "info", "STRIPE_KEY": "sk_test_1234567890abcdef", "EMPTY": "", "PEM": "-----BEGIN\nline two=x\n-----END"}
    odd = 'A = spaced out \nB=has#hash\nC=x # note\nD="open\nE=\'a "b" c\'\n #F=1\nG=1\nG=2\nnot a line\n'
    assert {n: plain(m["value"]) for n, m in entries(odd).items()} == {"A": "spaced out", "B": "has#hash", "C": "x", "D": '"open', "E": 'a "b" c', "G": "2"}


@pytest.mark.parametrize("value", ["", "x", "a b", "it's", 'say "hi"', "a#b", " # ", "$HOME", "a\\nb", "two\nlines", "C:\\new\\table", "'", '"', "'\"$`\\", "ü 漢", "=", "x=1&y=2"])
def test_any_value_comes_back_as_it_was(value):
    written = f"BEFORE=1\nX={quoted(value)}\nAFTER=2\n"
    assert {n: plain(m["value"]) for n, m in entries(written).items()} == {"BEFORE": "1", "X": value, "AFTER": "2"}


@pytest.mark.parametrize("line", ["\n", "\r\n"])
def test_a_change_leaves_everything_else_as_it_was(project, line):
    path = project.git.root / ".env"
    before = b"\xef\xbb\xbf" + TEXT.replace("\n", line).encode()
    path.write_bytes(before)
    project.env.set(".env", "LOG_LEVEL", "debug")
    assert path.read_bytes() == before.replace(b"LOG_LEVEL=info", b"LOG_LEVEL=debug")
    project.env.set(".env", "NEW_ONE", "a b")
    assert path.read_bytes().endswith(f"-----END\"{line}NEW_ONE='a b'{line}".encode())
    project.env.remove(".env", "NEW_ONE")
    project.env.set(".env", "LOG_LEVEL", "info")
    assert path.read_bytes() == before
    assert os.listdir(project.git.root).count(".env") == 1 and not [n for n in os.listdir(project.git.root) if n.endswith(".tmp")]


def test_a_new_file_is_kept_out_of_git(tmp_path):
    root = tmp_path / "p"
    root.mkdir()
    (tmp_path / "data").mkdir()
    g = Git(root)
    g("init", "-q")
    env = EnvFiles(root, tmp_path / "data", g)
    assert "ignored on this computer now" in env.set(".env", "A", "1") and env.set(".env", "A", "2") == ""
    assert g("status", "--porcelain", "--untracked-files=all") == "" and (root / ".env").read_text() == "A=2\n"


def test_only_env_files_can_be_changed(project):
    for wrong in ("a.py", "../x/.env", "C:/x/.env", ".env.example", "backend/.env"):
        with pytest.raises(Refused):
            project.env.set(wrong, "A", "1")
    for wrong in ("", "1A", "A B", "A=B", "A\nB"):
        with pytest.raises(Refused):
            project.env.set(".env", wrong, "1")


# ---- what agents get ----


def test_agents_get_nothing_until_you_say_so(project):
    text = project.env.for_agents()[".env"]
    assert given(project) == {} and SECRET not in text and "sk_test" not in text
    assert "Held back: DATABASE_URL, LOG_LEVEL, STRIPE_KEY, EMPTY, PEM." in text
    project.env.give(".env", "LOG_LEVEL", "real")
    project.env.give(".env", "PEM", "real")
    project.env.give(".env", "DATABASE_URL", "test", "postgres://localhost/test db")
    assert given(project) == {"LOG_LEVEL": "info", "PEM": "-----BEGIN\nline two=x\n-----END", "DATABASE_URL": "postgres://localhost/test db"}
    assert SECRET not in project.env.for_agents()[".env"]
    project.env.give(".env", "LOG_LEVEL", "nothing")
    assert "LOG_LEVEL" not in given(project)
    with pytest.raises(Refused, match="no test value"):
        project.env.give(".env", "LOG_LEVEL", "test")


def test_what_you_see_has_no_values(project):
    project.env.give(".env", "DATABASE_URL", "test", "test-value-here")
    (file,) = project.env.overview()
    assert {v["name"]: v["give"] for v in file["variables"]} == {"DATABASE_URL": "test", "LOG_LEVEL": "nothing", "STRIPE_KEY": "nothing", "EMPTY": "nothing", "PEM": "nothing"}
    assert file["missing"] == ["SENTRY_DSN"] and file["ignored"] and not file["tracked"]
    said = json.dumps(project.env.overview())
    assert not any(x in said for x in (SECRET, "sk_test", "info", "test-value-here"))
    assert project.env.value(".env", "LOG_LEVEL", "real") == "info" and project.env.value(".env", "DATABASE_URL", "test") == "test-value-here"


def test_files_in_other_folders_and_in_git(project):
    root = project.git.root
    for name in ("node_modules/x/.env", "backend/.env", "data/.env"):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text("LOG_LEVEL=1\nONLY=2\n")
    (root / ".env.shared").write_text("IN_GIT=1\n")
    project.git("add", "-f", ".env.shared")
    found = {f["file"]: f for f in project.env.overview()}
    assert list(found) == [".env", "backend/.env", ".env.shared"] and found[".env.shared"]["tracked"]
    assert project.env.find("ONLY") == "backend/.env" and project.env.find("backend/.env:LOG_LEVEL") == "backend/.env"
    with pytest.raises(Refused, match="several files"):
        project.env.find("LOG_LEVEL")
    with pytest.raises(Refused, match="no variable"):
        project.env.find("NOPE")


def test_a_file_that_is_in_git_is_never_changed(project):
    """Also not one that got there after you had chosen a test value for it."""
    ws, env = project, project.env
    env.give(".env", "LOG_LEVEL", "test", "debug")
    ws.git("add", "-f", ".env")
    ws.git("commit", "-qm", "oops")
    before = (ws.git.root / ".env").read_bytes()
    assert [(f["file"], f["tracked"]) for f in env.overview()] == [(".env", True)]
    for change in (lambda: env.set(".env", "LOG_LEVEL", "x"), lambda: env.remove(".env", "LOG_LEVEL"), lambda: env.give(".env", "LOG_LEVEL", "real"), lambda: env.value(".env", "LOG_LEVEL", "real")):
        with pytest.raises(Refused, match="is in git"):
            change()
    assert (ws.git.root / ".env").read_bytes() == before and env.for_agents() == {} and env.gives("LOG_LEVEL") == ".env"


def test_workspaces_follow_your_file_and_never_change_it(project):
    root = project.git.root
    (root / "data").mkdir()
    (root / "data" / ".env").write_text("IN_LINK=1\n")
    project.configure({"link": "data/", "copy": "backend"}, [])
    (root / "backend" / ".env").write_text("B=secret-of-backend\n")
    before = {n: (root / n).read_bytes() for n in (".env", "backend/.env", "data/.env")}
    folder = project.create(project.of("one"), "main")
    assert (folder / ".env").read_text().startswith(MARK) and "secret-of-backend" not in (folder / "backend/.env").read_text()
    assert (folder / "data" / ".env").read_text() == "IN_LINK=1\n"  # shared folders are shared as they are
    project.env.give(".env", "LOG_LEVEL", "real")
    project.share_env()
    assert "LOG_LEVEL=info" in (folder / ".env").read_text()
    project.env.give(".env", "LOG_LEVEL", "nothing")
    project.share_env()
    assert "LOG_LEVEL=info" not in (folder / ".env").read_text()
    assert project.changes(folder) == []  # nothing that could be committed
    (root / "backend/.env").unlink()
    project.env.files(0)
    project.share_env()
    assert not (folder / "backend/.env").exists()
    project.remove(folder)
    before.pop("backend/.env")
    assert before == {n: (root / n).read_bytes() for n in before}


def test_a_real_value_is_never_committed(project):
    project.env.give(".env", "DATABASE_URL", "real")
    folder = project.create(project.of("one"), "main")
    project.prepare(Order("one", "T1", 1), "main")
    (folder / "a.py").write_text(f"A = 'postgres://me:{SECRET}@db/shop'\n")
    with pytest.raises(SecretFound) as caught:
        project.save(folder, "synapse/work/T1-1", "x")
    assert "the value of DATABASE_URL" in {f.what for f in caught.value.found}
    (folder / "a.py").write_text("A = 'info'  # an ordinary word is fine\n")
    assert project.save(folder, "synapse/work/T1-1", "x")


def test_which_values_are_looked_for(project):
    assert not envfiles.private("LOG_LEVEL", "information") and not envfiles.private("NODE_ENV", "production")
    assert not envfiles.private("NEXT_PUBLIC_TOKEN", "abcdefgh12345678") and not envfiles.private("PASSWORD", "short")
    assert envfiles.private("DB_PASSWORD", "correcthorse") and envfiles.private("API_KEY", "abcdefgh12345678")
    assert project.env.redact(f"I used {'postgres://me:' + SECRET + '@db/shop'} and info") == "I used [the value of DATABASE_URL] and info"


# ---- with the real background process, helper and tools ----


@pytest.mark.parametrize("make", [False], indirect=True, ids=["local"])
def test_an_agent_asks_for_a_variable_and_gets_it(make):  # noqa: F811
    w = make(False)
    w.call("env_set", file=".env", name="API_TOKEN", value=SECRET)
    w.call("env_set", file=".env", name="LOG_LEVEL", value="info")
    a = w.agent("claude")
    mine = w.root / ".synapse/local/worktrees" / a.code / ".env"
    w.until(lambda: mine.exists() and "Held back: API_TOKEN, LOG_LEVEL" in mine.read_text())
    task = w.add("use the api", a)
    a.take()
    assert "Asked" in a.use("variable", name="API_TOKEN", why=f"to call the api, not {SECRET}")
    (x,) = w.state.approvals.values()
    assert x.data == {"variable": "API_TOKEN"} and "the value of API_TOKEN" in x.text
    with pytest.raises(Refused, match="/env API_TOKEN"):
        w.call("approve", number=x.number)
    with pytest.raises(Refused, match="kept in the history"):
        w.call("answer", number=x.number, text=f"it is {SECRET}")
    with pytest.raises(Refused, match="no test value"):
        w.call("env_give", name="API_TOKEN", how="test")
    w.call("env_test", file=".env", name="API_TOKEN", value="for-agents-only")
    assert "API_TOKEN is in .env in your copy now" in a.hear()
    assert "API_TOKEN=for-agents-only" in mine.read_text() and "already in .env" in a.use("variable", name="API_TOKEN", why="again")
    (w.root / ".env").write_text(f"API_TOKEN={SECRET}\nLOG_LEVEL=debug\nNEW=1\n")  # in your own editor
    w.until(lambda: "Held back: LOG_LEVEL, NEW" in mine.read_text())
    a.use("report", text=f"The token is {SECRET}")
    assert not a.failed
    assert w.task(task).status == "active"
    log = b"".join(p.read_bytes() for p in w.data.glob("events.db*"))
    assert SECRET.encode() not in log and b"for-agents-only" not in log and b"API_TOKEN" in log
    assert SECRET not in (w.data / "service.log").read_text(encoding="utf-8")
