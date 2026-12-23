import ast
from pathlib import Path
from textwrap import dedent

import pytest

from pcresolve import analyze_project
from pcresolve.ownership.analyzer import ProjectAnalyzer
from pcresolve.ownership.collect.local_class_facts import ClassValue
from pcresolve.ownership.collect.single_file import SingleFileAnalyzer


FIXTURE = Path(__file__).parent / "fixtures" / "function_local_inheritance"


def test_function_local_classes_preserve_identity_and_member_ownership():
    calls = analyze_project(str(FIXTURE)).all_api_calls
    validate = [call for call in calls if call.func_name == "Child.validate"]
    assert [(c.top_library, c.resolved_func) for c in validate] == [
        ("lib_a", "lib_a.Base.validate"),
        ("lib_b", "lib_b.sub.Base.validate"),
    ]
    by_name = {c.func_name: c for c in calls}
    expected = {
        "obj.run": ("lib_a", "lib_a.Base.run"),
        "obj.own": ("local", "obj.own"),
        "obj.after_redefinition": ("lib_a", "lib_a.Base.after_redefinition"),
        "new.after_redefinition": ("lib_b", "lib_b.sub.Base.after_redefinition"),
        "obj.inherited": ("lib_a", "lib_a.Base.inherited"),
        "obj.unrelated": ("lib_b", "lib_b.sub.Base.unrelated"),
        "obj.imported_at_definition": ("lib_c", "lib_c.Base.imported_at_definition"),
    }
    for name, classification in expected.items():
        call = by_name[name]
        assert (call.top_library, call.resolved_func) == classification
        if call.top_library != "local":
            assert call.reason == "TRANSITIVE_IMPORT"
            assert call.alternatives == [call.top_library]
    assert {c.top_library for c in calls if c.func_name == "Child"} == {"local"}


def test_function_local_inheritance_respects_invalidation_and_return_boundaries():
    calls = analyze_project(str(FIXTURE)).all_api_calls
    by_name = {c.func_name: c for c in calls}
    assert by_name["obj.before_patch"].top_library == "lib_b"
    for name in (
        "obj.patched", "obj.class_patch", "obj.replaced", "output.result_method",
        "obj.branch_method", "obj.deleted_method", "obj.alias_patch", "obj.container_patch",
    ):
        assert by_name[name].top_library in {"local", "unknown"}


def test_cached_function_local_inheritance_reuses_call_facts():
    analyzer = ProjectAnalyzer(str(FIXTURE), reuse_source_facts=True)
    cold = analyzer.analyze().all_api_calls
    assert any(c.resolved_func == "lib_a.Base.run" for c in cold)
    assert analyzer.analyze().all_api_calls == cold
    assert analyzer._ownership_run.source_facts_reused > 0


def test_import_of_project_class_is_not_external(tmp_path):
    (tmp_path / "helpers.py").write_text(
        "class Base:\n    def run(self): pass\n", encoding="utf-8",
    )
    (tmp_path / "consumer.py").write_text(
        "from helpers import Base\n"
        "def main():\n"
        "    class Child(Base): pass\n"
        "    Child().run()\n"
        "    obj = Child()\n"
        "    obj.run()\n",
        encoding="utf-8",
    )
    calls = analyze_project(str(tmp_path)).all_api_calls
    assert next(c for c in calls if c.func_name == "obj.run").top_library == "local"


@pytest.mark.parametrize("mutation", ["lib.Base = ProjectBase", "alias.Base = ProjectBase"])
def test_overwritten_module_import_does_not_support_inheritance(tmp_path, mutation):
    path = tmp_path / "example.py"
    path.write_text(
        "import lib_a as lib\n"
        "class ProjectBase:\n    def run(self): pass\n"
        "def main():\n"
        "    class Child(lib.Base): pass\n"
        "    Child.run()\n"
        "alias = lib\n"
        f"{mutation}\n",
        encoding="utf-8",
    )
    calls = analyze_project(str(path)).all_api_calls
    call = next(c for c in calls if c.func_name == "Child.run")
    assert call.top_library == "local"


