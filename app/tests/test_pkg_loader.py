"""The safe YAML loader: restricted types, line marks and located schema errors."""

from __future__ import annotations

import pytest
from pydantic import BaseModel, ConfigDict

from galdr.pkg.loader import PackageError, load_yaml_file, load_yaml_text, validate_doc


def _issues(text: str) -> list:
    with pytest.raises(PackageError) as excinfo:
        load_yaml_text(text, "scenes/a.yaml")
    return excinfo.value.issues


@pytest.mark.parametrize("word", ["on", "off", "yes", "no", "y", "n", "On", "YES", "True", "FALSE"])
def test_yaml_1_1_boolean_words_stay_text(word):
    doc = load_yaml_text(f"value: {word}\n", "a.yaml")
    assert doc.data == {"value": word}


def test_only_true_and_false_are_booleans():
    doc = load_yaml_text("a: true\nb: false\nc: on\nd: no\n", "a.yaml")
    assert doc.data == {"a": True, "b": False, "c": "on", "d": "no"}
    assert doc.data["a"] is True and doc.data["b"] is False


def test_dates_times_and_octal_stay_as_written():
    doc = load_yaml_text("date: 2026-11-27\ntime: 1:20\nzero: 010\nver: 0.1.0\n", "a.yaml")
    assert doc.data == {"date": "2026-11-27", "time": "1:20", "zero": 10, "ver": "0.1.0"}


def test_numbers_null_and_block_text():
    doc = load_yaml_text(
        "i: -3\nf: 1.05\ne: 1e3\nn: ~\nm:\nq: '7'\nt: |\n  Rad ett.\n  Rad två.\n", "a.yaml"
    )
    assert doc.data == {
        "i": -3, "f": 1.05, "e": 1000.0, "n": None, "m": None, "q": "7",
        "t": "Rad ett.\nRad två.\n",
    }


def test_not_a_number_and_infinity_stay_text():
    assert load_yaml_text("a: .nan\nb: .inf\n", "a.yaml").data == {"a": ".nan", "b": ".inf"}


def test_whole_number_keys_are_kept_for_number_tables():
    assert load_yaml_text("numbers: {1: ett, 2: två}\n", "a.yaml").data == {
        "numbers": {1: "ett", 2: "två"}
    }


def test_every_key_and_item_has_its_line():
    text = "# comment\nid: a\nactions:\n  - id: b\n    label: B\n  - id: c\n"
    doc = load_yaml_text(text, "a.yaml")
    assert doc.lines[("id",)] == 2
    assert doc.lines[("actions", 0)] == 4
    assert doc.lines[("actions", 0, "label")] == 5
    assert doc.lines[("actions", 1, "id")] == 6
    assert doc.line_of(("actions", 1, "missing", 3)) == 6


def test_a_duplicate_key_stops_with_both_lines():
    [issue] = _issues("id: a\ntitle: A\nid: b\n")
    assert issue.file == "scenes/a.yaml"
    assert issue.line == 3
    assert "'id' appears twice; first on line 1" in issue.message


def test_an_alias_stops_the_load():
    [issue] = _issues("a: [1, 2]\nb: *x\n")
    assert (issue.code, issue.line) == ("err.yaml_value", 2)
    assert "aliases" in issue.message


@pytest.mark.parametrize(
    ("text", "line"),
    [("a: 1\nb: &x 2\n", 2), ("a: &x [1, 2]\nb: *x\n", 1), ("&k a: 1\n", 1), ("- &x {a: 1}\n", 1)],
)
def test_an_anchor_alone_stops_the_load(text, line):
    [issue] = _issues(text)
    assert (issue.code, issue.line) == ("err.yaml_value", line)
    assert "anchors" in issue.message


@pytest.mark.parametrize(
    "text",
    ["a: !!binary aGk=\n", "a: !!timestamp 2026-11-27\n", "a: !!set {x}\n", "a: !custom x\n"],
)
def test_other_tags_stop_the_load(text):
    [issue] = _issues(text)
    assert issue.code == "err.yaml_value"
    assert issue.line == 1


def test_a_boolean_key_is_refused_with_a_hint():
    [issue] = _issues("narrator:\n  true: Det syns.\n")
    assert issue.line == 2
    assert "in quotes" in issue.message


def test_a_syntax_error_has_its_line():
    [issue] = _issues("a: 1\nb: [1, 2\n")
    assert issue.code == "err.yaml_syntax"
    assert issue.line is not None


def test_two_documents_stop_the_load():
    [issue] = _issues("a: 1\n---\nb: 2\n")
    assert "single document" in issue.message


def test_an_empty_file_loads_as_null():
    assert load_yaml_text("# only a comment\n", "a.yaml").data is None


def test_a_file_that_is_not_utf8_is_refused(tmp_path):
    path = tmp_path / "a.yaml"
    path.write_bytes("titel: Fyrstationen är mörk\n".encode("latin-1"))
    with pytest.raises(PackageError) as excinfo:
        load_yaml_file(path, "a.yaml")
    assert excinfo.value.issues[0].code == "err.encoding"


class _Inner(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    label: str
    available_when: str | None = None


class _Outer(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: str
    actions: list[_Inner] = []


def test_an_unknown_field_names_file_line_and_suggestion():
    doc = load_yaml_text(
        "id: a\nactions:\n  - label: B\n    avaliable_when: flag.x\n", "scenes/kvall1/a.yaml"
    )
    with pytest.raises(PackageError) as excinfo:
        validate_doc(doc, _Outer)
    [issue] = excinfo.value.issues
    assert issue.code == "err.unknown_field"
    assert (issue.file, issue.line) == ("scenes/kvall1/a.yaml", 4)
    assert issue.suggestion == "available_when"
    assert issue.render() == (
        "scenes/kvall1/a.yaml:4: unknown field 'avaliable_when' at actions.0.avaliable_when."
        " Did you mean 'available_when'?"
    )


def test_a_missing_field_and_a_wrong_type_are_located():
    doc = load_yaml_text("id: 7\nactions:\n  - available_when: x\n", "a.yaml")
    with pytest.raises(PackageError) as excinfo:
        validate_doc(doc, _Outer)
    by_code = {issue.code: issue for issue in excinfo.value.issues}
    assert by_code["err.invalid"].line == 1
    assert by_code["err.missing_field"].line == 3
    assert "actions.0.label" in by_code["err.missing_field"].message
