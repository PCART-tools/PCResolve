import ast
from textwrap import dedent, indent

import pytest

from pcresolve import analyze_project
from pcresolve.ownership.collect.single_file import SingleFileAnalyzer


def _calls(tmp_path, source):
    (tmp_path / "example.py").write_text(dedent(source), encoding="utf-8")
    return {call.func_name: call for call in analyze_project(str(tmp_path)).all_api_calls}


def test_later_loop_iteration_may_have_a_different_receiver(tmp_path):
    calls = _calls(tmp_path, """
        from collections import UserDict
        def main():
            class Child(UserDict): pass
            obj = Child()
            keep = Child()
            for _ in (1, 2):
                obj.get("key")
                keep.items()
                obj = {}
    """)
    assert calls["obj.get"].top_library == "unknown"
    assert calls["obj.get"].resolved_func == "obj.get"
    assert calls["keep.items"].resolved_func == "collections.UserDict.items"


def test_loop_alias_can_patch_a_different_instance_on_the_next_iteration(tmp_path):
    calls = _calls(tmp_path, """
        from collections import UserDict
        def main():
            class Child(UserDict): pass
            obj = Child()
            alias = Child()
            for _ in (1, 2):
                alias.get = lambda key: "patched"
                alias = obj
            obj.get("key")
            obj.items()
    """)
    assert calls["obj.get"].top_library in {"local", "unknown"}
    assert calls["obj.get"].resolved_func == "obj.get"
    assert calls["obj.items"].resolved_func == "collections.UserDict.items"


def test_exception_handler_accounts_for_receiver_at_raise(tmp_path):
    calls = _calls(tmp_path, """
        from collections import UserDict
        def main(flag):
            class Child(UserDict): pass
            obj = Child()
            keep = Child()
            try:
                obj = {}
                if flag:
                    raise ValueError()
                obj = Child()
            except ValueError:
                keep.items()
                return obj.get("key")
    """)
    assert calls["obj.get"].top_library in {"python", "unknown"}
    assert calls["obj.get"].resolved_func == "obj.get"
    assert calls["keep.items"].resolved_func == "collections.UserDict.items"


@pytest.mark.parametrize("expression", [
    "((obj := Child()) for _ in (1,))",
    "[(obj := Child()) for _ in ()]",
])
def test_unexecuted_comprehension_walrus_preserves_builtin_receiver(tmp_path, expression):
    calls = _calls(tmp_path, f"""
        from collections import UserDict
        def main():
            class Child(UserDict): pass
            obj = {{}}
            keep = Child()
            unused = {expression}
            keep.items()
            return obj.get("key")
    """)
    assert calls["obj.get"].top_library == "python"
    assert calls["obj.get"].resolved_func == "obj.get"
    assert calls["keep.items"].resolved_func == "collections.UserDict.items"


@pytest.mark.parametrize("import_first", [True, False])
def test_inner_class_uses_base_in_the_invoking_branch(tmp_path, import_first):
    invoke = dedent("""\
        from collections import UserDict as Base
        def inner():
            class Child(Base): pass
            obj = Child()
            return obj.get("key")
        return inner()
    """)
    rebind = "Base = dict\n"
    condition, first, second = (
        ("flag", invoke, rebind) if import_first else ("not flag", rebind, invoke)
    )
    calls = _calls(tmp_path, (
        "def main(flag):\n"
        f"    if {condition}:\n"
        + indent(first, "        ")
        + "    else:\n"
        + indent(second, "        ")
    ))
    assert calls["obj.get"].top_library == "collections"
    assert calls["obj.get"].resolved_func == "collections.UserDict.get"


def test_boolean_assignments_without_classes_avoid_quadratic_lookup_cost(monkeypatch):
    lookup = getattr(SingleFileAnalyzer, "_inheritance_name_values", None)
    count = 0

    def counted_lookup(visitor, name):
        nonlocal count
        count += 1
        return lookup(visitor, name)

    if lookup is not None:
        monkeypatch.setattr(SingleFileAnalyzer, "_inheritance_name_values", counted_lookup)

    def lookups(size):
        before = count
        source = "def f(flag):\n" + "".join(f"    x{i} = flag and {i}\n" for i in range(size))
        SingleFileAnalyzer().visit(ast.parse(source))
        return count - before

    small = lookups(40)
    large = lookups(80)
    assert large <= 3 * small


def test_evaluation_order_preserves_existing_call_list_order():
    analyzer = SingleFileAnalyzer()
    analyzer.visit(ast.parse(dedent("""
        @decorate()
        def run(value=default()) -> annotation():
            return [convert(x) for x in items() if allowed(x)]
    """)))
    expected = ["default", "convert", "items", "allowed", "decorate", "annotation"]
    assert [call["func_name"] for call in analyzer.api_calls] == expected
    assert [call.func_name for call in analyzer.call_site_objects] == expected


def test_loop_alias_can_refer_to_later_receiver(tmp_path):
    calls = _calls(tmp_path, """
        from collections import UserDict
        def main():
            class Child(UserDict): pass
            obj = Child()
            for _ in (1, 2):
                alias = obj
                alias.get('key')
                obj = {}
    """)
    assert calls["alias.get"].top_library == "unknown"


def test_for_evaluates_iterable_before_binding_and_skips_empty_writes(tmp_path):
    calls = _calls(tmp_path, """
        from collections import UserDict
        def main():
            class Child(UserDict): pass
            obj = Child()
            for _ in ():
                obj.get = lambda key: 1
            for alias in [Child()]:
                alias.items()
            return obj.get('key')
    """)
    assert calls["alias.items"].resolved_func == "collections.UserDict.items"
    assert calls["obj.get"].resolved_func == "collections.UserDict.get"
