from textwrap import dedent

import pytest

from pcresolve import analyze_project


def _calls(tmp_path, source):
    (tmp_path / "example.py").write_text(dedent(source), encoding="utf-8")
    return {call.func_name: call for call in analyze_project(str(tmp_path)).all_api_calls}


@pytest.mark.parametrize("parameter, operation", [
    ("setattr", "setattr(value, 'extra', 1)"),
    ("delattr", "delattr(value, 'extra')"),
    ("object", "object.__setattr__(value, 'extra', 1)"),
    ("object", "object.__delattr__(value, 'extra')"),
    ("type", "type.__setattr__(Wrapped, 'extra', 1)"),
    ("type", "type.__delattr__(Wrapped, 'extra')"),
])
def test_shadowed_builtin_cannot_limit_writes_to_the_named_member(tmp_path, parameter, operation):
    calls = _calls(tmp_path, f"""
        from fractions import Fraction
        def run({parameter}):
            class Wrapped(Fraction): pass
            value = Wrapped(1, 3)
            {operation}
            return value.limit_denominator()
    """)
    # An arbitrary callback can replace limit_denominator despite receiving 'extra'.
    call = calls["value.limit_denominator"]
    assert call.top_library == "unknown"
    assert call.resolved_func == "value.limit_denominator"


@pytest.mark.parametrize("imports, operation", [
    ("from builtins import setattr as put", "put(value, 'get', replacement)"),
    ("from builtins import object as Root", "Root.__setattr__(value, 'get', replacement)"),
    ("from builtins import type as Meta", "Meta.__setattr__(Wrapped, 'get', replacement)"),
    ("import builtins as native", "native.setattr(value, 'get', replacement)"),
    ("import builtins as native", "native.object.__setattr__(value, 'get', replacement)"),
    ("import builtins as native", "native.type.__setattr__(Wrapped, 'get', replacement)"),
])
def test_imported_builtin_write_only_invalidates_the_selected_member(tmp_path, imports, operation):
    calls = _calls(tmp_path, f"""
        from collections import UserDict
        {imports}
        def run(replacement):
            class Wrapped(UserDict): pass
            value = Wrapped()
            {operation}
            value.get("k")
            value.items()
    """)
    assert calls["value.get"].top_library == "unknown"
    assert calls["value.items"].resolved_func == "collections.UserDict.items"


@pytest.mark.parametrize("imports, operation", [
    ("from builtins import delattr as remove", "remove(value, 'extra')"),
    ("from builtins import object as Root", "Root.__delattr__(value, 'extra')"),
    ("from builtins import type as Meta", "Meta.__delattr__(Wrapped, 'extra')"),
    ("import builtins as native", "native.delattr(value, 'extra')"),
])
def test_imported_builtin_deletion_preserves_other_members(tmp_path, imports, operation):
    calls = _calls(tmp_path, f"""
        from fractions import Fraction
        {imports}
        def run():
            class Wrapped(Fraction):
                extra = 0
            value = Wrapped(1, 3)
            value.extra = 1
            {operation}
            return value.limit_denominator()
    """)
    assert calls["value.limit_denominator"].resolved_func == "fractions.Fraction.limit_denominator"


@pytest.mark.parametrize("library, base, method", [
    ("aetherprobe", "Ridge", "turn_key"),
    ("vermilion", "Ebb", "resolve_axle"),
    ("external_xyz", "Registration", "pulse"),
])
def test_imported_inheritance_is_independent_of_library_and_method_names(
        tmp_path, library, base, method):
    calls = _calls(tmp_path, f"""
        from {library}.transit import {base} as Portal
        def run(replacement):
            class Wrapped(Portal): pass
            class Override(Portal):
                def {method}(self): pass
            original = Wrapped()
            alias = original
            alias.extra = replacement
            alias.{method}()
            original.{method} = replacement
            original.{method}()
            Wrapped.{method}(alias)
            custom = Override()
            custom.{method}()
    """)
    expected = f"{library}.transit.{base}.{method}"
    for name in ("alias", "Wrapped"):
        call = calls[f"{name}.{method}"]
        assert (call.top_library, call.resolved_func) == (library, expected)
    assert calls[f"original.{method}"].top_library == "unknown"
    assert calls[f"custom.{method}"].top_library == "local"
