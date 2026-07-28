from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

import pytest


PORTAL_DIR = Path(__file__).resolve().parents[1]
if str(PORTAL_DIR) not in sys.path:
    sys.path.insert(0, str(PORTAL_DIR))


@pytest.fixture
def workspace_db_path():
    temp_root = Path(__file__).resolve().parent / ".test-tmp"
    temp_root.mkdir(exist_ok=True)
    case_dir = Path(tempfile.mkdtemp(prefix="outreach-", dir=temp_root))
    try:
        yield case_dir / "outreach.sqlite3"
    finally:
        shutil.rmtree(case_dir, ignore_errors=True)
        try:
            temp_root.rmdir()
        except OSError:
            pass


@pytest.fixture
def store(workspace_db_path):
    from outreach_store import OutreachStore, init_outreach_db

    init_outreach_db(workspace_db_path)
    return OutreachStore(workspace_db_path)
