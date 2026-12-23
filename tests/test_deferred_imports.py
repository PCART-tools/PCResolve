import ast
from textwrap import dedent

import pytest

from pcresolve import analyze_project, analyze_source
from pcresolve.ownership import ownership_contracts as contracts


def _analyze(tmp_path, body, timeline):
    source = dedent(body) + "\n" + timeline + "\n"
    (tmp_path / "example.py").write_text(source, encoding="utf-8")
    result = analyze_project(str(tmp_path))
    calls = {call.func_name: call for call in result.all_api_calls}
    refs = {ref.symbol: ref for ref in result.all_symbol_provenance}
    return calls, refs


def _check(call, owner, path):
    assert (call.top_library, call.resolved_func) == (owner, path)
    assert call.resolved_chain == [call.func_name, path, owner]


@pytest.mark.parametrize("timeline, owner", [
    ("invoke(); api = alternate", "alpha"),
    ("api = alternate; invoke()", "beta"),
    ("api = alternate; invoke(); api = saved", "beta"),
    ("invoke(); api = saved; invoke()", "alpha"),
])
def test_direct_and_derived_calls_share_one_binding(tmp_path, timeline, owner):
    calls, refs = _analyze(tmp_path, """
        import alpha.service as api
        import beta.service as alternate
        saved = api
        def invoke():
            obj = api.create()
            obj.start()
            send = api.send
            send()
    """, timeline)
    prefix = owner + ".service."
    for name, suffix in (("api.create", "create"), ("obj.start", "create.start"),
                         ("send", "send")):
        _check(calls[name], owner, prefix + suffix)
    for name in ("obj", "send"):
        assert refs[name].top_library == owner
        assert refs[name].chain[-1].split(".")[0] == owner


@pytest.mark.parametrize("timeline", [
    "invoke(); api = other; invoke()",
    "api = other; invoke(); api = saved; invoke()",
    "if flag: api = other\ninvoke()",
])
def test_conflicting_captures_merge_without_a_stale_path(tmp_path, timeline):
    calls, refs = _analyze(tmp_path, """
        import alpha as api
        import beta as other
        saved = api
        def work():
            product = api.create()
            product.start()
        def invoke():
            work()
    """, timeline)
    for name in ("api.create", "product.start"):
        _check(calls[name], "unknown", name)
        assert calls[name].alternatives == ["alpha", "beta"]
    assert refs["product"].top_library == "unknown"
    assert refs["product"].alternatives == ["alpha", "beta"]


@pytest.mark.parametrize("timeline, owner", [
    ("run(); Base = Other", "alpha"),
    ("Base = Other; run()", "beta"),
    ("run(); Base = Other; run()", "unknown"),
])
def test_class_creation_uses_the_live_base(tmp_path, timeline, owner):
    calls, refs = _analyze(tmp_path, """
        from alpha import Root as Base
        from beta import Node as Other
        def run():
            class Child(Base):
                def ping(self):
                    super().ping()
            obj = Child()
            obj.go()
            fn = obj.run
            fn()
    """, timeline)
    for name, method in (("super().ping", "ping"), ("obj.go", "go"), ("fn", "run")):
        path = {"alpha": "alpha.Root.", "beta": "beta.Node."}.get(owner)
        _check(calls[name], owner, path + method if path else name)
        if not path:
            assert calls[name].alternatives == ["alpha", "beta"]
    assert refs["fn"].top_library == owner


