from pathlib import Path
from textwrap import dedent, indent

import pytest

from pcresolve import ProjectAnalyzer, analyze_project
from pcresolve.ownership.ownership_contracts import MemberLookup, member_lookups


FIXTURE = Path(__file__).parent / "fixtures" / "model_field_lookup"
GET_FIELD = "django.db.models.Model._meta.get_field"
FILE_FIELD = "django.db.models.FileField"
FILE_LOOKUP = MemberLookup(GET_FIELD, FILE_FIELD, "field_name", "name")
BASE_LOOKUP = "django.db.models.base.Model._meta.get_field"


def _analyze(tmp_path, source, lookups=()):
    (tmp_path / "example.py").write_text(dedent(source), encoding="utf-8")
    with member_lookups(lookups):
        return analyze_project(str(tmp_path))


def _calls(tmp_path, body, declaration="file = models.FileField()", extra="", lookups=()):
    result = _analyze(tmp_path, (
        "from django.db import models\n"
        f"{extra}\n"
        "def run(name, flag):\n"
        "    class Document(models.Model):\n"
        + indent(dedent(declaration), "        ")
        + "\n"
        + indent(dedent(body), "    ")
        + "\n"
    ), lookups)
    return {call.func_name: call for call in result.all_api_calls}


def test_class_instance_chain_and_provenance():
    unconfigured = analyze_project(str(FIXTURE))
    for call in unconfigured.all_api_calls:
        if call.func_name in {"file_field.get_directory_name", "alias.get_filename", "title.clean"}:
            assert (call.top_library, call.alternatives) == ("unknown", ["django"])
    lookups = [FILE_LOOKUP, MemberLookup(GET_FIELD, "django.db.models.CharField",
                                         "field_name", "name")]
    with member_lookups(lookups):
        analyzer = ProjectAnalyzer(str(FIXTURE), reuse_source_facts=True)
    result = analyzer.analyze()
    calls = {call.func_name: call for call in result.all_api_calls}
    for name in ("Upload", "instance", "Book"):
        lookup = calls[name + "._meta.get_field"]
        assert (lookup.top_library, lookup.resolved_func) == ("django", GET_FIELD)
    expected = {
        "file_field.get_directory_name": FILE_FIELD,
        "alias.get_filename": FILE_FIELD,
        "title.clean": "django.db.models.CharField",
        "Book._meta.get_field('title').to_python": "django.db.models.CharField",
    }
    for name, constructor in expected.items():
        call = calls[name]
        assert call.top_library == "django"
        assert call.resolved_func == constructor + "." + name.rsplit(".", 1)[-1]
    refs = {ref.symbol: ref for ref in result.all_symbol_provenance if ref.scope_name == "example"}
    for symbol in ("file_field", "alias", "title"):
        assert refs[symbol].top_library == "django"
    cached = analyzer.analyze()
    assert cached.all_api_calls == result.all_api_calls
    assert cached.all_symbol_provenance == result.all_symbol_provenance


@pytest.mark.parametrize("keyword", ["field_name", "selector"])
def test_import_and_receiver_aliases_with_keyword_lookup(tmp_path, keyword):
    result = _analyze(tmp_path, f"""
        from django.db.models import Model as Base
        from django.db.models.fields.files import FileField as Column
        def run():
            class Document(Base):
                file: object = Column()
            data = Document._meta
            stored = data.get_field({keyword}="file")
            stored.get_filename("x")
    """)
    calls = {call.func_name: call for call in result.all_api_calls}
    assert calls["data.get_field"].resolved_func == GET_FIELD
    method = calls["stored.get_filename"]
    assert (method.top_library, method.alternatives) == ("unknown", ["django"])
    assert method.resolved_func == "stored.get_filename"
    ref = next(p for p in result.all_symbol_provenance if p.symbol == "stored")
    assert (ref.top_library, ref.alternatives) == ("unknown", ["django"])


@pytest.mark.parametrize("lookup", ["name", "'missing'", "*args", "'file', 'extra'"])
def test_unproved_field_does_not_inherit_lookup_owner(tmp_path, lookup):
    calls = _calls(tmp_path, f"""
        field = Document._meta.get_field({lookup})
        field.get_directory_name()
    """)
    assert calls["Document._meta.get_field"].resolved_func == GET_FIELD
    method = calls["field.get_directory_name"]
    assert method.top_library != "django"
    assert not method.alternatives


