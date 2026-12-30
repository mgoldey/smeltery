"""Whether a comment has been read.

`CommentOut` carried no read state and the store was keyed by the run alone, so "unread" could not honestly be
shown to anyone: a panel could count comments but not say which of them you had seen. A run's comments are how one
person leaves a note for another (or for themselves next week), and a note nobody can tell they have not read is a
note that gets missed.

A Bench serves one person, so a mark per run would have been enough. It is keyed by reader as well, because the
identity is already there -- the same one a comment's author comes from -- so keying on it costs nothing now and
leaves a second reader on the same store nothing to migrate.
"""

from __future__ import annotations


def _comment(c, body: str) -> str:
    """One comment, and its id. The test clock does not move, so every one of these shares a `created_at`: that is
    the case the read mark has to survive, since `created_at` has one-second resolution in a real run too."""
    r = c.post("/api/runs/0/comments", json={"anchor": "run", "body": body})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def test_a_comment_nobody_has_marked_is_unread(client_for, run_dir):
    """The honest default: a note someone left you is unread until you say otherwise."""
    c, _ = client_for(run_dir, identity="mg")
    _comment(c, "look at pose 2")
    got = c.get("/api/runs/0/comments").json()
    assert [x["read"] for x in got] == [False]


def test_marking_through_a_comment_reads_it_and_everything_before_it(client_for, run_dir):
    c, _ = client_for(run_dir, identity="mg")
    first = _comment(c, "one")
    _comment(c, "two")
    third = _comment(c, "three")

    r = c.post("/api/runs/0/comments/read", json={"through": first})
    assert r.status_code == 200, r.text
    assert r.json()["unread"] == 2 and r.json()["moved"] is True
    assert [x["read"] for x in c.get("/api/runs/0/comments").json()] == [True, False, False]

    r = c.post("/api/runs/0/comments/read", json={"through": third})
    assert r.json()["unread"] == 0
    assert all(x["read"] for x in c.get("/api/runs/0/comments").json())


def test_marking_with_no_comment_named_reads_the_whole_run(client_for, run_dir):
    """What "mark all read" means, without the caller having to find the newest comment itself."""
    c, _ = client_for(run_dir, identity="mg")
    _comment(c, "one")
    _comment(c, "two")
    r = c.post("/api/runs/0/comments/read", json={})
    assert r.status_code == 200 and r.json()["unread"] == 0
    assert all(x["read"] for x in c.get("/api/runs/0/comments").json())


def test_a_mark_never_moves_backwards(client_for, run_dir):
    """Two tabs on one Bench answer out of order, and the later answer must not unread what the earlier read."""
    c, _ = client_for(run_dir, identity="mg")
    first = _comment(c, "one")
    second = _comment(c, "two")

    assert c.post("/api/runs/0/comments/read", json={"through": second}).json()["unread"] == 0
    back = c.post("/api/runs/0/comments/read", json={"through": first})
    assert back.status_code == 200
    assert back.json()["moved"] is False and back.json()["unread"] == 0  # the older mark was dropped
    assert all(x["read"] for x in c.get("/api/runs/0/comments").json())


def test_a_comment_arriving_after_the_mark_is_unread_again(client_for, run_dir):
    """The point of the whole thing: a new note on a run you had cleared shows up as new."""
    c, _ = client_for(run_dir, identity="mg")
    _comment(c, "one")
    assert c.post("/api/runs/0/comments/read", json={}).json()["unread"] == 0
    _comment(c, "and another thing")
    got = c.get("/api/runs/0/comments").json()
    assert [x["read"] for x in got] == [True, False]


def test_one_readers_mark_is_not_anothers(client_for, run_dir):
    """A Bench serves one person, so this is about not having to migrate if that ever changes."""
    first, ports = client_for(run_dir, identity="mg")
    _comment(first, "one")
    assert first.post("/api/runs/0/comments/read", json={}).json()["unread"] == 0

    other, _ = client_for(run_dir, identity="sam", comment_store=ports["comment_store"])
    assert [x["read"] for x in other.get("/api/runs/0/comments").json()] == [False]
    assert [x["read"] for x in first.get("/api/runs/0/comments").json()] == [True]


def test_a_comment_on_another_run_cannot_say_how_far_this_one_was_read(client_for, run_dir):
    """Its `created_at` has no relation to this run's comments, so storing it would mark by accident."""
    c, _ = client_for(run_dir, identity="mg")
    _comment(c, "one")
    r = c.post("/api/runs/0/comments/read", json={"through": "deadbeefcafe"})
    assert r.status_code == 409, r.text
    assert "not on this run" in r.json()["reason"]
    assert [x["read"] for x in c.get("/api/runs/0/comments").json()] == [False]


def test_marking_a_run_with_no_comments_changes_nothing(client_for, run_dir):
    c, _ = client_for(run_dir, identity="mg")
    r = c.post("/api/runs/0/comments/read", json={})
    assert r.status_code == 200
    assert r.json() == {"read_through": None, "unread": 0, "moved": False}
