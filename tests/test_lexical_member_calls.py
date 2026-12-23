from textwrap import dedent, indent

import pytest

from pcresolve import analyze_project


def _calls(tmp_path, source):
    (tmp_path / "example.py").write_text(dedent(source), encoding="utf-8")
    return analyze_project(str(tmp_path)).all_api_calls


def _in_function(tmp_path, body, header="from plugin.api import Root as Base"):
    calls = _calls(tmp_path, header + "\ndef run():\n" + indent(dedent(body), "    "))
    return {c.func_name: c for c in calls}


@pytest.mark.parametrize("imports, path", [
    ("from vendor import Parent as Base", "vendor.Parent"),
    ("from tools.net import Remote as Base", "tools.net.Remote"),
    ("import outside as pkg\nBase = pkg.Source", "outside.Source"),
])
def test_super_uses_the_actual_base_binding(tmp_path, imports, path):
    body = imports + """
class Middle(Base):
    def read(self): return super().read()
class Child(Middle):
    def activate(self): return super().activate()
"""
    calls = _in_function(tmp_path, body)
    for method in ("read", "activate"):
        call = calls["super()." + method]
        assert call.top_library == path.split(".")[0]
        expected = path + ".read" if method == "read" else "super().activate"
        assert call.resolved_func == expected


def test_super_owners_do_not_leak_between_same_named_classes(tmp_path):
    calls = _calls(tmp_path, """
        from one import Root
        class Widget(Root):
            def read(self): return super().read()
        from two import Next
        class Widget(Next):
            def read(self): return super().read()
    """)
    assert [(c.top_library, c.resolved_func) for c in calls if c.func_name == "super().read"] == [
        ("one", "one.Root.read"), ("two", "two.Next.read"),
    ]


@pytest.mark.parametrize("change", [
    "Base = dict", "Base = factory()", "class Base: pass", "if flag: Base = other",
    "super = other",
])
def test_super_rejects_stale_or_shadowed_names(tmp_path, change):
    call = _in_function(tmp_path, change + """
class Child(Base):
    def get(self, key): return super().get(key)
""")["super().get"]
    assert call.top_library != "plugin"
    assert not call.resolved_func.startswith("plugin.")


@pytest.mark.parametrize("expression", [
    "Child().go()", "fn = obj.go\nfn()", "fn = obj.go\ncopy = fn\ncopy()",
    "fn = Child.go\nfn(obj)", "fn = Child().go\nfn()", "Child.go(obj)", "obj.go()",
])
@pytest.mark.parametrize("levels", [1, 3])
def test_inherited_calls_use_the_imported_ancestor(tmp_path, expression, levels):
    middle = "class First(Base): pass\nclass Middle(First): pass\n" if levels > 1 else ""
    name = expression.splitlines()[-1].rsplit("(", 1)[0]
    source = middle + "class Child(" + ("Middle" if middle else "Base") + "): pass\n"
    calls = _in_function(tmp_path, source + "obj = Child()\n" + expression)
    assert calls[name].resolved_func == "plugin.api.Root.go"
    assert calls[name].top_library == "plugin"
    assert calls["Child"].top_library == "local"


def test_method_alias_keeps_the_value_at_selection(tmp_path):
    calls = _in_function(tmp_path, """
        class Middle(Base): pass
        class Child(Middle): pass
        obj = Child()
        f = obj.go
        Middle.go = replacement
        f()
        late = obj.go
        late()
        obj.go()
        obj.other()
    """)
    assert calls["f"].resolved_func == "plugin.api.Root.go"
    assert calls["late"].top_library != "plugin"
    assert calls["obj.go"].top_library != "plugin"
    assert calls["obj.other"].resolved_func == "plugin.api.Root.other"


@pytest.mark.parametrize("body", [
    "def go(self): pass",
    "go = shadowed",
    "def __init__(self): self.go = shadowed",
    "def __getattr__(self, name): return shadowed",
])
def test_intermediate_class_can_block_inheritance(tmp_path, body):
    calls = _in_function(tmp_path, (
        "class Middle(Base):\n" + indent(body, "    ")
        + "\nclass Child(Middle): pass\nobj = Child()\nobj.go()\nChild().go()\n"
        "fn = obj.go\nfn()\n"
    ))
    assert all(calls[name].top_library != "plugin" for name in ("obj.go", "Child().go", "fn"))


