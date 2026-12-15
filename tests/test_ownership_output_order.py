from textwrap import dedent

import pytest

from pcresolve import analyze_project


def _result(tmp_path, source):
    (tmp_path / "sample.py").write_text(dedent(source), encoding="utf-8")
    return analyze_project(str(tmp_path))


@pytest.mark.parametrize("statement, expected", [
    ("table[key()] = value()", ["key", "value"]),
    ("table[key()] = other[index()] = value()", ["key", "index", "value"]),
    ("table[key()]: hint() = value()", ["key", "hint", "value"]),
    ("table[key()] = [use(x) for x in rows()]", ["key", "use", "rows"]),
])
def test_assignment_call_order(tmp_path, statement, expected):
    result = _result(tmp_path, statement)
    for calls in (result.all_api_calls, result.files[0].api_calls):
        assert [c.func_name for c in calls] == expected


def test_assignment_evaluates_value_before_target(tmp_path):
    result = _result(tmp_path, """
        from plugin import Base
        def run():
            class Child(Base): pass
            record = Child()
            mapping[record.read()] = setattr(record, "read", replacement)
    """)
    calls = [c for c in result.all_api_calls if c.func_name in ("record.read", "setattr")]
    assert [c.func_name for c in calls] == ["record.read", "setattr"]
    assert calls[0].top_library != "plugin"


def test_assignment_symbol_order(tmp_path):
    result = _result(tmp_path, """
        mapping[use(lambda left: left)] = build(lambda right: right)
    """)
    assert [p.symbol for p in result.all_symbol_provenance] == ["left", "right"]


@pytest.mark.parametrize("expression, expected", [
    ("{k: v for k, v in sorted(pairs, key=lambda item: item)}", ["k", "v", "item"]),
    ("[visit(lambda entry: entry) for x in fetch(lambda first: first) "
     "for y in fetch(lambda second: second)]", ["x", "y", "entry", "first", "second"]),
    ("(visit(lambda entry: entry) for x in fetch(lambda first: first))",
     ["x", "entry", "first"]),
])
def test_comprehension_symbol_order(tmp_path, expression, expected):
    result = _result(tmp_path, expression)
    for refs in (result.all_symbol_provenance, result.files[0].symbol_provenance):
        assert [p.symbol for p in refs] == expected


@pytest.mark.parametrize("rhs, path", [
    ("int(source), int(other)", ["int"]),
    ("provider.low(source), provider.high(source)", ["provider", "external"]),
    ("[], []", ["local"]),
    ("'text', (1, 2)", ["local"]),
])
def test_unpack_preserves_shared_symbol_chain(tmp_path, rhs, path):
    result = _result(tmp_path, f"import external as provider\nleft, right = {rhs}")
    refs = {r.symbol: r.chain for r in result.all_symbol_provenance}
    for name in ("left", "right"):
        assert refs[name] == [name, *path]


def test_attributes_keep_the_call_that_supplied_their_receiver(tmp_path):
    result = _result(tmp_path, """
        import provider
        def make():
            return provider.make_options()
        opts = make()
        source, target = opts.source, opts.target
    """)
    refs = {r.symbol: r.chain for r in result.all_symbol_provenance}
    for name in ("source", "target"):
        assert refs[name] == [name, "make()", "provider"]


def test_mixed_literal_positions_keep_individual_owners(tmp_path):
    result = _result(tmp_path, """
        import external as provider
        left, right = provider.Client(), []
        left.open()
        right.append(0)
    """)
    calls = {r.func_name: r.top_library for r in result.all_api_calls}
    assert calls["left.open"] == "external"
    assert calls["right.append"] == "python"