@pytest.mark.parametrize("declaration", [
    "file = models.NotAField()",
    "file = models.FileField(name='another_name')",
    "file = models.FileField(**options)",
    "file = models.ManyToManyField(*options)",
    "file = models.ManyToManyField('self', 'other')",
])
def test_opaque_lookup_does_not_infer_factory_specific_semantics(tmp_path, declaration):
    calls = _calls(tmp_path, """
        field = Document._meta.get_field("file")
        field.get_filename("x")
    """, declaration, lookups=[
        FILE_LOOKUP,
        MemberLookup(GET_FIELD, "django.db.models.ManyToManyField", "field_name", "name", 1),
    ])
    assert calls["Document._meta.get_field"].resolved_func == GET_FIELD
    method = calls["field.get_filename"]
    assert method.top_library != "django"
    assert method.resolved_func == "field.get_filename"


@pytest.mark.parametrize("declaration", [
    "file = custom.FileField()",
    "file = models.FileField()\nfile = object()",
    "if flag: file = models.FileField()",
    "file = models.FileField() if flag else object()",
])
def test_unproven_or_overwritten_field_declaration(tmp_path, declaration):
    calls = _calls(tmp_path, """
        field = Document._meta.get_field("file")
        field.get_filename("x")
    """, declaration, "import custom")
    method = calls["field.get_filename"]
    assert method.top_library != "django"
    assert not method.alternatives


@pytest.mark.parametrize("mutation", [
    "Document._meta = custom",
    "meta = Document._meta\nmeta.get_field = custom",
    "Document = custom",
    "if flag: Document = custom",
    "setattr(Document, '_meta', custom)",
])
def test_modified_model_or_metadata_cannot_prove_a_field(tmp_path, mutation):
    calls = _calls(tmp_path, mutation + "\nfield = Document._meta.get_field('file')\n"
                   "field.get_directory_name()")
    assert calls["Document._meta.get_field"].top_library != "django"
    assert calls["field.get_directory_name"].top_library != "django"
    assert not calls["field.get_directory_name"].alternatives


@pytest.mark.parametrize("base", ["Model", "custom.Model"])
def test_similarly_named_local_models_are_not_django(tmp_path, base):
    result = _analyze(tmp_path, f"""
        from django.db import models
        import custom
        class Model: pass
        def run():
            class Document({base}):
                file = models.FileField()
            field = Document._meta.get_field("file")
            field.get_directory_name()
    """)
    assert not any(call.top_library == "django" for call in result.all_api_calls
                   if "get_field" in call.func_name or "get_directory" in call.func_name)


def test_project_local_django_package_is_not_external(tmp_path):
    (tmp_path / "django.py").write_text("class db: pass\n", encoding="utf-8")
    result = _analyze(tmp_path, """
        from django.db import models
        def run():
            class Document(models.Model):
                file = models.FileField()
            field = Document._meta.get_field("file")
            field.get_directory_name()
    """)
    assert all(c.top_library != "django" for c in result.all_api_calls
               if "get_" in c.func_name)
    assert all(r.top_library != "django" for r in result.all_symbol_provenance
               if r.symbol == "field")


def test_field_mutations_follow_alias_and_member_identity(tmp_path):
    calls = _calls(tmp_path, """
        first = getattr(Document, "file")
        alias = first
        alias.get_filename = custom
        again = getattr(Document, "file")
        again.get_filename("x")
        first.get_directory_name()
        other = getattr(Document, "other")
        other.get_filename("x")
        first = {}
        first.get("x")
    """, "file: models.FileField = models.FileField()\n"
         "other: models.FileField = models.FileField()")
    assert calls["again.get_filename"].top_library != "django"
    assert calls["first.get_directory_name"].resolved_func == FILE_FIELD + ".get_directory_name"
    assert calls["other.get_filename"].resolved_func == FILE_FIELD + ".get_filename"
    assert calls["first.get"].top_library == "python"


