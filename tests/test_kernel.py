"""One test per promise in ARCHITECTURE.md."""

import pytest

from synapse.core.state import ACTIVE, CANCELLED, CHECKING, DONE, HELD, IN_REVIEW, OFFERED, PASSED, QUEUED


def finish(w, agent, attempt, ok=True, **how):
    w.do("finish", agent=agent, attempt=attempt, summary="done")
    w.listen(agent)
    t = w.task_of(agent)
    w.do("checked", task=t.id, attempt=t.attempt, ok=ok, **how)


def status(w, task):
    return w.k.state.tasks[task].status


def test_a_task_goes_from_prompt_to_done(world):
    a = world.join("claude", "opus")
    assert a.startswith("claude-opus-") and len(a.rsplit("-", 1)[1]) == 4
    assert world.listen(a) is None
    task = world.do("add", text="Fix the login bug")["task"]
    offer = world.k.message_for(a)
    assert "Fix the login bug" in offer and world.task_of(a).code in offer
    attempt = world.accept(a, ["src/login.py", "tests/**"])
    assert [k for k in world.k.state.locks] == ["src/login.py"]
    finish(world, a, attempt)
    assert status(world, task) == PASSED and not world.k.state.locks and world.k.state.agents[a].task is None
    world.do("in_review", task=task)
    assert status(world, task) == IN_REVIEW
    world.do("merged", task=task)
    assert status(world, task) == DONE


def test_a_code_belongs_to_one_offer(world):
    a = world.join("claude")
    world.listen(a)
    world.do("add", text="x")
    world.k.message_for(a)
    code = world.task_of(a).code
    first = world.do("accept", code=code, files=["a.py"], done_when="")
    seq = world.k.state.seq
    assert world.do("accept", code=code, files=["a.py"], done_when="") == first and world.k.state.seq == seq, "same answer, nothing new"
    world.do("finish", agent=a, attempt=first["attempt"], summary="")
    assert "not valid" in world.refused("accept", code=code, files=[], done_when="")
    assert "not valid" in world.refused("accept", code="", files=[], done_when="")


def test_nothing_may_be_edited_before_accept(world):
    a = world.join("claude")
    world.listen(a)
    world.do("add", text="x")
    assert "Accept" in world.refused("edit", session="s-claude", files=["a.py"])
    assert "not connected" in world.refused("edit", session="someone who never joined", files=["a.py"])


def test_two_agents_never_hold_one_file(world):
    a, _, na = world.start("claude")
    b, _, nb = world.start("codex")
    world.do("edit", session="s-claude", files=["src/a.py"])
    for spelling in ("src/a.py", "SRC\\A.py", "./src/../src/a.py"):
        assert a in world.refused("edit", session="s-codex", files=[spelling])
    assert not world.do("lock", agent=b, attempt=nb, files=["src/a.py", "b.py"])["granted"]
    assert "b.py" not in world.k.state.locks, "all or none"
    assert world.listen(b) is None
    finish(world, a, na)
    assert "You now hold src/a.py, b.py" in world.k.message_for(b)
    assert world.k.state.locks["src/a.py"].agent == b


def test_first_come_first_served(world):
    a, _, na = world.start("claude", files=["x.py"])
    b, _, nb = world.start("codex")
    c, _, nc = world.start("agy")
    world.do("lock", agent=b, attempt=nb, files=["x.py", "y.py"])
    assert b in world.refused("edit", session="s-agy", files=["y.py"]), "b asked first"


def test_waiting_in_a_circle_is_solved(world):
    a, ta, na = world.start("claude", files=["x.py"])
    b, tb, nb = world.start("codex", files=["y.py"])
    world.do("lock", agent=a, attempt=na, files=["y.py"])
    world.do("lock", agent=b, attempt=nb, files=["x.py"])
    assert status(world, tb) == QUEUED and world.k.state.tasks[tb].deps == [ta], "the newest request gives way"
    assert "You now hold y.py" in world.listen(a)
    assert "no longer yours" in world.refused("finish", agent=b, attempt=nb, summary="")
    world.listen(b)
    assert status(world, tb) == QUEUED, "it waits for the other task"
    finish(world, a, na)
    assert status(world, tb) == OFFERED and world.k.state.tasks[tb].agent == b


