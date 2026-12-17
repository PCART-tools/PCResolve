from textwrap import dedent

import pytest

from pcresolve import analyze_project


def _analyze(tmp_path, code):
    (tmp_path / "example.py").write_text(dedent(code), encoding="utf-8")
    result = analyze_project(str(tmp_path))
    return ({c.func_name: c for c in result.all_api_calls},
            {r.symbol: r for r in result.all_symbol_provenance})


@pytest.mark.parametrize("assignment", [
    "first, second = charts.subplots()",
    "result = charts.subplots(); first, second = result",
    "first = charts.subplots()[0]; second = charts.subplots()[-1]",
    "result = charts.subplots(); first = result[0]; second = result[-1]",
    "from matplotlib.pyplot import subplots as factory; first, second = factory()",
])
def test_unpack_and_index_separate_items_from_container(tmp_path, assignment):
    calls, refs = _analyze(tmp_path, f"""
        import matplotlib.pyplot as charts
        def show():
            {assignment}
            first.refresh()
            second.draw()
            item = first.colorbar(other)
            item.update_bruteforce()
            item.draw_all()
            edge = second.spines['left']
            edge.cla()
            charts.subplots().count(None)
    """)
    for name in ("first.refresh", "second.draw", "item.update_bruteforce",
                 "item.draw_all", "edge.cla"):
        assert calls[name].top_library == "matplotlib", (name, calls[name].chain)
    assert refs["first"].top_library == refs["second"].top_library == "matplotlib"
    assert calls["charts.subplots().count"].top_library == "python"


@pytest.mark.parametrize("factory", ["ui.figure()", "Figure()"])
def test_same_named_instance_method_is_not_a_module_tuple_factory(tmp_path, factory):
    calls, _ = _analyze(tmp_path, f"""
        import matplotlib.pyplot as ui
        from matplotlib.figure import Figure
        chart = {factory}
        ax = chart.subplots()
        ax.plot()
        chart.subplots().scatter()
        ui.subplots().count(None)
    """)
    assert calls["ax.plot"].top_library == "matplotlib"
    assert calls["chart.subplots().scatter"].top_library == "matplotlib"
    assert calls["ui.subplots().count"].top_library == "python"


def test_external_tuple_layout_is_scoped_by_path_and_analyzer(tmp_path):
    from pcresolve import ProjectAnalyzer
    from pcresolve.ownership.ownership_contracts import TupleLayout, tuple_layouts

    (tmp_path / "example.py").write_text(dedent("""
        import kit.io as api
        from kit.io import fetch as get
        import kit.view as view
        first, second = api.fetch()
        first.draw()
        second.draw()
        get().count(None)
        a, b = get(options)
        b.draw()
        other = view.fetch()
        other.run()
    """), encoding="utf8")
    rule = TupleLayout("kit.io.fetch", 2, (0,), (1,))
    with tuple_layouts([rule]):
        analyzer = ProjectAnalyzer(str(tmp_path), reuse_source_facts=True)
    for _ in range(2):
        calls = {c.func_name: c for c in analyzer.analyze().all_api_calls}
        assert calls["first.draw"].top_library == calls["second.draw"].top_library == "kit"
        assert calls["get().count"].top_library == "python"
        assert calls["b.draw"].top_library == "unknown"
        assert calls["other.run"].top_library == "kit"
    plain = {c.func_name: c for c in analyze_project(str(tmp_path)).all_api_calls}
    assert plain["get().count"].top_library != "python"


def test_tuple_layout_validation():
    from pcresolve.ownership.ownership_contracts import TupleLayout, tuple_layouts

    for args in [("create", 1, (0,)), ("kit.create", 1, (1,)), ("kit.create", 2, (0,), (0,))]:
        with pytest.raises(ValueError):
            TupleLayout(*args)
    rule = TupleLayout("kit.create", 2, (0,))
    with pytest.raises(ValueError):
        with tuple_layouts([rule, rule]):
            pytest.fail("duplicate accepted")


