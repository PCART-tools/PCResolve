from textwrap import dedent, indent

import pytest

from pcresolve import analyze_project


def _check(tmp_path, body):
    (tmp_path / "example.py").write_text((
        "from library.components import part as create\n"
        "import library.components as kit\n"
        "from library.core import Root\n"
        "def run():\n"
        "    class Box(Root):\n"
        "        main = create()\n"
        "        @classmethod\n"
        "        def choose(cls, key) -> kit.part:\n"
        "            return getattr(cls, key)\n"
        "        @classmethod\n"
        "        def wrong(cls, key) -> kit.Other:\n"
        "            return getattr(cls, key)\n"
        + indent(dedent(body), "    ") + "\n"
        "    alias = selected\n"
        "    alias.run()\n"
    ), encoding="utf-8")
    result = analyze_project(str(tmp_path))
    call = next(c for c in result.all_api_calls if c.func_name == "alias.run")
    refs = {s.symbol: s for s in result.all_symbol_provenance}
    return call, refs


@pytest.mark.parametrize("selection", [
    "selected: create = Box.registry.lookup('main')",
    "selected: kit.part = Box.data.resolve(item='main')",
    "selected: kit.part = Box.main",
    "selected = Box.choose('main')",
    "candidate = Box.resource.fetch('main')\nselected: create = candidate",
])
def test_independent_imported_type_confirms_selection(tmp_path, selection):
    call, refs = _check(tmp_path, selection)
    assert (call.top_library, call.resolved_func) == ("library", "library.components.part.run")
    for name in ("selected", "alias"):
        assert refs[name].top_library == "library"
    if "candidate" in refs:
        assert refs["candidate"].top_library == "unknown"


@pytest.mark.parametrize("selection", [
    "selected = Box.registry.contains('main')",
    "selected: kit.Other = Box.registry.lookup('main')",
    "selected = Box.wrong('main')",
    "selected: create = Box.registry.lookup(dynamic)",
    "selected: create = Box.registry.lookup('missing')",
    "create = other\nselected: create = Box.registry.lookup('main')",
    "Box.registry.lookup = other\nselected: create = Box.registry.lookup('main')",
    "Box.main = other\nselected: create = Box.registry.lookup('main')",
])
def test_selection_must_agree_with_a_live_declaration(tmp_path, selection):
    call, refs = _check(tmp_path, selection)
    assert call.top_library != "library"
    assert refs["alias"].top_library != "library"


def test_confirmed_selection_and_original_member_share_mutations(tmp_path):
    call, _ = _check(tmp_path, """
        first: create = Box.registry.lookup('main')
        first.run = other
        selected = Box.choose('main')
    """)
    assert call.top_library != "library"
