"""The browser build's unsaved-edits flag skips the POSTs that only compute.

`frontend/src/pyodide/unsaved.ts` lists them in `READ_ONLY`. These tests pin both halves
of that premise: the modules serving them never write, and the list names exactly their
POST routes, so a new compute route that is missing from it fails here.
"""

import inspect
import re
from pathlib import Path

from vuurtoren.api.imports import preview_actual, preview_sure

ROOT = Path(__file__).resolve().parents[1]
MODULES = [ROOT / "src/vuurtoren/api/compute.py", ROOT / "src/vuurtoren/api/reporting.py"]
# The read-only POSTs outside those modules, beside the import's apply, which writes.
PREVIEWS = {"import/actual/preview", "import/sure/preview"}


def test_compute_and_reporting_routes_never_write() -> None:
    """No session write in either module, so their POSTs cannot change what an export holds."""
    for module in MODULES:
        writes = re.findall(r"\.(?:commit|add|add_all|delete|merge|flush)\(", module.read_text())
        assert not writes, f"{module.name} writes to a session: {writes}"


def test_unsaved_read_only_list_matches_their_post_routes() -> None:
    """READ_ONLY names exactly the POST routes of the two modules, and the import previews."""
    routes = {
        path
        for module in MODULES
        for path in re.findall(r'@router\.post\(\s*"/api/([^"]+)"', module.read_text())
    }
    source = (ROOT / "frontend/src/pyodide/unsaved.ts").read_text()
    block = re.search(r"const READ_ONLY = new Set\(\[(.*?)\]\)", source, re.DOTALL)
    assert block, "READ_ONLY not found in unsaved.ts"
    assert set(re.findall(r'"([^"]+)"', block.group(1))) == routes | PREVIEWS


def test_the_import_previews_have_no_session() -> None:
    """Each preview gets the file and nothing it could write to."""
    for preview in (preview_actual, preview_sure):
        assert list(inspect.signature(preview).parameters) == ["body"]