@pytest.mark.parametrize("args", ["2, 3", "squeeze=False", "**options", "*args", "rows"])
def test_variable_layout_does_not_assume_uniform_elements(tmp_path, args):
    calls, _ = _analyze(tmp_path, f"""
        import matplotlib.pyplot as ui
        def run():
            head, rest = ui.subplots({args})
            head.draw()
            rest.flatten()
    """)
    assert calls["head.draw"].top_library == "matplotlib"
    assert calls["rest.flatten"].top_library == "unknown"


def test_unrelated_import_and_shadowed_factory_do_not_gain_result_evidence(tmp_path):
    calls, _ = _analyze(tmp_path, """
        import unrelated as ui
        from matplotlib.pyplot import subplots
        def run(subplots):
            left, right = subplots()
            left.draw()
            first, second = ui.subplots()
            second.draw()
    """)
    assert calls["left.draw"].top_library != "matplotlib"
    assert calls["second.draw"].top_library != "matplotlib"


def test_source_tuple_fields_can_have_different_owners(tmp_path):
    calls, refs = _analyze(tmp_path, """
        import supplier_alpha as first
        import supplier_beta as second
        def run():
            a, b = first.Item(), second.Stream()
            a.send()
            b.recv()
    """)
    assert calls["a.send"].top_library == refs["a"].top_library == "supplier_alpha"
    assert calls["b.recv"].top_library == refs["b"].top_library == "supplier_beta"


def test_local_return_keeps_ordered_element_sources(tmp_path):
    calls, _ = _analyze(tmp_path, """
        import supplier_alpha as first
        import supplier_beta as second
        def make_pair():
            return first.Item(), second.Stream()
        def run():
            a, b = make_pair()
            a.send()
            b.recv()
    """)
    assert calls["a.send"].top_library == "supplier_alpha"
    assert calls["b.recv"].top_library == "supplier_beta"


@pytest.mark.parametrize("name, factory", [
    ("alpha_io", "acquire"), ("industrial", "start_session"),
])
def test_tuple_contract_is_positional_and_import_bound(tmp_path, name, factory):
    from pcresolve.ownership import ownership_contracts as contracts

    path = f"{name}.service.{factory}"
    layout = contracts.TupleLayout(path, size=3, same_owner=(1,), default_only=(2,))
    with contracts.tuple_layouts([layout]):
        calls, _ = _analyze(tmp_path, f"""
            from {name}.service import {factory} as prepare
            def run():
                a, b, c = prepare()
                a.start()
                b.start()
                c.start()
                alias = prepare
                first, middle, last = alias(options)
                first.start()
                middle.start()
                last.start()
        """)
    for receiver in ("b", "c", "middle"):
        assert calls[receiver + ".start"].top_library == name
    for receiver in ("a", "first", "last"):
        assert calls[receiver + ".start"].top_library == "unknown"


def test_starred_unpack_supports_exact_suffix_and_list_remainder(tmp_path):
    calls, _ = _analyze(tmp_path, """
        from matplotlib import pyplot as ui
        *head, final = ui.subplots()
        head.append(other)
        final.draw()
    """)
    assert calls["head.append"].top_library == "python"
    assert calls["final.draw"].top_library == "matplotlib"


@pytest.mark.parametrize("module", ["matplotlib.py", "matplotlib/pyplot.py"])
def test_local_module_does_not_receive_an_external_tuple_layout(tmp_path, module):
    file = tmp_path / module
    file.parent.mkdir(exist_ok=True)
    file.write_text("def subplots(): return None, None\n", encoding="utf-8")
    calls, refs = _analyze(tmp_path, """
        import matplotlib.pyplot as ui
        left, right = ui.subplots()
        left.draw()
        right.draw()
    """)
    for name in ("left", "right"):
        assert calls[name + ".draw"].top_library != "matplotlib"
        assert refs[name].top_library != "matplotlib"


@pytest.mark.parametrize("change", [
    "ui = replacement", "ui.subplots = lambda: ({}, {})",
    "alias = ui\nalias.subplots = replacement",
])
def test_deferred_tuple_contract_checks_its_import(tmp_path, change):
    calls, refs = _analyze(tmp_path, dedent("""
        import matplotlib.pyplot as ui
        import replacement
        def run():
            left, right = ui.subplots()
            last = ui.subplots()[-1]
            left.draw()
            right.draw()
            last.draw()
    """) + change + "\nrun()")
    for name in ("left", "right", "last"):
        assert calls[name + ".draw"].top_library != "matplotlib"
        assert refs[name].top_library != "matplotlib"


