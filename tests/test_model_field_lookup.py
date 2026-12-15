from pathlib import Path
from textwrap import dedent, indent

import pytest

from pcresolve import analyze_project
from pcresolve.ownership.analyzer import ProjectAnalyzer


FIXTURE = Path(__file__).parent / "fixtures" / "model_field_lookup"
GET_FIELD = "django.db.models.Model._meta.get_field"
FILE_FIELD = "django.db.models.FileField"


def _analyze(tmp_path, source):
    (tmp_path / "example.py").write_text(dedent(source), encoding="utf-8")
    return analyze_project(str(tmp_path))


def _calls(tmp_path, body, declaration="file = models.FileField()", extra=""):
    result = _analyze(tmp_path, (
        "from django.db import models\n"
        f"{extra}\n"
        "def run(name, flag):\n"
        "    class Document(models.Model):\n"
        + indent(dedent(declaration), "        ")
        + "\n"
        + indent(dedent(body), "    ")
        + "\n"
    ))
    return {call.func_name: call for call in result.all_api_calls}


def test_class_instance_chain_and_provenance():
    analyzer = ProjectAnalyzer(str(FIXTURE), reuse_source_facts=True)
    result = analyzer.analyze()
    calls = {call.func_name: call for call in result.all_api_calls}
    for name in ("Upload", "instance", "Book"):
        lookup = calls[name + "._meta.get_field"]
        assert (lookup.top_library, lookup.resolved_func) == ("django", GET_FIELD)
    # The external lookup's implementation is unavailable. A literal member
    # match supports a candidate without proving the returned object's class.
    for name in (
        "file_field.get_directory_name",
        "alias.get_filename",
        "title.clean",
        "Book._meta.get_field('title').to_python",
    ):
        call = calls[name]
        assert (call.top_library, call.alternatives) == ("unknown", ["django"])
        assert call.resolved_func == name
    refs = {ref.symbol: ref for ref in result.all_symbol_provenance if ref.scope_name == "example"}
    for symbol in ("file_field", "alias", "title"):
        assert (refs[symbol].top_library, refs[symbol].alternatives) == ("unknown", ["django"])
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
])
def test_opaque_lookup_does_not_infer_factory_specific_semantics(tmp_path, declaration):
    calls = _calls(tmp_path, """
        field = Document._meta.get_field("file")
        field.get_filename("x")
    """, declaration)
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