@pytest.mark.parametrize("timeline, factory, element", [
    ("run(); alias = other", "vendor", "vendor"),
    ("alias = other; run()", "other", "unknown"),
    ("run(); alias = other; run()", "unknown", "unknown"),
    ("run(); alias.split = replacement", "vendor", "vendor"),
    ("alias.split = replacement; run()", "unknown", "unknown"),
    ("api = other; run()", "vendor", "vendor"),
])
def test_tuple_layout_belongs_to_the_invoked_path(tmp_path, timeline, factory,
                                                 element):
    layout = contracts.TupleLayout("vendor.service.split", size=2, same_owner=(0, 1))
    with contracts.tuple_layouts([layout]):
        calls, refs = _analyze(tmp_path, """
            import vendor.service as api
            import other
            alias = api
            def run():
                left, right = alias.split()
                item = alias.split()[-1]
                left.open()
                item.close()
        """, timeline)
    path = {"vendor": "vendor.service.split", "other": "other.split"}.get(factory)
    _check(calls["alias.split"], factory, path or "alias.split")
    for name in ("left.open", "item.close"):
        expected = path + "." + name.split(".")[1] if element == "vendor" else name
        _check(calls[name], element, expected)
    for name in ("left", "right", "item"):
        assert refs[name].top_library == element


@pytest.mark.parametrize("timeline, valid", [
    ("run(); api = other", True),
    ("api = other; run()", False),
    ("run(); api = other; run()", False),
    ("api.svd = other.svd; run()", False),
    ("api = other", False),
])
def test_item_contract_follows_producer_at_invocation(tmp_path, timeline, valid):
    calls, refs = _analyze(tmp_path, """
        import scipy.linalg as api
        import other
        def run():
            first, second, third = api.svd(data)
            part = api.svd(data)[0]
            copy = part
            first.mean()
            part.sum()
            copy.copy()
            api.svd(data)[1].reshape(2, 2)
            part = other.Widget()
            part.draw()
    """, timeline)
    for name in ("first.mean", "part.sum", "copy.copy", "api.svd(data)[1].reshape"):
        call = calls[name]
        assert call.top_library == ("numpy" if valid else "unknown"), name
        if not valid:
            assert "numpy" not in call.alternatives
    if not valid:
        for name in ("first", "second", "third", "copy"):
            assert refs[name].top_library == "unknown"
    assert calls["part.draw"].top_library == "other"


@pytest.mark.parametrize("timeline", ["api = other; run()", "api = other"])
def test_chained_results_keep_their_import_guard(tmp_path, timeline):
    calls, refs = _analyze(tmp_path, """
        import scipy.spatial.distance as api
        import other
        def run():
            result = api.cdist(a, b).mean()
            result.sum()
            api.cdist(a, b).mean().copy()
    """, timeline)
    for name in ("result.sum", "api.cdist(a, b).mean().copy"):
        assert calls[name].top_library == "unknown"
    assert refs["result"].top_library == "unknown"


@pytest.mark.parametrize("timeline, valid", [
    ("", True),
    ("run(); api = other", True),
    ("api = other", False),
    ("api.dumps = other.dumps", False),
    ("api = other; run()", False),
])
def test_result_guard_without_an_observed_call(tmp_path, timeline, valid):
    calls, refs = _analyze(tmp_path, """
        import json as api
        import other
        def run():
            text = api.dumps(data)
            text.strip()
            api.dumps(data).lower()
    """, timeline)
    expected = "python" if valid else "unknown"
    for name in ("text.strip", "api.dumps(data).lower"):
        assert calls[name].top_library == expected
    assert refs["text"].top_library == expected


def test_cached_deferred_results_preserve_independent_receivers(tmp_path):
    from pcresolve import ProjectAnalyzer

    (tmp_path / "consumer.py").write_text(dedent("""
        import scipy.linalg as api
        import unrelated
        saved = api.svd
        def run():
            old = saved(data)[0]
            old.copy()
            live = api.svd(data)[0]
            alias = live
            alias.copy()
            fresh = unrelated.make(live)
            fresh.draw()
        import different as api
    """), encoding="utf8")
    (tmp_path / "entry.py").write_text("from consumer import run\nrun()\n", encoding="utf8")
    analyzer = ProjectAnalyzer(str(tmp_path), reuse_source_facts=True)
    for _ in range(2):
        result = analyzer.analyze()
        calls = {c.func_name: c for c in result.all_api_calls}
        assert calls["old.copy"].top_library == "numpy"
        assert calls["alias.copy"].top_library == "unknown"
        assert calls["fresh.draw"].top_library == "unrelated"


