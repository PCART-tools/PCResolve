from textwrap import dedent, indent

import pytest

from pcresolve import ProjectAnalyzer, analyze_project
from pcresolve.ownership.ownership_contracts import MemberLookup, member_lookups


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


@pytest.mark.parametrize("module, base, group, method, factory, keyword", [
    ("toolkit", "Shelf", "catalog", "at", "slot", "label"),
    ("kit2.api", "Q", "q31", "op92", "B", "p4"),
])
def test_verified_external_selector_uses_both_import_paths(
        tmp_path, module, base, group, method, factory, keyword):
    selector = f"{module}.{base}.{group}.{method}"
    constructor = f"{module}.{factory}"
    contract = MemberLookup(selector, constructor, keyword, "rename")
    source = f"""
        import {module} as kit
        from {module} import {factory} as make
        class Box(kit.{base}):
            item = make()
            renamed = make(rename='other')
            unrelated = kit.Different()
        def run():
            data = Box.{group}
            selected = data.{method}({keyword}='item')
            alias = selected
            alias.start()
            Box.{group}.{method}('item').stop()
            bad = data.{method}('renamed')
            bad.start()
            wrong = data.{method}('unrelated')
            wrong.start()
            opaque = data.unknown('item')
            opaque.start()
            unknown_key = data.{method}(unrecognized='item')
            unknown_key.start()
        run()
    """
    (tmp_path / "example.py").write_text(dedent(source), encoding="utf-8")
    for configured in (False, True, False):
        lookups = [contract] if configured else []
        with member_lookups(lookups):
            result = analyze_project(str(tmp_path))
        calls = {call.func_name: call for call in result.all_api_calls}
        refs = {ref.symbol: ref for ref in result.all_symbol_provenance}
        owner = module.split(".")[0]
        if configured:
            assert calls["alias.start"].resolved_func == constructor + ".start"
            inline = calls[f"Box.{group}.{method}('item').stop"]
            assert inline.resolved_func == constructor + ".stop"
        else:
            assert calls["alias.start"].top_library == "unknown"
            assert calls["alias.start"].alternatives == [owner]
        for name in ("selected", "alias"):
            assert refs[name].top_library == (owner if configured else "unknown")
        for name in ("bad", "wrong", "opaque", "unknown_key"):
            assert calls[name + ".start"].top_library == refs[name].top_library == "unknown"
            assert calls[name + ".start"].alternatives == [owner]


def test_selector_and_constructor_can_have_different_owners(tmp_path):
    (tmp_path / "example.py").write_text(dedent("""
        import provider
        import parts
        class Box(provider.Base):
            main = parts.build()
        selected = Box.data.pick("main")
        selected.start()
    """), encoding="utf-8")
    rule = MemberLookup("provider.Base.data.pick", "parts.build", "")
    rules = [rule]
    with member_lookups(rules):
        analyzer = ProjectAnalyzer(str(tmp_path), reuse_source_facts=True)
    rules.clear()
    for _ in range(2):
        result = analyzer.analyze()
        calls = {c.func_name: c for c in result.all_api_calls}
        assert calls["Box.data.pick"].top_library == "provider"
        assert calls["selected.start"].top_library == "parts"
    def owner():
        calls = analyze_project(str(tmp_path)).all_api_calls
        return next(c.top_library for c in calls if c.func_name == "selected.start")

    assert owner() != "parts"
    with member_lookups([rule]):
        assert owner() == "parts"
        with pytest.raises(RuntimeError):
            with member_lookups([]):
                assert owner() != "parts"
                raise RuntimeError
        assert owner() == "parts"
    assert owner() != "parts"
    with pytest.raises(ValueError):
        with member_lookups([rule, rule]):
            pytest.fail("duplicate contract accepted")


@pytest.mark.parametrize("selector, factory, parameter, rename, limit", [
    ("kit.Base.data.*", "kit.make", "key", "", 0),
    ("kit.Base.data.at", "make", "key", "", 0),
    ("kit.Base.data.at", "kit.make", "key", "a.b", 0),
    ("kit.Base.data.at", "kit.make", "key", "", -1),
])
def test_lookup_contract_rejects_invalid_input(selector, factory, parameter, rename, limit):
    with pytest.raises(ValueError):
        MemberLookup(selector, factory, parameter, rename, limit)