def test_stop_refuses_everything_and_resume_continues(world):
    a, task, n = world.start("claude", files=["a.py"])
    world.do("stop", agents=["all"])
    assert world.k.state.locks, "still locked until the session has really stopped"
    assert "stopped" in world.refused("finish", agent=a, attempt=n, summary="")
    assert status(world, task) == HELD and not world.k.state.locks and not world.k.state.approvals
    assert world.k.state.tasks[task].attempt > n, "the old attempt number is out of date at once"
    assert world.listen(a) is None
    world.do("add", text="another")
    assert world.k.message_for(a) is None, "a stopped agent gets no work"
    world.do("resume", agents=[a[-4:]])
    assert world.k.state.tasks[task].agent == a and status(world, task) == OFFERED, "its own task comes first"
    assert "T1" in world.k.message_for(a)
    assert "no longer yours" in world.refused("finish", agent=a, attempt=n, summary="late")


def test_resume_waits_for_the_session_that_is_opened_again(world):
    a, task, _ = world.start("claude", files=["a.py"])
    b = world.join("codex")
    world.listen(b)
    world.do("assign", task=task, agent=b)
    n = world.accept(b, ["a.py"])
    finish(world, b, n, ok=False, why="tests fail")
    world.k.state.tasks[task].pinned = None  # as if the router had chosen it
    world.do("stop", agents=["all"])
    world.do("closed", agent=b)
    world.listen(a)
    world.do("resume", agents=["all"])
    assert status(world, task) == QUEUED, "a is free, but b is about to be back"
    world.do("join", session="s-codex", cli="codex", model="")
    assert status(world, task) == QUEUED, "it is connected, but not listening yet"
    world.listen(b)
    assert world.k.state.tasks[task].agent == b and status(world, task) == OFFERED
    world.k.state.tasks[task].pinned = b  # undo the trick, so that a replay gives the same state


def test_a_session_that_cannot_be_opened_does_not_keep_its_task(world):
    a, task, _ = world.start("claude", files=["a.py"])
    b = world.join("codex")
    world.listen(b)
    world.do("remove", agent=a)
    assert world.k.state.tasks[task].agent == b
    world.accept(b)
    world.do("stop", agents=[b])
    world.do("closed", agent=b)
    c = world.join("agy")
    world.listen(c)
    world.do("resume", agents=[b])
    assert status(world, task) == QUEUED
    world.do("open_failed", agent=b, why="no window")
    assert world.k.state.tasks[task].agent == c


def test_a_session_that_never_listens_does_not_keep_its_task(world):
    a, task, _ = world.start("claude")
    b = world.join("codex")
    world.do("remove", agent=a)
    world.listen(b)
    world.accept(b)
    world.do("stop", agents=[b])
    world.do("closed", agent=b)
    world.do("resume", agents=[b])
    world.do("join", session="s-codex", cli="codex", model="")
    c = world.join("agy")
    world.listen(c)
    world.pass_time(299)
    assert status(world, task) == QUEUED
    world.pass_time(2)
    assert world.k.state.tasks[task].agent == c


def test_stop_during_checks(world):
    a, task, n = world.start("claude", files=["a.py"])
    world.do("finish", agent=a, attempt=n, summary="")
    world.listen(a)
    world.do("stop", agents=[a])
    assert status(world, task) == CHECKING, "running checks finish"
    world.do("checked", task=task, attempt=n, ok=False, why="tests fail")
    assert status(world, task) == HELD


