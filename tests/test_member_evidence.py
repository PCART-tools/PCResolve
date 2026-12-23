from textwrap import dedent, indent

import pytest

from pcresolve import analyze_project


HEADER = """
import kit
class Box:
    part: kit.Widget = kit.Widget()
    @classmethod
    def select(owner, key): return getattr(owner, key)
    def take(self, key): return getattr(self, key)
"""


def _result(tmp_path, body, header=HEADER):
    (tmp_path / "view.py").write_text(dedent(header) + dedent(body), encoding="utf-8")
    result = analyze_project(str(tmp_path))
    return ([c for c in result.all_api_calls if c.func_name.endswith(".work")],
            [s for s in result.all_symbol_provenance if s.symbol == "target"])


@pytest.mark.parametrize("selection", [
    "Box.part", "getattr(Box, 'part')", "vars(Box)['part']", "Box.__dict__['part']",
    "Box.select('part')", "Box().part", "Box().take('part')",
])
def test_inline_and_assigned_receivers_agree(tmp_path, selection):
    calls, refs = _result(tmp_path, f"""
        def run():
            {selection}.work()
            target = {selection}
            target.work()
    """)
    assert len(calls) == 2
    assert [call.resolved_func for call in calls] == ["kit.Widget.work"] * 2
    assert refs[0].top_library == "kit"


@pytest.mark.parametrize("selection, change", [
    ("Box.part", "Box = other"),
    ("Box.part", "Box.part = other"),
    ("getattr(Box, 'part')", "Box = other"),
    ("Box.__dict__['part']", "Box.part = other"),
    ("Box.select('part')", "Box.select = other"),
    ("Box.select('part')", "Box.part = other"),
    ("Box.select('part')", "getattr = other"),
    ("Box().take('part')", "Box.take = other"),
])
@pytest.mark.parametrize("scope", ["module", "function"])
def test_deferred_selection_needs_live_receiver_and_accessor(tmp_path, selection, change, scope):
    source = HEADER + (
        f"def read():\n    target = {selection}\n    target.work()\n"
        f"{change}\nread()\n"
    )
    if scope == "function":
        source = "def run():\n" + indent(source, "    ")
    calls, refs = _result(tmp_path, "", source)
    assert calls[0].top_library != "kit"
    assert refs[0].top_library != "kit"


def test_snapshot_is_independent_of_later_class_replacement(tmp_path):
    calls, refs = _result(tmp_path, """
        target = Box.select('part')
        Box.part = other
        Box = other
        target.work()
    """)
    assert calls[0].resolved_func == "kit.Widget.work"
    assert refs[0].top_library == "kit"


@pytest.mark.parametrize("factory", [
    "os.path.join('a', 'b')", "random.choice(['a'])", "vendor.PRODUCE()", "vendor.build()",
])
def test_opaque_factory_name_does_not_prove_a_constructor(tmp_path, factory):
    calls, refs = _result(tmp_path, f"""
        import os, random, vendor
        class Example:
            part = {factory}
        target = Example.part
        target.work()
    """, "")
    library = factory.split(".")[0]
    assert calls[0].top_library == refs[0].top_library == "unknown"
    assert calls[0].alternatives == refs[0].alternatives == [library]
    assert calls[0].resolved_func == "target.work"


def test_lowercase_annotated_constructor_alias(tmp_path):
    calls, refs = _result(tmp_path, """
        from extension.api import entry as create
        class Example:
            part: create = create()
        target = Example.part
        target.work()
    """, "")
    assert calls[0].resolved_func == "extension.api.entry.work"
    assert refs[0].top_library == "extension"


def test_previously_evaluated_declaration_survives_import_rebinding(tmp_path):
    calls, refs = _result(tmp_path, """
        kit = other
        target = Box.part
        target.work()
    """)
    assert calls[0].top_library == refs[0].top_library == "kit"
    assert refs[0].chain[-1] == "kit"


@pytest.mark.parametrize("scope", ["module", "function"])
def test_conditional_replacement_keeps_only_an_alternative(tmp_path, scope):
    body = (
        "target = Box.part\n"
        "if flag: target = {}\n"
        "target.work()\n"
    )
    if scope == "function":
        body = "def run(flag):\n" + indent(body, "    ")
    calls, _ = _result(tmp_path, body)
    assert (calls[0].top_library, calls[0].alternatives) == ("unknown", ["kit"])


def test_conditional_import_is_not_an_unconditional_base(tmp_path):
    calls, _ = _result(tmp_path, """
        if flag:
            from optional_lib import Extension
        def run():
            class Wrapped(Extension): pass
            value = Wrapped()
            value.work()
    """, "")
    assert calls[0].top_library != "optional_lib"


def test_deferred_method_patch_does_not_change_selected_value(tmp_path):
    calls, refs = _result(tmp_path, """
        def read():
            target = Box.part
            target.work()
        kit.Widget.work = other
        read()
    """)
    assert calls[0].top_library != "kit"
    assert refs[0].top_library == "kit"


def test_implicit_receiver_keeps_existing_instance_attribute_evidence(tmp_path):
    calls, _ = _result(tmp_path, """
        from vendor import Base
        import engine
        class View(Base):
            def __init__(self):
                self.client = engine.Service()
            def run(self):
                target = self.client
                target.work()
    """, "")
    assert calls[0].top_library == "engine"
