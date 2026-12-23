from textwrap import dedent, indent

import pytest

from pcresolve import ProjectAnalyzer, analyze_project
from pcresolve.ownership.ownership_contracts import MemberLookup, member_lookups


def _run(tmp_path, body, configured=True, module="kit", outer=""):
    (tmp_path / "example.py").write_text(
        f"import {module} as lib\n{outer}\n"
        "def run(flag=False):\n"
        "    class Box(lib.Base):\n"
        "        entry = lib.Widget()\n"
        "        second = lib.Other()\n"
        + indent(dedent(body), "    ") + "\nrun()\n", encoding="utf8")
    rule = MemberLookup(module + ".Base.catalog.pick", module + ".Widget", "label")
    with member_lookups([rule] if configured else []):
        result = analyze_project(str(tmp_path))
    return {c.func_name: c for c in result.all_api_calls}, {
        r.symbol: r for r in result.all_symbol_provenance}


@pytest.mark.parametrize("module", ["kit", "renamed.services"])
@pytest.mark.parametrize("configured", [False, True])
@pytest.mark.parametrize("selection", [
    'lookup = Box.catalog.pick\nobj = lookup("entry")',
    'key = "entry"\nobj = Box.catalog.pick(key)',
    'ns = Box.catalog\nlookup = ns.pick\nf = lookup\nk = "entry"\nobj = f(label=k)',
    'key: str = "entry"\nname = key\nkey = flag\nobj = Box.catalog.pick(name)',
    'if flag: key = "entry"\nelse: key = "entry"\nobj = Box.catalog.pick(key)',
    'lookup = Box.catalog.pick\nBox.catalog.pick = other\nobj = lookup("entry")',
])
def test_equivalent_calls_and_provenance(tmp_path, module, configured, selection):
    calls, refs = _run(tmp_path, selection + "\nobj.send()", configured, module)
    owner = module.partition(".")[0]
    method = calls["obj.send"]
    expected = owner if configured else "unknown"
    assert method.top_library == refs["obj"].top_library == expected
    if not configured:
        assert method.alternatives == refs["obj"].alternatives == [owner]
    else:
        assert method.resolved_func == module + ".Widget.send"
    if "lookup" in calls:
        assert calls["lookup"].resolved_func == module + ".Base.catalog.pick"


@pytest.mark.parametrize("change", [
    "key = flag", "del key", "if flag: key = 'second'", "key += suffix",
    "lookup = other", "if flag: lookup = other", "Box.entry = other",
    "for i in items:\n    key = flag",
])
def test_uncertain_key_or_selector_cannot_prove_member(tmp_path, change):
    calls, refs = _run(tmp_path, (
        "lookup = Box.catalog.pick\nkey = 'entry'\n" + change +
        "\nobj = lookup(key)\nobj.send()"
    ))
    assert calls["obj.send"].top_library != "kit"
    assert refs["obj"].top_library != "kit"


def test_inline_and_overwritten_method(tmp_path):
    calls, _ = _run(tmp_path, """
        lookup = Box.catalog.pick
        key = 'entry'
        lookup(key).send()
        Box.catalog.pick = other
        replaced = Box.catalog.pick
        replaced(key).stop()
    """)
    assert calls["lookup(key).send"].resolved_func == "kit.Widget.send"
    assert calls["replaced(key).stop"].top_library != "kit"


@pytest.mark.parametrize("after, expected", [
    ("read()", "kit"),
    ("read()\nkey = dynamic", "kit"),
    ("key = dynamic\nread()", "unknown"),
    ("lookup = other\nread()", "unknown"),
    ("lookup = other", "unknown"),
    ("key = other", "unknown"),
    ("Box.entry = other\nread()", "unknown"),
    ("Box.entry = other", "unknown"),
    ("read()\nBox.entry = other", "kit"),
    ("Box.catalog.pick = other\nread()", "kit"),
    ("read()\nkey = 'second'\nread()", "unknown"),
])
def test_captured_selector_and_key_at_invocation(tmp_path, after, expected):
    (tmp_path / "example.py").write_text(
        "import kit\nclass Box(kit.Base): entry = kit.Widget()\n"
        "key = 'entry'\nlookup = Box.catalog.pick\n"
        "def read():\n    obj = lookup(key)\n    obj.send()\n" + after, encoding="utf8")
    rule = MemberLookup("kit.Base.catalog.pick", "kit.Widget", "label")
    with member_lookups([rule]):
        analyzer = ProjectAnalyzer(str(tmp_path), reuse_source_facts=True)
    for _ in range(2):
        result = analyzer.analyze()
        call = next(c for c in result.all_api_calls if c.func_name == "obj.send")
        assert call.top_library == expected
        if expected == "unknown":
            assert not call.alternatives