def test_bound_method_alternatives_cannot_claim_one_owner(tmp_path):
    calls = _in_function(tmp_path, """
        from alternate import Other
        class First(Base): pass
        class Second(Other): pass
        fn = First().run if flag else Second().run
        fn()
    """)
    assert calls["fn"].top_library == "unknown"
    assert calls["fn"].alternatives == ["alternate", "plugin"]


def test_super_uses_local_override_with_imported_grandparent(tmp_path):
    calls = _in_function(tmp_path, """
        class Middle(Base):
            def start(self): pass
        class Child(Middle):
            def start(self): return super().start()
        Child().start()
    """)
    assert calls["super().start"].top_library == "local"
    assert calls["Child().start"].top_library == "local"


def test_rebinding_a_free_method_reference_invalidates_it(tmp_path):
    calls = _in_function(tmp_path, """
        class Child(Base): pass
        fn = Child().start
        def wrapper(): fn()
        fn = other
        wrapper()
    """)
    assert calls["fn"].top_library != "plugin"


def test_invoked_constructor_does_not_lose_super_identity(tmp_path):
    calls = _calls(tmp_path, """
        from plugin.api import Root as Base
        def run():
            class Child(Base):
                def __init__(self): super().__init__()
            Child()
            observe(Base)
        run()
    """)
    call = next(c for c in calls if c.func_name == "super().__init__")
    assert call.resolved_func == "plugin.api.Root.__init__"


def test_aliased_method_does_not_outlive_patched_free_receiver(tmp_path):
    calls = _in_function(tmp_path, """
        class Child(Base): pass
        value = Child()
        def wrapper():
            fn = value.run
            fn()
        value.run = other
        wrapper()
    """)
    assert calls["fn"].top_library != "plugin"


def test_dotted_filename_does_not_shadow_an_imported_class(tmp_path):
    (tmp_path / "vendor.api.Entry.py").write_text(dedent("""
        from vendor.api import Entry
        class Child(Entry):
            def read(self):
                return super().read()
    """), encoding="utf-8")
    calls = analyze_project(str(tmp_path)).all_api_calls
    call = next(c for c in calls if c.func_name == "super().read")
    assert call.resolved_func == "vendor.api.Entry.read"


def test_local_super_method_follows_the_parent_binding(tmp_path):
    calls = _in_function(tmp_path, """
        class Base:
            def start(self): pass
        class Child(Base):
            def start(self): return super().start()
        from later import Replacement as Base
    """)
    assert calls["super().start"].top_library == "local"


@pytest.mark.parametrize("rebind", [True, False])
def test_captured_parent_is_resolved_when_inner_runs(tmp_path, rebind):
    calls = _in_function(tmp_path, f"""
        class Middle(Base): pass
        def inner():
            class Child(Middle):
                def read(self): return super().read()
            Child().go()
            fn = Child().run
            fn()
        {"Middle = other" if rebind else "pass"}
        inner()
    """)
    for name in ("super().read", "Child().go", "fn"):
        assert (calls[name].top_library == "plugin") is not rebind, name


@pytest.mark.parametrize("helper", ["__init__", "prepare"])
def test_parent_method_effects_apply_to_the_derived_receiver(tmp_path, helper):
    calls = _in_function(tmp_path, f"""
        class Middle(Base):
            def {helper}(self): self.start = replacement
        class Child(Middle):
            def __init__(self): super().{helper}()
        Child().start()
        Child().other()
    """)
    assert calls["Child().start"].top_library != "plugin"
    assert calls["Child().other"].top_library == "plugin"


def test_captured_parent_patch_blocks_only_the_written_method(tmp_path):
    calls = _in_function(tmp_path, """
        class Middle(Base): pass
        def inner():
            class Child(Middle): pass
            Child().read()
            Child().other()
        Middle.read = replacement
        inner()
    """)
    assert calls["Child().read"].top_library != "plugin"
    assert calls["Child().other"].top_library == "plugin"


@pytest.mark.parametrize("change", ["Middle.read = replacement", "Base.read = replacement"])
def test_super_lookup_sees_patches_at_method_invocation(tmp_path, change):
    calls = _in_function(tmp_path, f"""
        class Middle(Base): pass
        class Child(Middle):
            def run(self):
                super().read()
                super().other()
        {change}
        Child().run()
    """)
    assert calls["super().read"].top_library != "plugin"
    assert calls["super().other"].top_library == "plugin"
