"""What differs between two runs' configs: the claim `GET /api/compare` could not make."""

from __future__ import annotations

import hashlib
import json

import pytest

from bench.conftest import record_path, run_id_of
from smeltery.bench.use_cases import config_diff

A = """# the comments are the documentation
campaign = "x"
parent = "ethanol"

[poses]
n_poses = 6

[[pocket.site]]
q = 1.0
atom = 2
"""

B = """# the comments are the documentation
campaign = "x"
parent = "ethanol"

[poses]
n_poses = 12

[[pocket.site]]
q = 1.0
atom = 2

[[pocket.site]]
q = -0.5
atom = 0
"""


def test_the_settings_that_differ_are_named_as_keys():
    """The question a person asks is which setting changed, not which line moved. A list of tables is indexed, so
    a site added at the end reads as one added site rather than as every later site having changed."""
    changed = config_diff.changed_settings(A, B)
    assert changed == [
        {"key": "pocket.site[1].atom", "a": config_diff.UNSET, "b": 0},
        {"key": "pocket.site[1].q", "a": config_diff.UNSET, "b": -0.5},
        {"key": "poses.n_poses", "a": 6, "b": 12},
    ]


def test_an_unset_key_is_not_the_same_as_a_null_one():
    """`"<unset>"` says the config does not mention the key. A config that sets it to nothing is a different
    statement, and a reader deciding whether a default applied needs to tell them apart."""
    (one,) = config_diff.changed_settings('a = "x"\n', "")
    assert one == {"key": "a", "a": "x", "b": config_diff.UNSET}


def test_a_config_that_will_not_parse_has_an_unknown_diff_not_an_empty_one():
    """ "Nothing differs" is a claim about two configs that were both read."""
    assert config_diff.changed_settings("campaign = ", "campaign = 'x'\n") is None


@pytest.mark.parametrize("side", ["a", "b"])
def test_a_run_whose_config_was_not_kept_matches_nothing(side):
    """A run that recorded no config file reports `same: false` with a reason, never `same: true`: a missing text
    compared with a missing text is not two identical configs."""
    got = {"file": "config.toml", "sha256": "ab", "text": A, "reason": None}
    none = {"file": None, "sha256": None, "text": None, "reason": "this run's record does not name a config file"}
    pair = (none, got) if side == "a" else (got, none)
    out = config_diff.diff(*pair)
    assert out["same"] is False and out["changed"] is None and out["lines"] is None
    assert f"no config text for run {side}" in out["reason"]
    assert "does not name a config file" in out["reason"], "and which side, and why"


def test_the_text_diff_keeps_the_comments_and_the_unchanged_lines():
    """A config in this project carries its documentation in its comments, so the text is never thrown away in
    favour of the parse: the diff a person reads is the file, in context."""
    out = config_diff.diff(
        {"file": "config.toml", "sha256": "a", "text": A, "reason": None},
        {"file": "config.toml", "sha256": "b", "text": B, "reason": None},
    )
    tags = {line["tag"] for line in out["lines"]}
    assert tags == {" ", "-", "+"}
    assert any(line["text"].startswith("# the comments") and line["tag"] == " " for line in out["lines"])
    assert out["same"] is False and out["reason"] is None


def test_a_run_compared_with_itself_differs_in_nothing():
    """Unlike `/compare`, which refuses an arm compared with itself, this is a reasonable thing for a screen to
    ask while the reader picks the other side."""
    one = {"file": "config.toml", "sha256": "a", "text": A, "reason": None}
    out = config_diff.diff(one, dict(one))
    assert out["same"] is True and out["changed"] == []


def _with_config(run_dir, text: str):
    (run_dir / "config.toml").write_text(text)
    p = record_path(run_dir)
    rec = json.loads(p.read_text())
    rec["results"]["config"] = {
        "file": "config.toml",
        "sha256": hashlib.sha256(text.encode()).hexdigest(),
        "inputs": {},
    }
    p.write_text(json.dumps(rec))


def test_the_route_answers_which_setting_differs(client_for, run_dir):
    """The gap this closes: `GET /api/compare` compares results, so one setting differing was not a claim any
    route could make. Both arms here are the same run, which `/compare` refuses and this does not."""
    _with_config(run_dir, A)
    c, _ = client_for(run_dir)
    run = run_id_of(c)

    body = c.get(f"/api/compare/config?a={run}&b={run}").json()
    assert body["same"] is True and body["changed"] == []
    assert body["a"]["sha256"] == body["b"]["sha256"] == hashlib.sha256(A.encode()).hexdigest()
    assert any(line["tag"] == " " for line in body["lines"]), "its own text, unchanged throughout"
