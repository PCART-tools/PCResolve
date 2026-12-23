from textwrap import dedent

import pytest

from pcresolve import ProjectAnalyzer, analyze_project
from pcresolve.ownership.views import build_full_view


def _analyze(tmp_path, source):
    (tmp_path / "example.py").write_text(dedent(source), encoding="utf-8")
    return analyze_project(str(tmp_path))


@pytest.mark.parametrize("module, base", [
    ("vendor.fx", "Handler"), ("another", "Slot"),
])
def test_imported_constructor_base_preserves_local_ownership(tmp_path, module, base):
    result = _analyze(tmp_path, f"""
        from {module} import {base} as Root
        def run():
            class Child(Root):
                def own(self): pass
            item = Child(None)
            item.own()
            class Leaf(Child): pass
            alias = Leaf
            alias()
        run()
    """)
    calls = {c.func_name: c for c in result.all_api_calls}
    for name in ("Child", "alias"):
        call = calls[name]
        assert call.constructor_base == module + "." + base
        assert call.top_library == "local"
        assert not call.alternatives and not call.decorated_by
    assert calls["item.own"].top_library == "local"
    assert not calls["item.own"].constructor_base
    assert result.files[0].api_calls == result.all_api_calls
    assert all("constructor_base" not in c for c in build_full_view(result)["all_api_calls"])


@pytest.mark.parametrize("definition", [
    "class X(Root):\n    def __init__(self): pass",
    "class X(Root):\n    def __new__(cls): pass",
    "class Parent(Root): __init__ = other\nclass X(Parent): pass",
    "class X(Root, Other): pass",
    "class X(Root, metaclass=Meta): pass",
    "@wrapper\nclass X(Root): pass",
    "class X(Root): pass\nX.__new__ = other",
    "class X(Root): pass\nsetattr(X, '__init__', other)",
    "class X(Root): pass\nRoot.__new__ = other",
    "class X(Root): pass\nX = other",
    "class X(Root): pass\nif flag: X = other",
    "class X(Root): pass\nX.__bases__ = (Other,)",
    "class X(Root): pass\nclass Y(Other): pass\nX = X if flag else Y",
])
def test_unsupported_construction_is_not_evidence(tmp_path, definition):
    result = _analyze(tmp_path, "from kit import Root, Other\n" + definition + "\nX()\n")
    call = next(c for c in result.all_api_calls if c.func_name == "X")
    assert not call.constructor_base


def test_constructor_uses_each_lexical_class_and_invocation(tmp_path):
    result = _analyze(tmp_path, """
        import first as api
        import second
        class X(api.Root): pass
        saved = X
        def make(): X()
        make()
        class X(second.Base): pass
        make()
        saved()
        X()
        def run():
            class Y(api.Root): pass
            Y()
        api = second
        run()
    """)
    assert [(c.func_name, c.constructor_base) for c in result.all_api_calls
            if c.func_name in ("X", "saved", "Y")] == [
        ("X", ""), ("saved", "first.Root"), ("X", "second.Base"), ("Y", "second.Root"),
    ]


def test_constructor_rechecks_project_shadowing_after_cache_reuse(tmp_path):
    consumer = tmp_path / "example.py"
    consumer.write_text("from kit import Root\nclass X(Root): pass\nX()\n", encoding="utf-8")
    analyzer = ProjectAnalyzer(str(tmp_path), reuse_source_facts=True)
    assert analyzer.analyze().all_api_calls[0].constructor_base == "kit.Root"
    cached = analyzer._source_fact_cache[str(consumer)]
    (tmp_path / "kit.py").write_text("class Root: pass\n", encoding="utf-8")
    after = analyzer.analyze()
    assert analyzer._source_fact_cache[str(consumer)] is cached
    assert not next(c for c in after.all_api_calls if c.func_name == "X").constructor_base


@pytest.mark.parametrize("before, after, expected", [
    ("", "", "kit.Root"),
    ("", "X = other", ""),
    ("", "X.__init__ = other", ""),
    ("", "make()\nX.__init__ = other", "kit.Root"),
    ("", "make()\nX.__init__ = other\nmake()", ""),
    ("", "Root.__new__ = other", ""),
    ("X.__new__ = other", "make()", ""),
])
def test_captured_class_checks_invocation_or_final_binding(tmp_path, before, after, expected):
    result = _analyze(tmp_path, (
        "from kit import Root\nclass X(Root): pass\n"
        f"{before}\ndef make(): return X()\n{after}\n"
    ))
    assert next(c for c in result.all_api_calls if c.func_name == "X").constructor_base == expected


def test_constructor_checks_hook_mutation_during_arguments_and_loops(tmp_path):
    result = _analyze(tmp_path, """
        from kit import Root
        class X(Root): pass
        class Y(Root): pass
        X(setattr(X, '__init__', other))
        for i in values:
            Y()
            Y.__new__ = other
    """)
    assert not any(c.constructor_base for c in result.all_api_calls)