def test_repeated_class_names_and_ambiguous_receivers(tmp_path):
    calls = _calls(tmp_path, """
        old = Document
        class Document(models.Model):
            file: models.CharField = models.CharField()
        new = getattr(Document, "file")
        previous = getattr(old, "file")
        new.clean()
        previous.clean()
        uncertain = new if flag else {}
        uncertain.get("key")
    """, "file: models.FileField = models.FileField()")
    assert calls["new.clean"].resolved_func == "django.db.models.CharField.clean"
    assert calls["previous.clean"].resolved_func == FILE_FIELD + ".clean"
    assert calls["uncertain.get"].top_library == "unknown"


@pytest.mark.parametrize("scope", ["module", "function"])
@pytest.mark.parametrize("change", ["Document = other", "Document._meta.get_field = other"])
def test_deferred_lookup_uses_live_model_binding(tmp_path, scope, change):
    body = (
        "class Document(models.Model):\n"
        "    file = models.FileField()\n"
        "def read():\n"
        "    field = Document._meta.get_field('file')\n"
        "    field.get_filename('x')\n"
        f"{change}\n"
        "read()\n"
    )
    if scope == "function":
        body = "def run():\n" + indent(body, "    ")
    result = _analyze(tmp_path, "from django.db import models\n" + body)
    assert all(c.top_library != "django" for c in result.all_api_calls if "get_" in c.func_name)
    assert all(r.top_library != "django" for r in result.all_symbol_provenance
               if r.symbol == "field")


def test_deferred_field_receiver_is_checked_at_invocation(tmp_path):
    calls = _calls(tmp_path, """
        field = getattr(Document, "file")
        def read(): return field.get_filename("x")
        field = other
        read()
    """)
    assert calls["field.get_filename"].top_library != "django"


def test_instance_write_may_also_affect_inherited_class_attribute(tmp_path):
    calls = _calls(tmp_path, """
        instance = Document()
        instance._meta.get_field = custom
        field = Document._meta.get_field("file")
        field.get_filename("x")
    """)
    assert calls["Document._meta.get_field"].top_library != "django"
    assert calls["field.get_filename"].top_library != "django"


def test_method_return_does_not_inherit_the_field_owner(tmp_path):
    result = _analyze(tmp_path, """
        from django.db import models
        def main():
            class Document(models.Model):
                file = models.FileField()
            path = Document._meta.get_field("file").get_filename("x")
            path.upper()
    """)
    ref = next(r for r in result.all_symbol_provenance if r.symbol == "path")
    assert ref.top_library != "django"
    assert not ref.alternatives
    upper = next(c for c in result.all_api_calls if c.func_name == "path.upper")
    assert upper.top_library != "django"
    assert not upper.alternatives


def test_builtin_argument_overrides_field_default(tmp_path):
    calls = _calls(tmp_path, """
        def read(field=getattr(Document, "file")):
            return field.get("key")
        read({})
    """)
    assert calls["field.get"].top_library == "python"


def test_module_model_instance_metadata_overridden_in_init(tmp_path):
    result = _analyze(tmp_path, """
        from django.db import models
        class Document(models.Model):
            file = models.FileField()
            def __init__(self):
                self._meta = custom
        def main():
            instance = Document()
            field = instance._meta.get_field("file")
            field.get_filename("x")
            Document._meta.get_field("file")
    """)
    calls = {c.func_name: c for c in result.all_api_calls}
    assert calls["instance._meta.get_field"].top_library != "django"
    assert calls["field.get_filename"].top_library != "django"
    assert calls["Document._meta.get_field"].resolved_func == GET_FIELD


@pytest.mark.parametrize("constructor, arguments", [
    ("django.db.models.fields.files.FileField", "upload_to='uploads/'"),
    ("django.db.models.fields.CharField", "max_length=12"),
    ("django.db.models.ManyToManyField", "'self'"),
    ("django.db.models.fields.related.ManyToManyField", "'self'"),
    ("django.contrib.postgres.fields.CICharField", "max_length=12"),
    ("django.contrib.postgres.fields.citext.CICharField", "max_length=12"),
])
def test_lookup_preserves_aliased_constructor_path(tmp_path, constructor, arguments):
    module, _, name = constructor.rpartition(".")
    result = _analyze(tmp_path, f"""
        from {module} import {name} as make
        from django.db.models.base import Model
        class Doc(Model):
            item = make({arguments})
        selected = Doc._meta.get_field("item")
        selected.check()
    """, [MemberLookup(BASE_LOOKUP, constructor, "field_name", "name", 1)])
    call = next(c for c in result.all_api_calls if c.func_name == "selected.check")
    assert (call.top_library, call.resolved_func) == ("django", constructor + ".check")


