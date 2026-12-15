from textwrap import dedent, indent

import pytest

from pcresolve import analyze_project


def _analyze(tmp_path, source):
    (tmp_path / "example.py").write_text(dedent(source), encoding="utf-8")
    result = analyze_project(str(tmp_path))
    return ({c.func_name: c for c in result.all_api_calls},
            {r.symbol: r for r in result.all_symbol_provenance})


@pytest.mark.parametrize("module, base, member, method", [
    ("quartz.plugins", "Registry", "channel", "flush"),
    ("sample_x", "Q13", "alpha", "m701"),
    ("other_adapter.net", "Stage", "port", "connect"),
])
def test_inheritance_and_attribute_access_survive_renaming(
        tmp_path, module, base, member, method):
    calls, refs = _analyze(tmp_path, f"""
        import {module} as sdk
        from thirdparty.codec import Codec as Factory
        def run():
            class Product(sdk.{base}):
                {member}: Factory = Factory()
            item = Product()
            item.{method}()
            Product.{method}()
            selected = Product.{member}
            selected.process()
    """)
    for receiver in ("item", "Product"):
        call = calls[receiver + "." + method]
        assert call.top_library == module.split(".")[0]
        assert call.resolved_func == f"{module}.{base}.{method}"
    assert calls["selected.process"].resolved_func == "thirdparty.codec.Codec.process"
    assert refs["selected"].top_library == "thirdparty"


@pytest.mark.parametrize("declaration", ["", "(vendor.Base)"])
@pytest.mark.parametrize("selection", [
    "Box.part", "getattr(Box, 'part')", "vars(Box)['part']", "Box.__dict__['part']",
    "Box.choose('part')", "Box.choose(label='part')", "Box().take('part')",
    "Box.raw('part')", "Box.fixed()",
])
def test_source_backed_attribute_selection(tmp_path, declaration, selection):
    calls, refs = _analyze(tmp_path, f"""
        import vendor
        import components as kit
        class Box{declaration}:
            part: kit.Widget = kit.Widget()
            @classmethod
            def choose(owner, label):
                return getattr(owner, label)
            @classmethod
            def raw(owner, label):
                return owner.__dict__[label]
            def take(self, key):
                return getattr(self, key)
            @classmethod
            def fixed(owner):
                return owner.part
        def run():
            target = {selection}
            alias = target
            alias.activate()
    """)
    assert calls["alias.activate"].resolved_func == "components.Widget.activate"
    assert refs["target"].top_library == refs["alias"].top_library == "components"


@pytest.mark.parametrize("namespace, operation", [
    ("catalog", "resolve"), ("inventory", "contains"), ("anything", "delete"),
])
def test_opaque_calls_only_offer_a_candidate(tmp_path, namespace, operation):
    calls, refs = _analyze(tmp_path, f"""
        from component_lib import Root, Device
        def run():
            class Box(Root):
                main = Device()
            target = Box.{namespace}.{operation}("main")
            target.activate()
    """)
    lookup = calls[f"Box.{namespace}.{operation}"]
    assert lookup.resolved_func == f"component_lib.Root.{namespace}.{operation}"
    call = calls["target.activate"]
    assert call.top_library == "unknown"
    assert call.alternatives == ["component_lib"]
    assert call.resolved_func == "target.activate"
    assert refs["target"].top_library == "unknown"
    assert refs["target"].alternatives == ["component_lib"]


@pytest.mark.parametrize("expression", [
    "other", "True", "label", "getattr(elsewhere, label)", "getattr(owner, dynamic())",
    "owner.part if flag else other", "owner.unrelated",
])
def test_accessor_requires_return_evidence(tmp_path, expression):
    calls, _ = _analyze(tmp_path, f"""
        from company import Root, Device
        def run():
            class Box(Root):
                part: Device = Device()
                @classmethod
                def choose(owner, label):
                    return {expression}
            target = Box.choose('part')
            target.activate()
    """)
    assert calls["target.activate"].top_library != "company"


@pytest.mark.parametrize("change", [
    "Box.part = custom", "del Box.part", "if flag: Box.part = custom",
    "Box.choose = other", "alias = Box\nalias.part = custom",
])
def test_member_and_accessor_rebinding_suppress_proof(tmp_path, change):
    calls, _ = _analyze(tmp_path, (
        "import company\n"
        "def run(flag):\n"
        "    class Box(company.Root):\n"
        "        part: company.Device = company.Device()\n"
        "        @classmethod\n"
        "        def choose(owner, key): return getattr(owner, key)\n"
        + indent(change, "    ") + "\n"
        "    selected = Box.choose('part')\n"
        "    selected.activate()\n"
    ))
    assert calls["selected.activate"].top_library != "company"


def test_shadowed_getattr_is_not_a_selector(tmp_path):
    calls, _ = _analyze(tmp_path, """
        import component_lib as api
        def run(getattr):
            class Box(api.Root):
                part: api.Widget = api.Widget()
                @classmethod
                def choose(cls, key): return getattr(cls, key)
            selected = Box.choose('part')
            selected.activate()
    """)
    assert calls["selected.activate"].top_library != "component_lib"


@pytest.mark.parametrize("body", ["pass", "extra = 1", "extra = factory()"])
@pytest.mark.parametrize("scope", ["module", "function"])
def test_inherited_attribute_is_independent_of_unrelated_declarations(tmp_path, body, scope):
    source = (
        f"class Box(vendor.Root): {body}\n"
        "instance = Box()\n"
        "Box.catalog.lookup('part')\n"
        "instance.catalog.lookup('part')\n"
    )
    if scope == "function":
        source = "def run():\n" + indent(source, "    ")
    calls, _ = _analyze(tmp_path, "import vendor\n" + source)
    assert calls["Box.catalog.lookup"].resolved_func == "vendor.Root.catalog.lookup"
    # The base may initialize an instance attribute with an unrelated value.
    assert calls["instance.catalog.lookup"].resolved_func != "vendor.Root.catalog.lookup"


def test_instance_storage_is_not_a_method_namespace_on_the_base(tmp_path):
    calls, _ = _analyze(tmp_path, """
        import plugin
        class Index(plugin.Base):
            def __init__(self):
                self.values = {}
            def keys(self):
                return self.values.keys()
        class Queue(plugin.Base):
            pass
        def main(callback):
            queue = Queue()
            queue.callbacks.append(callback)
    """)
    assert calls["self.values.keys"].top_library == "python"
    assert calls["queue.callbacks.append"].top_library != "plugin"