def test_module_class_sharing_local_class_name_does_not_override_lexical_evidence(tmp_path):
    path = tmp_path / "example.py"
    path.write_text(
        "from lib_a import Base as A\n"
        "from lib_b import Base as B\n"
        "def main():\n"
        "    class Child(B):\n"
        "        def own(self): pass\n"
        "    obj = Child()\n"
        "    obj.inherited()\n"
        "    obj.own()\n"
        "class Child(A): pass\n",
        encoding="utf-8",
    )
    calls = {c.func_name: c for c in analyze_project(str(path)).all_api_calls}
    assert calls["obj.inherited"].top_library == "lib_b"
    assert calls["obj.inherited"].resolved_func == "lib_b.Base.inherited"
    assert calls["obj.own"].top_library == "local"


@pytest.mark.parametrize("replacement", [
    "class Base(dict): pass",
    "Base, spare = dict, None",
    "Base = dict",
])
def test_base_import_rebinding(tmp_path, replacement):
    path = tmp_path / "example.py"
    path.write_text(
        "def main():\n"
        "    from collections import UserDict as Base\n"
        f"    {replacement}\n"
        "    class Child(Base): pass\n"
        "    obj = Child()\n"
        "    obj.get('key')\n",
        encoding="utf-8",
    )
    call = next(c for c in analyze_project(str(path)).all_api_calls if c.func_name == "obj.get")
    assert call.top_library in {"local", "python", "unknown"}


def test_inherited_builtin_keeps_python_owner(tmp_path):
    path = tmp_path / "example.py"
    path.write_text(dedent("""
        from builtins import dict as Base
        def main():
            class Child(Base): pass
            obj = Child()
            obj.get('key')
        """), encoding="utf-8")
    call = next(c for c in analyze_project(str(path)).all_api_calls if c.func_name == "obj.get")
    assert (call.top_library, call.reason) == ("python", "BUILTIN")


@pytest.mark.parametrize("mutation", [
    "(done := setattr(obj, 'get', lambda key: 'local'))",
    "(alias := obj)\n    alias.get = lambda key: 'local'",
    "obj.__dict__['get'] = lambda key: 'local'",
    "obj.__class__.get = lambda self, key: 'local'",
    "lib.UserDict.get = lambda self, key: 'local'",
    "[setattr(obj, 'get', lambda key: 'local') for _ in range(1)]",
    "def patch(): obj.get = lambda key: 'local'\n    patch()",
    "class Patch: obj.get = lambda key: 'local'",
])
def test_visible_mutation_blocks_external_ownership(tmp_path, mutation):
    path = tmp_path / "example.py"
    path.write_text(
        "import collections as lib\n"
        "def main():\n"
        "    class Child(lib.UserDict): pass\n"
        "    obj = Child()\n"
        f"    {mutation}\n"
        "    obj.get('key')\n",
        encoding="utf-8",
    )
    call = next(c for c in analyze_project(str(path)).all_api_calls if c.func_name == "obj.get")
    assert call.top_library in {"local", "unknown"}


def test_branch_merge_uses_candidates_and_preserves_unrelated_receivers(tmp_path):
    path = tmp_path / "example.py"
    path.write_text(dedent("""
        from lib_a import BaseA
        from lib_b import BaseB
        def outer(flag):
            def inner():
                class A(BaseA):
                    helper = lambda self: None
                    @staticmethod
                    def tool():
                        pass
                class B(BaseB): pass
                keep = A()
                if flag:
                    obj = A()
                else:
                    obj = B()
                obj.run()
                keep.run()
            return inner()
        """), encoding="utf-8")
    calls = {c.func_name: c for c in analyze_project(str(path)).all_api_calls}
    assert calls["obj.run"].top_library == "unknown"
    assert calls["obj.run"].alternatives == ["lib_a", "lib_b"]
    assert calls["keep.run"].resolved_func == "lib_a.BaseA.run"