@pytest.mark.parametrize("setup, change", [
    ("alias = ui.subplots", "alias = other.make"),
    ("alias = ui", "alias = other"),
])
def test_deferred_tuple_contract_checks_the_used_alias(tmp_path, setup, change):
    producer = "alias" if setup.endswith("subplots") else "alias.subplots"
    calls, refs = _analyze(tmp_path, f"""
        import matplotlib.pyplot as ui
        import other
        {setup}
        def run():
            left, right = {producer}()
            left.draw()
        {change}
        run()
    """)
    assert calls["left.draw"].top_library != "matplotlib"
    assert refs["left"].top_library != "matplotlib"


def test_late_patch_invalidates_a_function_local_import(tmp_path):
    calls, refs = _analyze(tmp_path, """
        import matplotlib.pyplot as ui
        def run():
            import matplotlib.pyplot as other
            left, right = other.subplots()
            left.draw()
        ui.subplots = replacement
        run()
    """)
    assert calls["left.draw"].top_library != "matplotlib"
    assert refs["left"].top_library != "matplotlib"


def test_tuple_fields_survive_argument_and_return_binding(tmp_path):
    calls, refs = _analyze(tmp_path, """
        import matplotlib.pyplot as ui
        def show(figure):
            figure.draw()
        def make():
            left, right = ui.subplots()
            show(left)
            return right
        last = make()
        last.plot()
    """)
    assert calls["figure.draw"].top_library == "matplotlib"
    assert calls["last.plot"].top_library == refs["last"].top_library == "matplotlib"


def test_tuple_contract_rechecked_with_cached_consumer(tmp_path):
    from pcresolve.ownership.analyzer import ProjectAnalyzer

    consumer = tmp_path / "example.py"
    consumer.write_text(dedent("""
        from matplotlib.pyplot import subplots as make
        def run():
            pair = make()
            last = pair[-1]
            last.draw()
    """), encoding="utf-8")
    analyzer = ProjectAnalyzer(str(tmp_path), reuse_source_facts=True)
    first = analyzer.analyze()
    call = next(c for c in first.all_api_calls if c.func_name == "last.draw")
    assert call.top_library == "matplotlib"
    cached = analyzer._source_fact_cache[str(consumer)]
    local = tmp_path / "matplotlib" / "pyplot.py"
    local.parent.mkdir()
    local.write_text("def subplots(): return None, None\n", encoding="utf-8")
    second = analyzer.analyze()
    assert analyzer._source_fact_cache[str(consumer)] is cached
    call = next(c for c in second.all_api_calls if c.func_name == "last.draw")
    ref = next(s for s in second.all_symbol_provenance if s.symbol == "last")
    assert call.top_library != "matplotlib"
    assert ref.top_library != "matplotlib"


def test_literal_items_observe_rebinding_in_evaluation_order(tmp_path):
    calls, refs = _analyze(tmp_path, """
        import supplier_alpha as first
        import supplier_beta as second
        def run():
            source = first
            a, b, c = source.Item(), second.make(source := second), source.Stream()
            a.send()
            b.recv()
            c.take()
    """)
    assert calls["a.send"].top_library == refs["a"].top_library == "supplier_alpha"
    for name in ("b.recv", "c.take"):
        assert calls[name].top_library == "supplier_beta"


@pytest.mark.parametrize("elements", ["first, second", "left, right"])
def test_literal_unpack_uses_each_existing_binding(tmp_path, elements):
    calls, _ = _analyze(tmp_path, f"""
        import source_one as first
        import source_two as second
        def run():
            left = first.Item()
            right = second.Stream()
            a, b = {elements}
            a.send()
            b.recv()
    """)
    assert calls["a.send"].top_library == "source_one"
    assert calls["b.recv"].top_library == "source_two"