def test_checks_start_when_the_turn_ends(world):
    a, task, n = world.start("claude")
    world.do("finish", agent=a, attempt=n, summary="")
    assert ("check", task, n) not in world.k.jobs()
    assert "already finished" in world.refused("lock", agent=a, attempt=n, files=["b.py"])
    assert "finished" in world.refused("edit", session="s-claude", files=["b.py"])
    world.listen(a)
    assert ("check", task, n) in world.k.jobs()


def test_a_failed_check_returns_to_the_same_agent_with_its_locks(world):
    a, task, n = world.start("claude", files=["a.py"])
    world.do("pause", agents=[a])
    for round_ in range(1, 5):
        finish(world, a, world.task_of(a).attempt, ok=False, why=f"reason {round_}")
        assert f"reason {round_}" in world.k.message_for(a)
        assert world.k.state.locks["a.py"].agent == a
        world.accept(a)
    finish(world, a, world.task_of(a).attempt, ok=False, why="reason 5")
    assert status(world, task) == HELD and world.k.state.approvals[1].kind == "held"
    world.do("resume", agents=[a])
    world.do("approve", number=1)
    assert status(world, task) == OFFERED and world.k.state.tasks[task].rounds == 0 and not world.k.state.approvals


def test_ignored_offers(world):
    a = world.join("claude")
    b = world.join("codex")
    world.listen(a)
    world.do("add", text="x")
    assert world.k.message_for(a)
    world.pass_time(119)
    assert status(world, "T1") == OFFERED
    world.pass_time(2)
    assert world.k.state.agents[a].misses == 1
    assert world.listen(a), "offered again"
    world.listen(b)
    world.listen(a)
    assert world.k.state.agents[a].paused and world.k.state.tasks["T1"].agent == b


def test_reminders_then_held(world):
    a, task, n = world.start("claude", files=["a.py"])
    for _ in range(3):
        assert "not finished" in world.listen(a)
    assert world.listen(a) is None and status(world, task) == HELD


def test_questions(world):
    a, task, n = world.start("claude", files=["a.py"])
    world.do("ask", agent=a, attempt=n, text="Which database?")
    assert world.listen(a) is None
    assert "/answer" in world.refused("approve", number=1)
    world.do("answer", number=1, text="SQLite")
    assert "SQLite" in world.k.message_for(a) and status(world, task) == ACTIVE
    world.crash()
    assert "SQLite" in world.listen(a), "an unconfirmed answer is handed over again after a crash"


def test_an_unanswered_question_does_not_block_others_for_ever(world):
    a, task, n = world.start("claude", files=["a.py"])
    b, _, nb = world.start("codex")
    world.do("ask", agent=a, attempt=n, text="Which database?")
    world.listen(a)
    world.pass_time(1000)
    assert status(world, task) == ACTIVE, "nobody needs its files"
    world.do("lock", agent=b, attempt=nb, files=["a.py"])
    world.pass_time(1)
    assert status(world, task) == HELD and "Which database?" in world.k.state.tasks[task].message
    assert world.k.state.locks["a.py"].agent == b


def test_ask_all_is_only_for_answers(world):
    a, b = world.join("claude"), world.join("codex")
    world.listen(a), world.listen(b)
    asked = world.do("ask_all", text="What next?")["tasks"]
    assert len(asked) == 2
    n = world.accept(a)
    assert "question" in world.refused("edit", session="s-claude", files=["a.py"])
    world.do("finish", agent=a, attempt=n, summary="Ship it")
    assert world.k.state.tasks[asked[0]].summary == "Ship it" and status(world, asked[0]) == DONE


def test_a_closed_session_gives_its_task_back(world):
    a, task, n = world.start("claude", files=["a.py"])
    b = world.join("codex")
    world.listen(b)
    world.do("closed", agent=a)
    assert world.k.state.tasks[task].pinned == a and status(world, task) == QUEUED, "you chose this agent"
    world.do("assign", task=task, agent=b)
    assert world.k.state.tasks[task].agent == b and status(world, task) == OFFERED
    assert world.do("resume", agents=[a])["yours"] == [a], "you opened it, so you reopen it"
    assert ("open", a, 0) not in world.k.jobs()
    assert world.do("join", session="s-claude", cli="claude", model="")["agent"] == a