@pytest.mark.parametrize("mutation", [
    "self.__dict__['get'] = lambda key: 'local'",
    "object.__setattr__(self, 'get', lambda key: 'local')",
    "alias = self\n            alias.get = lambda key: 'local'",
])
def test_constructor_shadows_only_the_mutated_member(tmp_path, mutation):
    path = tmp_path / "example.py"
    path.write_text(
        "from collections import UserDict\n"
        "def main():\n"
        "    class Child(UserDict):\n"
        "        def __init__(self):\n"
        "            super().__init__()\n"
        f"            {mutation}\n"
        "    obj = Child()\n"
        "    obj.get('key')\n"
        "    obj.items()\n",
        encoding="utf-8",
    )
    calls = {c.func_name: c for c in analyze_project(str(path)).all_api_calls}
    assert calls["obj.get"].top_library in {"local", "unknown"}
    assert calls["obj.items"].resolved_func == "collections.UserDict.items"


@pytest.mark.parametrize("body", [
    "setattr((alias := obj), 'get', lambda key: 1)",
    "(alias := obj).get = lambda key: 1",
    "alias = (other := obj)\n    alias.get = lambda key: 1",
    "alias = obj.__dict__\n    alias['get'] = lambda key: 1",
    "obj.__dict__ = {'get': lambda key: 1}",
    "for alias in [obj]:\n        alias.get = lambda key: 1",
    "for _ in (0,):\n        alias = obj\n        alias.get = lambda key: 1",
    "try:\n        alias = obj\n        alias.get = lambda key: 1\n    except Exception: pass",
    "def reset():\n        nonlocal obj\n        obj = {}\n    reset()",
    "def patch(alias=obj): alias.get = lambda key: 1\n    patch()",
    "class Patch:\n        alias = obj\n        alias.get = lambda key: 1",
    "[setattr(alias, 'get', lambda key: 1) for alias in [obj]]",
    "def patch(): obj.get = lambda key: 1\n    obj = Child()\n    patch()",
    "patch = lambda: setattr(obj, 'get', lambda key: 1)\n    patch()",
])
def test_inheritance_invalidates_visible_receiver_changes(tmp_path, body):
    (tmp_path / "example.py").write_text(
        "from collections import UserDict\n"
        "def main():\n"
        "    class Child(UserDict): pass\n"
        "    obj = Child()\n"
        f"    {body}\n"
        "    return obj.get('key')\n",
        encoding="utf-8",
    )
    call = next(c for c in analyze_project(str(tmp_path)).all_api_calls if c.func_name == "obj.get")
    assert call.top_library != "collections"
    assert call.resolved_func != "collections.UserDict.get"


@pytest.mark.parametrize("name", ["Base", "Child"])
def test_nested_function_rebind_invalidates_definition_or_constructor(tmp_path, name):
    middle = f"    def reset():\n        nonlocal {name}\n        {name} = dict\n    reset()\n"
    (tmp_path / "example.py").write_text(
        "def main():\n"
        "    from collections import UserDict as Base\n"
        + (middle if name == "Base" else "")
        + "    class Child(Base): pass\n"
        + (middle if name == "Child" else "")
        + "    obj = Child()\n    obj.get('key')\n",
        encoding="utf-8",
    )
    call = next(c for c in analyze_project(str(tmp_path)).all_api_calls if c.func_name == "obj.get")
    assert call.top_library != "collections"


@pytest.mark.parametrize("arms", [
    "if flag:\n        obj = Child()\n    else:\n        obj = {}",
    "if not flag:\n        obj = {}\n    else:\n        obj = Child()",
    "obj = Child() if flag else {}",
])
def test_conflicting_builtin_and_inheritance_evidence_is_order_independent(tmp_path, arms):
    (tmp_path / "example.py").write_text(
        "from collections import UserDict\n"
        "def f(flag):\n"
        "    class Child(UserDict): pass\n"
        f"    {arms}\n"
        "    obj.get('key')\n", encoding="utf-8",
    )
    call = next(c for c in analyze_project(str(tmp_path)).all_api_calls if c.func_name == "obj.get")
    assert (call.top_library, call.reason, call.alternatives) == (
        "unknown", "FLOW_MERGE", ["collections"],
    )