def test_single_file_consumers_cannot_keep_a_rejected_contract():
    result = analyze_source(dedent("""
        import scipy.linalg as matrix
        import json as codec
        def run():
            left, middle, right = matrix.svd(data)
            left.copy()
            matrix.svd(data)[0].sum()
            text = codec.dumps(data)
            text.strip()
        import other as matrix
        import other as codec
        run()
    """))
    calls = {call.func_name: call for call in result.api_calls}
    for name in ("left.copy", "matrix.svd(data)[0].sum", "text.strip"):
        assert calls[name].top_library == "unknown"
        assert calls[name].chain == ["unknown"]


def test_named_result_alias_keeps_the_producer_guard(tmp_path):
    calls, refs = _analyze(tmp_path, """
        import scipy.linalg as api
        def run():
            if (item := api.svd(data)[0]):
                item.copy()
    """, "import other as api\nrun()")
    assert calls["item.copy"].top_library == refs["item"].top_library == "unknown"


@pytest.mark.parametrize("store, read", [
    ("[api.svd(data)[0], other.Widget()]", "0"),
    ("(api.svd(data)[0], other.Widget())", "-2"),
    ("{'entry': api.svd(data)[0], 'rest': other.Widget()}", "'entry'"),
])
def test_container_read_retains_the_selected_guard(tmp_path, store, read):
    calls, refs = _analyze(tmp_path, f"""
        import scipy.linalg as api
        import other
        def run():
            items = {store}
            x = items[{read}]
            x.copy()
            items[{read}].sum()
    """, "import replacement as api\nrun()")
    assert calls["x.copy"].top_library == refs["x"].top_library == "unknown"
    assert calls[f"items[{read}].sum"].top_library == "unknown"


def test_unrelated_container_slots_remain_independent(tmp_path):
    calls, _ = _analyze(tmp_path, """
        import scipy.linalg as api
        import json
        def run():
            slots = [api.svd(data)[0], json.dumps(42)]
            keep = slots[1]
            keep.strip()
            discard = slots[0]
            discard.copy()
            [elem.copy() for elem in [api.svd(data)[0]]]
    """, "import replacement as api\nrun()")
    assert calls["keep.strip"].top_library == "python"
    assert calls["discard.copy"].top_library == calls["elem.copy"].top_library == "unknown"


@pytest.mark.parametrize("timeline, expected", [
    ("run()\nimport replacement as codec", "python"),
    ("import replacement as codec\nrun()", "unknown"),
])
def test_result_contract_crosses_local_return_and_argument_edges(tmp_path, timeline, expected):
    calls, refs = _analyze(tmp_path, """
        import json as codec
        import json as stable
        def make():
            return codec.dumps(42)
        def consume(x, keep):
            x.strip()
            keep.lower()
        def run():
            value = make()
            value.upper()
            make().strip()
            consume(keep=stable.dumps(42), x=codec.dumps(42))
    """, timeline)
    assert calls["value.upper"].top_library == expected
    assert calls["make().strip"].top_library == expected
    assert calls["x.strip"].top_library == expected
    assert calls["keep.lower"].top_library == "python"
    if expected == "unknown":
        assert refs["value"].top_library == refs["x"].top_library == expected


@pytest.mark.parametrize("producer", ["make", "wrapper"])
def test_result_guard_reaches_module_level_consumers(tmp_path, producer):
    calls, refs = _analyze(tmp_path, """
        import json as codec
        def make():
            return codec.dumps(42)
        def wrapper():
            return make()
    """, f"import replacement as codec\nx = {producer}()\nx.strip()\n{producer}().lower()")
    assert calls["x.strip"].top_library == refs["x"].top_library == "unknown"
    assert calls[f"{producer}().lower"].top_library == "unknown"


