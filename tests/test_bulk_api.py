"""POST /trials 的大批请求、保存失败回滚与同快照取图测试。"""
import random
import sqlite3

import app.main as main_mod
from app import database as db_module

W, L, U = "water", "land", "unknown"


def _post_map(client, kind, cells, width, height):
    return client.post("/maps", json={
        "kind": kind, "width": width, "height": height, "cells": cells,
    })


def test_bulk_trial_with_far_offsets_api(client, monkeypatch):
    rng = random.Random(4242)
    width = height = 48
    n = width * height
    base = [rng.choice((W, L, U, U)) for _ in range(n)]
    target = [rng.choice((W, L, U, U)) for _ in range(n)]
    assert _post_map(client, "base", base, width, height).status_code == 201
    assert _post_map(client, "target", target, width, height).status_code == 201

    # 上万个候选，含 ±10^7 级远偏移与重复项
    offsets = [
        {"dx": rng.randint(-10_000_000, 10_000_000),
         "dy": rng.randint(-10_000_000, 10_000_000)}
        for _ in range(12_000)
    ]
    offsets.append(dict(offsets[0]))  # 重复，应按首次出现去重
    r = client.post("/trials", json={"offsets": offsets})
    assert r.status_code == 201, r.text
    body = r.json()

    # 与纯函数引擎逐字段一致
    from app.service import Grid, run_trial
    expected = run_trial(
        Grid(width, height, tuple(base)),
        Grid(width, height, tuple(target)),
        [(o["dx"], o["dy"]) for o in offsets],
    )
    rem_got = [(o["dx"], o["dy"]) for o in body["remaining_offsets"]]
    assert rem_got == list(expected.remaining)
    assert [
        (o["dx"], o["dy"], o["conflict_count"]) for o in body["excluded_offsets"]
    ] == list(expected.excluded)
    assert body["filled_cells"] == list(expected.filled_cells)
    assert body["filled_count"] == expected.filled_count
    # 回包结构沿用原契约
    assert set(body) == {
        "trial_id", "base_version", "target_version", "remaining_offsets",
        "excluded_offsets", "width", "height", "filled_cells", "filled_count",
    }
    # 记录可查且内容一致
    got = client.get(f"/trials/{body['trial_id']}").json()
    assert got["excluded_offsets"] == body["excluded_offsets"]
    assert got["filled_cells"] == body["filled_cells"]


def test_save_failure_leaves_no_trial_record(client, monkeypatch):
    _post_map(client, "base", [W, U, L, U], 2, 2)
    _post_map(client, "target", [W, L, U, U], 2, 2)
    db_path = db_module._DB_PATH_OVERRIDE

    def boom(*args, **kwargs):
        raise sqlite3.OperationalError("simulated disk I/O error")

    monkeypatch.setattr(main_mod.db, "insert_trial", boom)
    r = client.post("/trials", json={"offsets": [{"dx": 0, "dy": 0}]})
    assert r.status_code == 500

    # 直接连库核对：失败的试算没有留下任何记录
    with sqlite3.connect(db_path) as conn:
        count = conn.execute("SELECT COUNT(*) FROM trials").fetchone()[0]
    assert count == 0


def test_trial_reads_both_maps_from_one_committed_snapshot(client, monkeypatch):
    _post_map(client, "base", [W] * 4, 2, 2)
    _post_map(client, "target", [L] * 4, 2, 2)
    db_path = db_module._DB_PATH_OVERRIDE

    real_get_current = db_module.get_current_map
    calls = []

    def spy_get_current(conn, kind):
        calls.append(kind)
        return real_get_current(conn, kind)

    # 在快照读取两图之间插入一次换报：由于两图在同一短事务内读取，
    # 本次试算仍应基于换报前的版本 1/1。
    def during_read(conn, kind):
        result = spy_get_current(conn, kind)
        if kind == "base":
            with db_module.get_conn(db_path) as other:
                db_module.insert_map(other, "base", 2, 2, [L] * 4)
                db_module.commit_request(other)
        return result

    monkeypatch.setattr(main_mod.db, "get_current_map", during_read)
    r = client.post("/trials", json={"offsets": [{"dx": 0, "dy": 0}]})
    assert r.status_code == 201, r.text
    body = r.json()
    assert calls == ["base", "target"]
    # 试算锁定的是快照内的 base v1 / target v1，而不是换报后的 v2
    assert body["base_version"] == 1
    assert body["target_version"] == 1
    # 换报确实已经发生
    assert client.get("/maps/base/current").json()["version"] == 2
