from textwrap import dedent, indent

import pytest

from pcresolve import ProjectAnalyzer


def _project(tmp_path, body, module="parts", definition="class Box: pass"):
    code = f"import {module} as lib\nimport other\n{definition}\ndef run():\n"
    source = code + indent(dedent(body), "    ") + "\nrun()\n"
    (tmp_path / "demo.py").write_text(source, encoding="utf8")
    analyzer = ProjectAnalyzer(str(tmp_path), reuse_source_facts=True)
    for _ in range(2):
        result = analyzer.analyze()
        yield ({c.func_name: c for c in result.all_api_calls},
               {r.symbol: r for r in result.all_symbol_provenance})


@pytest.mark.parametrize("module, factory", [
    ("pathlib", "Path"), ("vendor.service", "Thing"), ("components", "Widget"),
])
def test_field_identity_survives_aliases_and_isolates_instances(tmp_path, module, factory):
    for calls, refs in _project(tmp_path, f"""
        first = Box()
        second = Box()
        alias = first
        alias.field = lib.{factory}(".")
        second.field = other.Tool()
        first.field.resolve()
        value = alias.field
        alias.field = other.Tool()
        value.resolve()
        first.field.changed()
        second.field.check()
    """, module):
        owner = module.partition(".")[0]
        for name in ("first.field.resolve", "value.resolve"):
            assert calls[name].top_library == owner
            assert calls[name].resolved_func == f"{module}.{factory}.resolve"
        assert refs["value"].top_library == owner
        assert calls["first.field.changed"].top_library == "other"
        assert calls["second.field.check"].top_library == "other"


@pytest.mark.parametrize("assign", [
    "box.member = lib.Client()", "box.member: object = lib.Client()",
    "p = lib.Client()\nbox.member = p",
    "factory = lib.Client\nbox.member = factory()",
])
def test_field_uses_value_at_assignment(tmp_path, assign):
    for calls, _ in _project(tmp_path, "box = Box()\n" + assign +
                             "\nbox.extra = other.Tool()\nbox.member.send()"):
        assert calls["box.member.send"].resolved_func == "parts.Client.send"


@pytest.mark.parametrize("change", [
    "alias.member = unknown", "del alias.member", "box = Box()", "mutate(alias)",
    "setattr(alias, 'member', value)", "if flag: alias.member = other.Tool()",
    "if flag: del box.member",
])
def test_stale_field_cannot_confirm_owner(tmp_path, change):
    body = "box = Box()\nalias = box\nbox.member = lib.Client()\n"
    for calls, _ in _project(tmp_path, body + change + "\nbox.member.send()"):
        assert calls["box.member.send"].top_library != "parts"


@pytest.mark.parametrize("definition", [
    "class Box:\n    def __setattr__(self, key, value): pass",
    "class Box:\n    @property\n    def member(self): return other.Tool()",
    "class Box:\n    def __getattribute__(self, key): return other.Tool()",
])
def test_field_requires_ordinary_storage(tmp_path, definition):
    body = "box = Box()\nbox.member = lib.Client()\nbox.member.send()"
    for calls, _ in _project(tmp_path, body, definition=definition):
        assert calls["box.member.send"].top_library != "parts"


def test_shadowed_field_factory_is_not_external(tmp_path):
    (tmp_path / "parts.py").write_text("class Client: pass\n", encoding="utf8")
    for calls, _ in _project(tmp_path, "b = Box()\nb.field = lib.Client()\nb.field.send()"):
        assert calls["b.field.send"].top_library != "parts"


def test_field_rechecks_the_producer_at_invocation(tmp_path):
    (tmp_path / "demo.py").write_text(dedent("""
        import parts as provider
        class Box: pass
        def run():
            box = Box()
            box.field = provider.Widget()
            box.field.send()
        import replacement as provider
        run()
    """), encoding="utf8")
    result = ProjectAnalyzer(str(tmp_path)).analyze()
    call = next(c for c in result.all_api_calls if c.func_name == "box.field.send")
    assert call.top_library in {"unknown", "replacement"}


@pytest.mark.parametrize("local", [False, True])
def test_named_field_value_does_not_require_a_free_import(tmp_path, local):
    body = dedent("""
        import parts
        box = Box()
        p = parts.Widget()
        box.field = p
        box.field.send()
    """)
    if local:
        body = "def run():\n" + indent(body, "    ") + "\nrun()"
    (tmp_path / "demo.py").write_text("class Box: pass\n" + body, encoding="utf8")
    calls = ProjectAnalyzer(str(tmp_path)).analyze().all_api_calls
    assert next(c for c in calls if c.func_name == "box.field.send").top_library == "parts"


@pytest.mark.parametrize("module, value, method, owner", [
    ("scipy.linalg", "api.svd(data)[0]", "copy", "numpy"),
    ("json", "api.dumps(42)", "strip", "python"),
])
@pytest.mark.parametrize("named", [False, True])
@pytest.mark.parametrize("rebind", [False, True])
def test_field_and_alias_keep_result_contract(
        tmp_path, module, value, method, owner, rebind, named):
    assignment = (f"source = {value}\n            box.item = source"
                  if named else f"box.item = {value}")
    code = dedent(f"""
        import {module} as api
        class Box: pass
        def run():
            box = Box()
            {assignment}
            item = box.item
            box.item.{method}()
            item.{method}()
    """)
    if rebind:
        code += "import replacement as api\n"
    (tmp_path / "demo.py").write_text(code + "run()\n", encoding="utf8")
    result = ProjectAnalyzer(str(tmp_path)).analyze()
    calls = {c.func_name: c.top_library for c in result.all_api_calls}
    alias = next(r for r in result.all_symbol_provenance if r.symbol == "item")
    expected = "unknown" if rebind else owner
    assert calls[f"box.item.{method}"] == calls[f"item.{method}"] == alias.top_library == expected


@pytest.mark.parametrize("tail", [
    "import replacement as lib",
    "Box = factory\nrun()",
    "Box.item = property(get_item)\nrun()",
])
def test_deferred_field_requires_stable_class_and_factory(tmp_path, tail):
    code = dedent("""
        import parts as lib
        class Box: pass
        def run():
            box = Box()
            box.item = lib.Widget()
            x = box.item
            box.item.send()
            x.send()
    """)
    (tmp_path / "demo.py").write_text(code + tail, encoding="utf8")
    result = ProjectAnalyzer(str(tmp_path)).analyze()
    calls = {c.func_name: c.top_library for c in result.all_api_calls}
    assert "parts" not in (calls["box.item.send"], calls["x.send"])
    assert next(r for r in result.all_symbol_provenance if r.symbol == "x").top_library != "parts"