def test_enclosing_scope_and_different_members_of_one_library(tmp_path):
    calls, _ = _analyze(tmp_path, """
        def outer():
            from supplier import fetch as task
            def run():
                task()
            run()
            from supplier import put as task
            run()
    """, "outer()")
    _check(calls["task"], "supplier", "task")


def test_unproven_rebind_keeps_only_proven_alternatives(tmp_path):
    calls, _ = _analyze(tmp_path, """
        from supplier import fetch as task
        def run():
            task()
    """, "run(); task = dynamic(); run()")
    _check(calls["task"], "unknown", "task")
    assert calls["task"].alternatives == ["supplier"]


@pytest.mark.parametrize("timeline, owner", [
    ("run(); task = second", "alpha"),
    ("task = second; run()", "beta"),
    ("run(); task = second; run()", "unknown"),
])
def test_direct_import_result_and_inline_chain(tmp_path, timeline, owner):
    calls, refs = _analyze(tmp_path, """
        from alpha import create as task
        from beta import build as second
        def run():
            value = task()
            value.open()
            task().open()
    """, timeline)
    prefix = {"alpha": "alpha.create", "beta": "beta.build"}.get(owner)
    _check(calls["task"], owner, prefix or "task")
    for name in ("value.open", "task().open"):
        _check(calls[name], owner, prefix + ".open" if prefix else name)
    assert refs["value"].top_library == owner


def test_module_alias_snapshots_a_callable_before_a_patch(tmp_path):
    calls, refs = _analyze(tmp_path, """
        import alpha as api
        import beta
        saved = api.send
        def run():
            saved()
            api.send()
    """, "api.send = replacement; run(); api = beta")
    _check(calls["saved"], "alpha", "alpha.send")
    _check(calls["api.send"], "unknown", "api.send")
    assert refs["saved"].top_library == "alpha"


def test_patch_within_body_only_invalidates_later_reads(tmp_path):
    calls, _ = _analyze(tmp_path, """
        import alpha as api
        def run():
            saved = api.send
            api.send = replacement
            saved()
            api.send()
    """, "run()")
    _check(calls["saved"], "alpha", "alpha.send")
    _check(calls["api.send"], "unknown", "api.send")


def test_rebound_project_module_cannot_reuse_an_external_owner(tmp_path):
    (tmp_path / "projectlib.py").write_text("def start(): pass\n", encoding="utf-8")
    calls, _ = _analyze(tmp_path, """
        import external as api
        import projectlib
        def run():
            api.start()
    """, "api = projectlib; run()")
    assert calls["api.start"].top_library in {"unknown", "local"}
    assert "external" not in calls["api.start"].resolved_func


def test_captured_import_in_an_outer_alias_is_forwarded(tmp_path):
    calls, _ = _analyze(tmp_path, """
        import alpha as api
        import beta
        def outer():
            copy = api
            def inner():
                copy.start()
            inner()
    """, "api = beta; outer()")
    _check(calls["copy.start"], "beta", "beta.start")


@pytest.mark.parametrize("timeline, owner", [
    ("run(); api = other", "python"),
    ("api = other; run()", "unknown"),
    ("run(); api = other; run()", "unknown"),
])
def test_aggregate_result_is_guarded_with_its_elements(tmp_path, timeline, owner):
    calls, refs = _analyze(tmp_path, """
        import matplotlib.pyplot as api
        import other
        def run():
            pair = api.subplots()
            pair.count(None)
            api.subplots().count(None)
    """, timeline)
    for name in ("pair.count", "api.subplots().count"):
        assert calls[name].top_library == owner
        assert "other" not in calls[name].resolved_func
    assert refs["pair"].top_library == owner


def test_rebound_local_producer_cannot_introduce_a_variable_owner(tmp_path):
    (tmp_path / "projectlib.py").write_text("def create(): pass\n", encoding="utf-8")
    calls, refs = _analyze(tmp_path, """
        import external as api
        import projectlib
        def run():
            value = api.create()
            value.use()
    """, "api = projectlib; run()")
    assert calls["value.use"].top_library in {"unknown", "local"}
    assert "external" not in calls["api.create"].chain
    assert refs["value"].top_library in {"unknown", "local"}


