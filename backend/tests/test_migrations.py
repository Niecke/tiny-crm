"""The shape of the Alembic history in alembic/versions/.

Two pull requests planned from the same head can each add a revision that is
fine alone and only collide once both are merged: #448 was two files sharing
the id y5z6a7b8c9d0. These tests need no database.
"""

import ast
from collections import defaultdict
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory

BACKEND = Path(__file__).resolve().parent.parent
REVISIONS = BACKEND / "alembic" / "versions"


def _declared() -> dict[str, dict[str, object]]:
    """`revision` and `down_revision` of each revision file, by file name.

    Read from the source, not imported: a revision module only works inside a
    running migration, and Alembic's own map keeps only one file per id, so it
    cannot show a duplicate.
    """
    declared: dict[str, dict[str, object]] = {}
    for path in sorted(REVISIONS.glob("*.py")):
        values: dict[str, object] = {}
        for node in ast.parse(path.read_text(encoding="utf-8")).body:
            if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                name, value = node.target.id, node.value
            elif (
                isinstance(node, ast.Assign)
                and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
            ):
                name, value = node.targets[0].id, node.value
            else:
                continue
            if name in ("revision", "down_revision") and value is not None:
                values[name] = ast.literal_eval(value)
        declared[path.name] = values
    return declared


def _down_revisions(value: object) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    assert isinstance(value, tuple | list), f"unexpected down_revision {value!r}"
    return [str(item) for item in value]


def test_every_file_declares_a_revision() -> None:
    missing = [
        name for name, values in _declared().items() if not isinstance(values.get("revision"), str)
    ]
    assert missing == [], "revision files without a `revision` string"


def test_revision_ids_are_unique() -> None:
    """Two revision files declare the same id.

    Give the newer one a new id, rename its file and chain it after the other
    branch's head — the fix for #448 re-id'd the Google sync revision to
    b8c9d0e1f2a3 and put it after a7b8c9d0e1f2.
    """
    files_by_id: defaultdict[str, list[str]] = defaultdict(list)
    for name, values in _declared().items():
        files_by_id[str(values.get("revision"))].append(name)
    shared = {revision: files for revision, files in files_by_id.items() if len(files) > 1}

    assert shared == {}, "revision ids declared by more than one file"


def test_every_down_revision_exists() -> None:
    declared = _declared()
    ids = {str(values.get("revision")) for values in declared.values()}
    dangling = {
        name: down
        for name, values in declared.items()
        for down in _down_revisions(values.get("down_revision"))
        if down not in ids
    }

    assert dangling == {}, "down_revision names a revision no file declares"


def test_file_name_starts_with_its_revision() -> None:
    mismatched = [
        name
        for name, values in _declared().items()
        if not name.startswith(f"{values.get('revision')}_")
    ]

    assert mismatched == [], "file names that do not start with their revision id"


def test_one_head() -> None:
    """The history has more than one head, so `alembic upgrade head` fails.

    Two branches were merged that each added a revision after the same parent.
    Rechain the newer one after the other's head, as the fix for #448 did with
    the Google sync revision.
    """
    script = ScriptDirectory.from_config(Config(str(BACKEND / "alembic.ini")))

    assert len(script.get_heads()) == 1, f"heads: {script.get_heads()}"