def test_synapse_reopens_only_its_own_sessions(world):
    a = world.do("open", cli="claude", model="opus")["agent"]
    assert world.k.state.agents[a].opening and ("open", a, 0) in world.k.jobs()
    assert "already" not in world.do("join", session="s1", cli="claude", model="opus", code=a)["agent"]
    assert "already has an open session" in world.refused("join", session="s2", cli="claude", model="opus", code=a)
    world.do("closed", agent=a)
    world.do("resume", agents=[a])
    assert ("open", a, 0) in world.k.jobs()


def test_dependencies(world):
    a, first, n = world.start("claude")
    second = world.do("add", text="later", deps=[first])["task"]
    b = world.join("codex")
    world.listen(b)
    assert status(world, second) == QUEUED
    assert "already started" in world.refused("deps", task=first, on=second)
    finish(world, a, n)
    assert status(world, second) == OFFERED, "it starts when the first passed, before you merge"
    third = world.do("add", text="after that", deps=[second])["task"]
    world.do("cancel", task=second)
    assert status(world, third) == HELD
    world.do("retry", task=third)
    assert status(world, third) != HELD


def test_dependency_circles_are_refused(world):
    x = world.do("add", text="x")["task"]
    y = world.do("add", text="y", deps=[x])["task"]
    assert "forever" in world.refused("deps", task=x, on=y)
    assert "forever" in world.refused("deps", task=x, on=x)


def test_remove_and_cancel(world):
    a, task, n = world.start("claude", files=["a.py"])
    world.do("remove", agent=a)
    assert status(world, task) == QUEUED and world.k.state.tasks[task].pinned is None and not world.k.state.locks
    assert "not connected" in world.refused("finish", agent=a, attempt=n, summary="")
    world.do("cancel", task=task)
    assert status(world, task) == CANCELLED
    assert "Only held tasks" in world.refused("retry", task=task) and status(world, task) == CANCELLED


def test_you_merge_while_the_agent_changes_it(world):
    a, task, n = world.start("claude", files=["a.py"])
    finish(world, a, n)
    world.do("retry", task=task, text="also add a test")
    assert "also add a test" in world.k.message_for(a)
    n = world.accept(a, ["a.py"])
    world.do("merged", task=task)
    assert status(world, task) == DONE and not world.k.state.locks
    assert "no longer yours" in world.refused("finish", agent=a, attempt=n, summary="")


def test_typing_in_a_session_comes_first(world):
    a = world.join("claude")
    world.listen(a)
    world.do("with_you", session="s-claude")
    world.do("add", text="x")
    assert status(world, "T1") == QUEUED
    world.listen(a)
    assert status(world, "T1") == OFFERED


def test_messages_do_not_wake_anyone(world):
    a, _, n = world.start("claude")
    b = world.join("codex")
    world.listen(b)
    world.do("message", agent=a, attempt=n, to=b, text="I changed the API")
    assert world.k.message_for(b) is None
    world.do("add", text="x")
    assert "I changed the API" in world.k.message_for(b)


def test_shutdown_and_start_again(world):
    a, task, n = world.start("claude", files=["a.py"])
    world.do("shut_down")
    assert status(world, task) == HELD and world.k.message_for(a) == ""
    world.crash()
    assert status(world, task) == HELD
    assert world.do("resume", agents=["all"])["asleep"] == [a]


@pytest.mark.parametrize("bad", ["../secret.txt", "C:/Windows/x.txt", "/etc/passwd"])
def test_paths_outside_the_project(world, bad):
    a, _, n = world.start("claude")
    why = world.refused("lock", agent=a, attempt=n, files=[bad])
    assert "outside" in why or "absolute" in why