def test_loop_carried_key_must_stay_proven(tmp_path):
    calls, _ = _run(tmp_path, """
        key = "entry"
        for value in items:
            obj = Box.catalog.pick(key)
            obj.send()
            key = value
    """)
    assert calls["obj.send"].top_library != "kit"


@pytest.mark.parametrize("configured", [False, True])
@pytest.mark.parametrize("after, valid", [
    ("run()\nBox.catalog.pick = replacement", True),
    ("Box.catalog.pick = replacement\nrun()", False),
    ("Box.catalog = replacement\nrun()", False),
    ("Box.catalog.other = replacement\nrun()", True),
    ("Box.catalog.pick = replacement", False),
    ("run()\nBox.catalog.pick = replacement\nrun()", False),
])
def test_selector_extracted_inside_deferred_body(tmp_path, configured, after, valid):
    (tmp_path / "example.py").write_text(
        "import kit\nclass Box(kit.Base): entry = kit.Widget()\n"
        "def run():\n    pick = Box.catalog.pick\n    alias = pick\n"
        "    obj = alias('entry')\n    obj.send()\n" + after, encoding="utf8")
    rule = MemberLookup("kit.Base.catalog.pick", "kit.Widget", "label")
    with member_lookups([rule] if configured else []):
        result = analyze_project(str(tmp_path))
    calls = {c.func_name: c for c in result.all_api_calls}
    assert calls["alias"].top_library == ("kit" if valid else "unknown")
    assert calls["obj.send"].top_library == ("kit" if valid and configured else "unknown")
    if not valid:
        assert not calls["obj.send"].alternatives
        ref = next(r for r in result.all_symbol_provenance if r.symbol == "obj")
        assert not ref.alternatives and ref.top_library == "unknown"


@pytest.mark.parametrize("change, expected", [
    ("Box.catalog = replacement", "kit"),
    ("saved.pick = replacement", "unknown"),
    ("saved = replacement", "unknown"),
])
def test_saved_namespace_and_deferred_selector_have_distinct_read_times(tmp_path, change, expected):
    (tmp_path / "example.py").write_text(
        "import kit\nclass Box(kit.Base): entry = kit.Widget()\n"
        "saved = Box.catalog\ndef run():\n    pick = saved.pick\n"
        "    obj = pick('entry')\n    obj.send()\n" + change + "\nrun()", encoding="utf8")
    rule = MemberLookup("kit.Base.catalog.pick", "kit.Widget", "label")
    with member_lookups([rule]):
        result = analyze_project(str(tmp_path))
    calls = {c.func_name: c for c in result.all_api_calls}
    assert calls["pick"].top_library == calls["obj.send"].top_library == expected


@pytest.mark.parametrize("before, after, valid", [
    ("", "run()\nBox.catalog.pick = replacement", True),
    ("", "Box.catalog.pick = replacement\nrun()", False),
    ("    Box.catalog.pick = replacement\n", "run()", True),
    ("", "run()\nBox.catalog.pick = replacement\nrun()", False),
])
@pytest.mark.parametrize("configured", [False, True])
def test_nested_selector_is_bound_when_outer_function_runs(
        tmp_path, before, after, valid, configured):
    (tmp_path / "demo.py").write_text(
        "import kit\nclass Box(kit.Base): entry = kit.Widget()\n"
        "def run():\n    pick = Box.catalog.pick\n" + before +
        "    def inner():\n        obj = pick('entry')\n        obj.send()\n"
        "    inner()\n" + after, encoding="utf8")
    rule = MemberLookup("kit.Base.catalog.pick", "kit.Widget", "label")
    with member_lookups([rule] if configured else []):
        result = analyze_project(str(tmp_path))
    calls = {c.func_name: c for c in result.all_api_calls}
    assert calls["pick"].top_library == ("kit" if valid else "unknown")
    assert calls["obj.send"].top_library == ("kit" if valid and configured else "unknown")
    if not valid:
        assert not calls["obj.send"].alternatives