@pytest.mark.parametrize("selection", [
    "Document._meta.get_field('file')",
    "Document._meta.get_field(field_name='file')",
    "Document()._meta.get_field('file')",
])
def test_verified_selection_resolves_declared_constructor(tmp_path, selection):
    calls = _calls(tmp_path, f"""
        field = {selection}
        field.get_directory_name()
        alias = field
        alias.get_filename("path")
    """, "file = models.FileField(upload_to='uploads/')", lookups=[FILE_LOOKUP])
    for name in ("field.get_directory_name", "alias.get_filename"):
        call = calls[name]
        assert call.top_library == "django"
        assert call.resolved_func == FILE_FIELD + "." + name.split(".")[1]
        assert call.resolved_chain == [name, call.resolved_func, "django"]


@pytest.mark.parametrize("selection", [
    "Document.registry.get_field('file')",
    "Document._meta.contains('file')",
    "Document._meta.get_field(selector='file')",
])
def test_unverified_selector_never_proves_a_return_type(tmp_path, selection):
    calls = _calls(tmp_path, f"field = {selection}\nfield.get_filename('x')",
                   lookups=[FILE_LOOKUP])
    assert calls["field.get_filename"].top_library == "unknown"


@pytest.mark.parametrize("change", [
    "base = other.Root", "factory = other.FileField", "factory = models.CharField",
    "base._meta.get_field = custom", "factory.__new__ = custom",
])
def test_selector_requires_live_imports_at_class_creation(tmp_path, change):
    result = _analyze(tmp_path, f"""
        from django.db import models
        import other
        base = models.Model
        factory = models.FileField
        def run():
            class Document(base):
                file = factory()
            field = Document._meta.get_field("file")
            field.get_filename("x")
        {change}
        run()
    """, [FILE_LOOKUP])
    call = next(c for c in result.all_api_calls if c.func_name == "field.get_filename")
    assert call.resolved_func != FILE_FIELD + ".get_filename"


def test_later_rebinding_does_not_discard_verified_selection(tmp_path):
    result = _analyze(tmp_path, """
        from django.db import models
        import other
        def run():
            class Document(models.Model):
                file = models.FileField()
            value = Document._meta.get_field("file")
            value.get_filename("x")
        run()
        models = other
    """, [FILE_LOOKUP])
    call = next(c for c in result.all_api_calls if c.func_name == "value.get_filename")
    assert call.resolved_func == FILE_FIELD + ".get_filename"
    ref = next(r for r in result.all_symbol_provenance if r.symbol == "value")
    assert ref.top_library == "django"


def test_cached_selector_rechecks_local_base_module(tmp_path):
    consumer = tmp_path / "example.py"
    consumer.write_text(dedent("""
        from django.db.models.base import Model
        from django.db import models
        class Doc(Model):
            file = models.FileField()
        selected = Doc._meta.get_field("file")
        selected.open()
    """), encoding="utf-8")
    contract = MemberLookup(BASE_LOOKUP, FILE_FIELD, "field_name", "name")
    with member_lookups([contract]):
        analyzer = ProjectAnalyzer(str(tmp_path), reuse_source_facts=True)
    before = analyzer.analyze()
    calls = {c.func_name: c for c in before.all_api_calls}
    assert calls["selected.open"].top_library == "django"
    cached = analyzer._source_fact_cache[str(consumer)]
    local = tmp_path / "django/db/models/base.py"
    local.parent.mkdir(parents=True)
    local.write_text("class Model: pass\n", encoding="utf-8")
    after = analyzer.analyze()
    assert analyzer._source_fact_cache[str(consumer)] is cached
    calls = {c.func_name: c for c in after.all_api_calls}
    selected = next(ref for ref in after.all_symbol_provenance if ref.symbol == "selected")
    for item in (calls["Doc._meta.get_field"], calls["selected.open"], selected):
        assert item.top_library != "django"
        assert "django" not in item.alternatives