def test_nested_scope_and_control_flow_keep_unaffected_members(tmp_path):
    (tmp_path / "example.py").write_text(dedent("""
        def outer(flag):
            from collections import UserDict
            def inner():
                global unused
                class Child(UserDict):
                    a, b = 1, 2
                    class Helper: pass
                    @staticmethod
                    def own(): pass
                obj = Child()
                obj.own()
                def same_name(obj): return obj
                same_name(None)
                if flag:
                    obj.get = lambda key: 1
                else:
                    obj.get('unmodified')
                class Other:
                    obj = {}
                    def method(self, default=obj.get('class-local')): pass
                for _ in (0,):
                    obj.items()
                try:
                    obj.values() or ()
                except Exception:
                    pass
                obj.get('joined')
            return inner()
        """), encoding="utf-8")
    calls = {c.expression: c for c in analyze_project(str(tmp_path)).all_api_calls}
    assert calls["obj.own()"].top_library == "local"
    assert calls["obj.get('unmodified')"].resolved_func == "collections.UserDict.get"
    assert calls["obj.get('class-local')"].top_library == "python"
    assert calls["obj.items()"].resolved_func == "collections.UserDict.items"
    assert calls["obj.values()"].resolved_func == "collections.UserDict.values"
    assert calls["obj.get('joined')"].top_library == "unknown"


def test_conditional_expression_retains_both_inherited_owners(tmp_path):
    (tmp_path / "example.py").write_text(dedent("""
        from lib_a import Base as BaseA
        from lib_b import Base as BaseB
        def f(flag):
            class A(BaseA): pass
            class B(BaseB): pass
            obj = A() if flag else B()
            obj.run()
        """), encoding="utf-8")
    call = next(c for c in analyze_project(str(tmp_path)).all_api_calls if c.func_name == "obj.run")
    assert (call.top_library, call.alternatives) == ("unknown", ["lib_a", "lib_b"])

def test_call_evidence_uses_live_class_and_instance_bindings(monkeypatch):
    source = (FIXTURE / "example.py").read_text(encoding="utf-8")
    seen = {}
    snapshot = SingleFileAnalyzer._snapshot_inheritance_member

    def capture(visitor, node, location):
        snapshot(visitor, node, location)
        if not isinstance(node.func, ast.Attribute):
            return
        receiver = node.func.value
        if not isinstance(receiver, ast.Name) or node.func.attr != "after_redefinition":
            return
        scope = visitor.current_scope()
        binding = scope.bindings[receiver.id]
        instance, = binding.inheritance_values
        assert isinstance(instance, ClassValue) and instance.construction is not None
        assert instance.class_key in visitor._inheritance_classes
        assert "function_local_member" in location
        seen.setdefault(receiver.id, []).append(
            (visitor._binding_key(binding), instance.class_key))

    monkeypatch.setattr(SingleFileAnalyzer, "_snapshot_inheritance_member", capture)
    SingleFileAnalyzer().visit(ast.parse(source))
    assert {name: len(calls) for name, calls in seen.items()} == {"obj": 1, "new": 1}
    assert all(a != b for a, b in zip(seen["obj"][0], seen["new"][0]))

def test_deferred_lambda_does_not_apply_its_writes_at_definition(tmp_path):
    (tmp_path / "example.py").write_text(dedent("""
        from collections import UserDict
        def main():
            class Child(UserDict): pass
            obj = Child()
            patch = lambda: setattr(obj, "get", lambda key: 1)
            return obj.get("unmodified")
        """), encoding="utf-8")
    call = next(c for c in analyze_project(str(tmp_path)).all_api_calls if c.func_name == "obj.get")
    assert call.resolved_func == "collections.UserDict.get"


def test_repeated_loop_write_invalidates_only_the_affected_member(tmp_path):
    (tmp_path / "example.py").write_text(dedent("""
        from collections import UserDict
        def main():
            class Child(UserDict): pass
            obj = Child()
            for item in (1, 2):
                obj.get("key")
                obj.items()
                obj.get = lambda key: item
        """), encoding="utf-8")
    calls = {c.func_name: c for c in analyze_project(str(tmp_path)).all_api_calls}
    assert calls["obj.get"].top_library == "unknown"
    assert calls["obj.items"].resolved_func == "collections.UserDict.items"
