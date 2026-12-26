"""What differs between two runs' configs.

`GET /api/compare` compares two runs' results, so "they ranked differently" is a claim it can make and "one setting
differs" is not. That second claim is the one a fork needs: a run forked from another is interesting exactly
because something was changed, and until now the only way to see what was to read both TOML files side by side.

Two answers, because they are asked by different readers. `changed` is the settings themselves, as dotted keys with
the value each run used, which is what a person asks for when they ask what is different. `lines` is the text diff,
comments and order included, which is what a person reads when they want to see it in context. A config in this
project carries its documentation in its comments, so the text is never thrown away in favour of the parse.
"""

from __future__ import annotations

import tomllib
from typing import Any

from smeltery.config_text import diff_lines

#: The value in `changed` for a side whose config does not set the key at all, as distinct from setting it to null.
UNSET = "<unset>"


def _flatten(value: Any, prefix: str = "") -> dict[str, Any]:
    """Every leaf of a parsed config as `dotted.key -> value`.

    A list of tables, which is how a pocket's sites are written, becomes `pocket.site[0].q` and so on, because a
    site added in the middle should read as one added site rather than as every later site having changed.
    """
    out: dict[str, Any] = {}
    if isinstance(value, dict):
        for k, v in value.items():
            out |= _flatten(v, f"{prefix}.{k}" if prefix else str(k))
        return out
    if isinstance(value, list) and value and all(isinstance(v, dict) for v in value):
        for i, v in enumerate(value):
            out |= _flatten(v, f"{prefix}[{i}]")
        return out
    out[prefix] = value
    return out


def changed_settings(a_text: str, b_text: str) -> list[dict[str, Any]] | None:
    """The settings that differ, as `[{"key", "a", "b"}]` in key order; None when either config will not parse.

    None rather than an empty list: a config that cannot be parsed has an unknown diff, and "nothing differs" is a
    claim about two configs that were both read.
    """
    try:
        a, b = tomllib.loads(a_text), tomllib.loads(b_text)
    except tomllib.TOMLDecodeError:
        return None
    fa, fb = _flatten(a), _flatten(b)
    out = []
    for key in sorted(fa.keys() | fb.keys()):
        va, vb = fa.get(key, UNSET), fb.get(key, UNSET)
        if va != vb:
            out.append({"key": key, "a": va, "b": vb})
    return out


def _rebuilt_note(a: dict, b: dict) -> str:
    """One line saying that a side's config was rebuilt from a record rather than copied, or "".

    Without it this route lies by omission. A rebuilt config is a real file with real settings, so its diff against
    the parent is full of real differences -- every comment the rebuild dropped, every setting the record did not
    carry -- and a reader looking for "what did I change" would take all of them for edits somebody made. The run's
    own lineage records the rebuild (`smeltery.lineage`), so the honest answer is to say which side it was.
    """
    sides = [side for side, got in (("a", a), ("b", b)) if got.get("rebuilt_from_record")]
    if not sides:
        return ""
    which = " and ".join(sides)
    whats = {str(got.get("rebuilt_from_record")) for got in (a, b) if got.get("rebuilt_from_record")}
    plural = "s" if len(sides) > 1 else ""
    return (
        f"config {which} was {'; '.join(sorted(whats))}, not copied from the run it was forked from, so "
        f"difference{plural} here include what the rebuild could not carry and are not all edits somebody made"
    )


def diff(a: dict, b: dict) -> dict[str, Any]:
    """The diff between two runs' recorded configs, each as `read_run.recorded_config` returns it.

    `same` is True only when both texts were read and are identical, so a run whose config was not kept beside it
    is never reported as matching anything: `reason` says which side could not be read, and `changed` and `lines`
    are None. The two sides are returned as they were given, so a reader can see which file and hash each came from
    without a second request.

    `rebuilt` says that a side's config was reconstructed from a record rather than copied, which is the one case
    where the differences are real and still not edits.
    """
    a_text, b_text = a.get("text"), b.get("text")
    if not isinstance(a_text, str) or not isinstance(b_text, str):
        which = " and ".join(side for side, got in (("a", a_text), ("b", b_text)) if not isinstance(got, str))
        reasons = [r for r in (a.get("reason"), b.get("reason")) if r]
        why = f"; {'; '.join(reasons)}" if reasons else ""
        return {
            "a": a,
            "b": b,
            "same": False,
            "changed": None,
            "lines": None,
            "reason": f"no config text for run {which}{why}",
            "rebuilt": _rebuilt_note(a, b),
        }
    return {
        "a": a,
        "b": b,
        "rebuilt": _rebuilt_note(a, b),
        "same": a_text == b_text,
        "changed": changed_settings(a_text, b_text),
        "lines": [{"tag": tag, "text": text} for tag, text in diff_lines(a_text, b_text)],
        "reason": None,
    }
