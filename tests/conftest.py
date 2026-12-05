"""pytest 公共夹具：每个测试用独立临时 SQLite 库。"""
import itertools
import os
import tempfile

import pytest

# 在导入 app 之前指定独立数据库路径
_TMP = tempfile.mkdtemp(prefix="marine-test-")
os.environ["MARINE_DB_PATH"] = os.path.join(_TMP, "test.db")
_SEQ = itertools.count()

from app.database import init_db  # noqa: E402
from app.main import app, conn_dep  # noqa: E402
from app.database import connection_scope  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402


@pytest.fixture()
def client():
    db_path = os.path.join(_TMP, f"t-{next(_SEQ)}.db")
    init_db(db_path)

    # post_trial 内部用独立短连接（db.get_conn），需要让它们同样指向本用例库
    from app import database as db_module
    db_module.set_db_path_override(db_path)

    def _override():
        with connection_scope(db_path) as conn:
            yield conn

    app.dependency_overrides[conn_dep] = _override
    try:
        with TestClient(app) as c:
            yield c
    finally:
        app.dependency_overrides.clear()
        db_module.set_db_path_override(None)
        try:
            os.remove(db_path)
        except OSError:
            pass


@pytest.fixture()
def db_path_factory():
    def _make():
        fd, path = tempfile.mkstemp(suffix=".db", dir=_TMP)
        os.close(fd)
        init_db(path)
        return path

    return _make
