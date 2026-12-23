from textwrap import indent

import pytest

from pcresolve import analyze_project


def analyze_members(tmp_path, body, actions="", imports=""):
    source = (
        "from collections import UserDict\n"
        f"{imports}\n"
        "def main():\n"
        "    class Child(UserDict):\n"
        f"{indent(body, '        ')}\n"
        "    obj = Child()\n"
        f"{indent(actions, '    ')}\n"
        "    obj.get('after')\n"
        "    obj.items()\n"
        "    Child.get(obj, 'class')\n"
    )
    (tmp_path / "example.py").write_text(source, encoding="utf-8")
    calls = analyze_project(str(tmp_path)).all_api_calls
    return {call.expression: call for call in calls}


@pytest.mark.parametrize("write", [
    "namespace = self.__dict__\nnamespace['get'] = lambda key: 1",
    "namespace = self.__dict__\nnamespace.update(get=lambda key: 1)",
    "self.__dict__ = {'get': lambda key: 1, 'data': {}}",
    "setattr((alias := self), 'get', lambda key: 1)",
    "(alias := self).get = lambda key: 1",
    "alias = (other := self)\nalias.get = lambda key: 1",
])
def test_constructor_writes_only_block_affected_instance_members(tmp_path, write):
    body = "def __init__(self):\n    super().__init__()\n" + indent(write, "    ")
    calls = analyze_members(tmp_path, body)
    assert calls["obj.get('after')"].top_library in {"local", "unknown"}
    assert calls["obj.items()"].resolved_func == "collections.UserDict.items"
    assert calls["Child.get(obj, 'class')"].resolved_func == "collections.UserDict.get"


@pytest.mark.parametrize("write", [
    "Child.get = lambda self, key: 1",
    "self.__class__.get = lambda self, key: 1",
    "cls = self.__class__\ncls.get = lambda self, key: 1",
])
def test_constructor_class_writes_also_block_calls_on_class(tmp_path, write):
    body = "def __init__(self):\n    super().__init__()\n" + indent(write, "    ")
    calls = analyze_members(tmp_path, body)
    assert calls["obj.get('after')"].top_library in {"local", "unknown"}
    assert calls["Child.get(obj, 'class')"].top_library in {"local", "unknown"}
    assert calls["obj.items()"].resolved_func == "collections.UserDict.items"


@pytest.mark.parametrize("decorator", ["classmethod", "cm"])
def test_class_method_effect_begins_at_invocation(tmp_path, decorator):
    calls = analyze_members(
        tmp_path,
        f"@{decorator}\ndef patch(cls):\n    cls.get = lambda self, key: 1",
        "obj.get('before')\nChild.patch()",
        "from builtins import classmethod as cm",
    )
    assert calls["obj.get('before')"].resolved_func == "collections.UserDict.get"
    assert calls["obj.get('after')"].top_library in {"local", "unknown"}
    assert calls["Child.get(obj, 'class')"].top_library in {"local", "unknown"}
    assert calls["obj.items()"].resolved_func == "collections.UserDict.items"


def test_instance_method_changes_only_invoked_receiver(tmp_path):
    calls = analyze_members(
        tmp_path,
        "def patch(receiver):\n    d = receiver.__dict__\n    d['get'] = lambda key: 1",
        "other = Child()\nobj.get('before')\nobj.patch()\nother.get('unmodified')",
    )
    assert calls["obj.get('before')"].resolved_func == "collections.UserDict.get"
    assert calls["obj.get('after')"].top_library in {"local", "unknown"}
    assert calls["other.get('unmodified')"].resolved_func == "collections.UserDict.get"
    assert calls["obj.items()"].resolved_func == "collections.UserDict.items"


def test_reassigned_alias_and_nested_parameter_do_not_mutate_receiver(tmp_path):
    calls = analyze_members(
        tmp_path,
        "def __init__(self):\n"
        "    super().__init__()\n"
        "    def unused(self): self.get = lambda key: 1\n"
        "    alias = self\n"
        "    alias = UserDict()\n"
        "    alias.get = lambda key: 1",
    )
    assert calls["obj.get('after')"].resolved_func == "collections.UserDict.get"


def test_constructor_calls_later_defined_helper_with_recursive_branch(tmp_path):
    calls = analyze_members(
        tmp_path,
        "def __init__(self):\n"
        "    super().__init__()\n"
        "    self.configure()\n"
        "def configure(self, repeat=False):\n"
        "    if repeat: self.configure()\n"
        "    self.get = lambda key: 1",
    )
    assert calls["obj.get('after')"].top_library in {"local", "unknown"}
    assert calls["obj.items()"].resolved_func == "collections.UserDict.items"
    assert calls["Child.get(obj, 'class')"].resolved_func == "collections.UserDict.get"


def test_static_method_mutates_class_when_called(tmp_path):
    calls = analyze_members(
        tmp_path,
        "@staticmethod\ndef patch():\n    Child.get = lambda self, key: 1",
        "obj.get('before')\nobj.patch()",
    )
    assert calls["obj.get('before')"].resolved_func == "collections.UserDict.get"
    assert calls["obj.get('after')"].top_library in {"local", "unknown"}
    assert calls["obj.items()"].resolved_func == "collections.UserDict.items"
    assert calls["Child.get(obj, 'class')"].top_library in {"local", "unknown"}


@pytest.mark.parametrize("body", [
    "get: object = lambda self, key: 1",
    "if enabled:\n    get = lambda self, key: 1",
    "get, unused = (lambda self, key: 1), None",
    "from project import get",
])
def test_class_bindings_block_only_declared_members(tmp_path, body):
    calls = analyze_members(tmp_path, body)
    assert calls["obj.get('after')"].top_library in {"local", "unknown"}
    assert calls["obj.items()"].resolved_func == "collections.UserDict.items"


def test_replaced_method_and_empty_annotation_do_not_shadow_inherited_get(tmp_path):
    calls = analyze_members(
        tmp_path,
        "get: object\n"
        "def patch(self): self.get = lambda key: 1\n"
        "patch = lambda self: None",
        "obj.patch()",
    )
    assert calls["obj.get('after')"].resolved_func == "collections.UserDict.get"


def test_class_local_alias_for_builtin_descriptor(tmp_path):
    calls = analyze_members(
        tmp_path,
        "from builtins import classmethod as cm\n"
        "@cm\n"
        "def patch(cls): cls.get = lambda self, key: 1",
        "obj.patch()",
    )
    assert calls["Child.get(obj, 'class')"].top_library in {"local", "unknown"}
    assert calls["obj.items()"].resolved_func == "collections.UserDict.items"


def test_shadowed_descriptor_is_not_treated_as_builtin(tmp_path):
    calls = analyze_members(
        tmp_path,
        "classmethod = custom_decorator\n"
        "@classmethod\n"
        "def patch(cls): pass",
        "obj.patch()",
    )
    assert calls["obj.patch()"].top_library == "unknown"


@pytest.mark.parametrize("descriptor, target", [("", "Child"), ("@classmethod\n", "cls")])
def test_class_name_and_implicit_receiver_differ_after_rebinding(tmp_path, descriptor, target):
    calls = analyze_members(
        tmp_path,
        f"{descriptor}def patch(cls): {target}.get = lambda self, key: 1",
        "class Child(UserDict): pass\nother = Child()\nobj.patch()\nother.get('new')",
    )
    original = calls["obj.get('after')"]
    new = calls["other.get('new')"]
    affected, unaffected = (new, original) if target == "Child" else (original, new)
    assert affected.top_library in {"local", "unknown"}
    assert unaffected.resolved_func == "collections.UserDict.get"
