from textwrap import dedent, indent

import pytest

from pcresolve import analyze_project


def _calls(tmp_path, source):
    (tmp_path / "example.py").write_text(dedent(source), encoding="utf-8")
    return {call.func_name: call for call in analyze_project(str(tmp_path)).all_api_calls}


def _local_calls(tmp_path, body):
    return _calls(tmp_path, (
        "from collections import UserDict\n"
        "def main():\n"
        "    class Child(UserDict): pass\n"
        "    obj = Child()\n"
        + indent(dedent(body), "    ")
    ))


def test_walrus_keeps_imported_callable_ownership(tmp_path):
    calls = _calls(tmp_path, """
        import json
        from json import loads as parse
        def main():
            if (parse := json.loads):
                return parse('1')
    """)
    assert calls["parse"].top_library == "json"
    assert calls["parse"].resolved_func == "json.loads"


def test_loop_imports_do_not_create_local_callable_evidence(tmp_path):
    calls = _calls(tmp_path, """
        from json import dumps, loads
        def main():
            for op in (dumps, loads):
                op('1')
    """)
    assert calls["op"].top_library in {"unknown", "json"}


@pytest.mark.parametrize("arg", ["{}", "o={'key': 1}"])
def test_actual_argument_overrides_default_instance(tmp_path, arg):
    calls = _local_calls(tmp_path, f"""
        def read(o=obj):
            return o.get('key')
        return read({arg})
    """)
    assert calls["o.get"].top_library == "python"


def test_omitted_argument_uses_default_instance(tmp_path):
    calls = _local_calls(tmp_path, """
        def read(o=obj):
            return o.get('key')
        return read()
    """)
    assert calls["o.get"].resolved_func == "collections.UserDict.get"


@pytest.mark.parametrize("write", ["obj = {}", "obj.get = lambda k: 1"])
def test_free_receiver_validated_at_call(tmp_path, write):
    calls = _local_calls(tmp_path, f"""
        def read():
            return obj.get('key')
        {write}
        return read()
    """)
    assert calls["obj.get"].top_library in {"unknown", "local", "python"}


def test_free_class_rebound_before_construction(tmp_path):
    calls = _local_calls(tmp_path, """
        def read():
            item = Child()
            return item.get('key')
        Child = dict
        return read()
    """)
    assert calls["item.get"].top_library != "collections"


def test_live_closure_alias_does_not_patch_obsolete_instance(tmp_path):
    calls = _local_calls(tmp_path, """
        old = obj
        def patch():
            alias = obj
            alias.get = lambda k: 1
        obj = Child()
        patch()
        old.get('key')
        obj.get('key')
    """)
    assert calls["obj.get"].top_library == "unknown"
    assert calls["old.get"].resolved_func == "collections.UserDict.get"


def test_outer_import_patched_before_nested_call(tmp_path):
    calls = _calls(tmp_path, """
        def main():
            import collections as lib
            def inner():
                class Child(lib.UserDict): pass
                obj = Child()
                return obj.get('key')
            lib.UserDict = dict
            return inner()
    """)
    assert calls["obj.get"].top_library != "collections"


def test_write_uses_receiver_prior_to_argument_rebind(tmp_path):
    calls = _local_calls(tmp_path, """
        alias = obj
        setattr(alias, 'get', (alias := lambda key: 1))
        obj.get('key')
        obj.items()
    """)
    assert calls["obj.get"].top_library == "unknown"
    assert calls["obj.items"].top_library == "collections"


def test_tuple_targets_are_bound_left_to_right(tmp_path):
    calls = _local_calls(tmp_path, """
        obj, obj.get = Child(), lambda key: 1
        return obj.get('key')
    """)
    assert calls["obj.get"].top_library == "unknown"


@pytest.mark.parametrize("shadow", [False, True])
def test_explicit_builtin_super_does_not_escape_its_arguments(tmp_path, shadow):
    parameter = "super" if shadow else ""
    calls = _calls(tmp_path, f"""
        from collections import UserDict
        def main({parameter}):
            class Child(UserDict):
                def __init__(self):
                    super(Child, self).__init__()
            obj = Child()
            return obj.get('k')
    """)
    if shadow:
        assert calls["obj.get"].top_library != "collections"
    else:
        assert calls["obj.get"].resolved_func == "collections.UserDict.get"


def test_dotted_import_does_not_bypass_shadowed_root(tmp_path):
    calls = _calls(tmp_path, """
        import lib.api
        def main(lib):
            class Child(lib.api.Base): pass
            return Child.run()
    """)
    assert calls["Child.run"].top_library != "lib"


def test_dotted_import_keeps_its_exact_binding(tmp_path):
    calls = _calls(tmp_path, """
        import lib.api
        def main():
            class Child(lib.api.Base): pass
            return Child.run()
    """)
    assert calls["Child.run"].resolved_func == "lib.api.Base.run"


@pytest.mark.parametrize("patch", [
    "patch = lambda o=obj: setattr(o, 'get', lambda k: 1)\npatch()",
    "(lambda: setattr(obj, 'get', lambda k: 1))()",
    "def patch(o): o.get = lambda k: 1\npatch(obj)",
    "def patch(o):\n    obj.extra = 1\n    o.get = lambda k: 1\npatch(obj)",
])
def test_called_function_writes_to_its_actual_receiver(tmp_path, patch):
    calls = _local_calls(tmp_path, patch + "\nobj.get('k')\nobj.items()")
    assert calls["obj.get"].top_library == "unknown"
    assert calls["obj.items"].resolved_func == "collections.UserDict.items"


def test_forwarded_closure_reads_binding_at_invocation(tmp_path):
    calls = _local_calls(tmp_path, """
        def read(): return obj.get('key')
        def invoke(): return read()
        obj = {}
        return invoke()
    """)
    assert calls["obj.get"].top_library == "python"


def test_default_arguments_capture_values_from_left_to_right(tmp_path):
    calls = _local_calls(tmp_path, """
        def read(a=obj, b=(obj := {})): return a.get('key')
        return read()
    """)
    assert calls["a.get"].resolved_func == "collections.UserDict.get"


@pytest.mark.parametrize("literal, index", [("[obj]", "0"), ("{'item': obj}", "'item'")])
def test_container_argument_exposes_receiver_to_consumer(tmp_path, literal, index):
    calls = _local_calls(tmp_path, f"""
        def mutate(xs): xs[{index}].get = lambda key: 1
        mutate({literal})
        return obj.get('key')
    """)
    assert calls["obj.get"].top_library == "unknown"


def test_literal_element_is_captured_before_later_walrus(tmp_path):
    calls = _local_calls(tmp_path, """
        first, second = obj, (obj := {})
        first.get('original')
        saved = first
        pair = first, (first := {})
        pair[0].get = lambda key: 1
        return saved.get('updated')
    """)
    assert calls["first.get"].resolved_func == "collections.UserDict.get"
    assert calls["saved.get"].top_library == "unknown"


def test_unpacking_untracked_values_still_records_member_write(tmp_path):
    calls = _local_calls(tmp_path, """
        obj.get, unused = lambda key: 1, None
        return obj.get('key')
    """)
    assert calls["obj.get"].top_library == "unknown"