def test_duplicate_wrapper_invocations_share_a_deferred_read(monkeypatch):
    from pcresolve.ownership.collect.single_file import SingleFileAnalyzer

    code = "import alpha as api\nimport beta\ndef run0(): api.work()\n"
    for i in range(1, 10):
        code += f"def run{i}(): run{i-1}(); run{i-1}()\n"
    tracer = SingleFileAnalyzer("example")
    apply_closure = tracer._apply_inheritance_closure
    module_reads = []

    def observe(closure, actuals):
        if tracer.current_scope() is tracer.module_scope:
            module_reads.extend(closure.reads)
        apply_closure(closure, actuals)

    monkeypatch.setattr(tracer, "_apply_inheritance_closure", observe)
    tracer.visit(ast.parse(code + "api = beta\nrun9()\n"))
    assert len(module_reads) == 1
    assert list(tracer.invoked_imports.values()) == [("beta.work",)]


def test_patched_old_base_does_not_poison_new_super_lookup(tmp_path):
    calls, _ = _analyze(tmp_path, """
        from old import Root
        from replacement import Parent
        def run():
            class Child(Root):
                def check(self):
                    super().read()
            obj = Child()
            obj.read()
    """, "Root.read = patch; Root = Parent; run()")
    for name in ("obj.read", "super().read"):
        _check(calls[name], "replacement", "replacement.Parent.read")


def test_reused_consumer_rechecks_live_path_against_project_modules(tmp_path):
    from pcresolve.ownership.analyzer import ProjectAnalyzer

    consumer = tmp_path / "example.py"
    consumer.write_text(dedent("""
        import alpha as api
        import selected
        def run():
            api.open()
        api = selected
        run()
    """), encoding="utf-8")
    analyzer = ProjectAnalyzer(str(tmp_path), reuse_source_facts=True)
    call = next(c for c in analyzer.analyze().all_api_calls if c.func_name == "api.open")
    _check(call, "selected", "selected.open")
    cached = analyzer._source_fact_cache[str(consumer)]
    (tmp_path / "selected.py").write_text("def open(): pass\n", encoding="utf-8")
    call = next(c for c in analyzer.analyze().all_api_calls if c.func_name == "api.open")
    assert analyzer._source_fact_cache[str(consumer)] is cached
    assert call.top_library in {"unknown", "local"}
    assert "selected" not in call.alternatives


def test_rebinding_retains_every_receiver_attribute(tmp_path):
    calls, _ = _analyze(tmp_path, """
        import matplotlib.pyplot as api
        import other
        def run():
            fig, ax = api.subplots()
            fig.canvas.draw()
            ax.xaxis.get_locator()
    """, "run(); api = other")
    _check(calls["fig.canvas.draw"], "matplotlib", "matplotlib.pyplot.subplots.canvas.draw")
    _check(calls["ax.xaxis.get_locator"], "matplotlib",
           "matplotlib.pyplot.subplots.xaxis.get_locator")


def test_builtin_type_check_keeps_imported_class_intact(tmp_path):
    calls, _ = _analyze(tmp_path, """
        import vendor.service
        def run():
            if isinstance(obj, vendor.service.Route):
                vendor.service.Route.open(obj)
    """, "run()")
    _check(calls["vendor.service.Route.open"], "vendor", "vendor.service.Route.open")


def test_dotted_filename_does_not_make_a_captured_alias_local(tmp_path):
    (tmp_path / "vendor.api.Root.Helper.py").write_text(dedent("""
        from vendor.api import Root
        import other
        def run():
            alias = Root.Helper
            alias()
        run()
        Root = other
    """), encoding="utf-8")
    result = analyze_project(str(tmp_path))
    call = next(c for c in result.all_api_calls if c.func_name == "alias")
    _check(call, "vendor", "vendor.api.Root.Helper")
