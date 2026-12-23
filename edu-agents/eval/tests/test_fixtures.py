# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""No class content in the fixtures: every string is a placeholder, a short token or one of edu-agents' templates.

A string that fails here may be class text the scrubber (make_fixture.py) missed, or a new edu-agents message:
read it, then fix the scrubber or add the template.
"""

import json
import re
from pathlib import Path

FIXTURES = Path(__file__).resolve().parent / "fixtures"
TOKEN = re.compile(r"[\x21-\x7e]{1,80}")          # ids, codes, hashes, times, model names: ASCII without spaces
PLACEHOLDER = re.compile(r"((q\d+: )?\w+ )?placeholder|segment s\d+ placeholder|((EVIDENCE|SPEC|ITEMS): )+placeholder")
QTYPE = r"(single_choice|multiple_choice|true_false|fill_blank|short_answer)"
SLOTS = r"q\d+(, q\d+)*"
TEMPLATES = [re.compile(t) for t in (
    rf"q\d+: {QTYPE}, (basic|medium|advanced), t\d+ \d\d:\d\d",
    r"q\d+: mentions evidence ids s\d+(, s\d+)*; students never see them",
    r"q\d+: (a blind solve gave '[A-Z,]*', but the key is '[A-Z,]*')?(; )?(not answerable from the cited class segments)?",
    rf"rewrite {SLOTS}( following feedback)?",
    rf"w\d+(-q\d+)+: {SLOTS}",
    r"write q\d+(, q\d+)* from \d+ segments",
    r"no rewrite left: kept as warnings for the teacher",
    r"the planner's replies were not valid tool calls; the fixed-step plan takes over",
    r"(the reply was not a valid tool call \()?model produced invalid arguments: arguments\.\w+: matches none of anyOf.*",
    r"all topics|check \d+ questions|segments s\d+ … s\d+ \(\d+\)|topics t\d+ … t\d+ \(\d+\)",
    r"SC session \d{8}-\d{6}-[0-9a-f]{4}",
    r"planner fallback: \w+|fallback \(\w+\)",
    r"\d+ (inputs|items?|targets|segments|topics)( problems, \d+ general)?( \(repeat\))?",
    r"\d+ items with problems|\d+ work items \((plan|rewrite)\)",
    r"invalid output|no problems|plan accepted|plan proposed|version \d+",
)]
LABEL_KEYS = {"en-US"}                            # the UI's own step labels
QUOTED = re.compile(r'"((?:[^"\\]|\\.)*)"(\s*:)?')


def allowed(value: str, key: str) -> bool:
    if not value or TOKEN.fullmatch(value) or PLACEHOLDER.fullmatch(value):
        return True
    if any(t.fullmatch(value) for t in TEMPLATES):
        return True
    if key in LABEL_KEYS and len(value) <= 30:
        return True
    if value.lstrip().startswith(("{", "[", "```")):        # a model reply or tool arguments: check what it quotes
        return all(m.group(2) or allowed(m.group(1), "") for m in QUOTED.finditer(value))
    return False


def strings(value: object, key: str = ""):
    if isinstance(value, dict):
        for k, v in value.items():
            yield from strings(v, k)
    elif isinstance(value, list):
        for v in value:
            yield from strings(v, key)
    elif isinstance(value, str):
        yield key, value


def test_fixtures_hold_no_class_text() -> None:
    files = sorted(FIXTURES.rglob("*.json"))
    assert len(files) > 10
    bad = [f"{f.relative_to(FIXTURES)}: {key}={value[:80]!r}" for f in files
           for key, value in strings(json.loads(f.read_text(encoding="utf-8"))) if not allowed(value, key)]
    assert not bad, "\n".join(bad[:20])


def test_the_check_catches_class_text() -> None:
    assert not allowed("Today we look at how shadows change with the light.", "stem")
    assert not allowed("影子", "")
    assert not allowed('{"stem": "Which gas do plants take in at night?"}', "content")
    assert allowed('{"stem": "placeholder", "answer": "B"}', "content")
