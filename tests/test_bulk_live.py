"""真实 uvicorn 下的大批试算并发回归。

覆盖需求：
* 大批试算进行中仍可换报（重算不占 DB 连接/事务）；
* 换报后的下一笔小批试算立即使用新版，无需等旧批结束；
* 旧批按实际版号保存，换报后确认旧批仍按原规则拒绝；
* 旧批与小批各自锁定自己读取时刻的已提交快照。
"""
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

W, L, U = "water", "land", "unknown"


def _free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_ready(port, proc):
    deadline = time.time() + 20
    while time.time() < deadline:
        if proc.poll() is not None:
            raise AssertionError(f"uvicorn 提前退出: {proc.stdout.read()[-2000:]}")
        try:
            with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/health", timeout=1
            ) as r:
                if r.status == 200:
                    return
        except (urllib.error.URLError, ConnectionError):
            time.sleep(0.2)
    raise AssertionError("uvicorn 健康检查超时")


def _call(port, method, path, body=None, timeout=60):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}", data=data, method=method
    )
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        raw = e.read().decode()
        try:
            return e.code, json.loads(raw)
        except json.JSONDecodeError:
            return e.code, {"raw_body": raw}


def test_bulk_trial_runs_while_maps_are_replaced():
    tmp = tempfile.mkdtemp(prefix="marine-bulk-live-")
    db_path = os.path.join(tmp, "bulk.db")
    port = _free_port()
    env = dict(os.environ)
    env["MARINE_DB_PATH"] = db_path
    extra = os.environ.get("PYTHONPATH", "")
    env["PYTHONPATH"] = "/workspace" + (os.pathsep + extra if extra else "")

    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app",
         "--host", "127.0.0.1", "--port", str(port)],
        cwd="/workspace", env=env,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )
    try:
        _wait_ready(port, proc)

        width = height = 128
        n = width * height
        base_v1 = [W] * n
        target_v1 = [L] * n
        s, _ = _call(port, "POST", "/maps", {
            "kind": "base", "width": width, "height": height, "cells": base_v1,
        })
        assert s == 201
        s, _ = _call(port, "POST", "/maps", {
            "kind": "target", "width": width, "height": height,
            "cells": target_v1,
        })
        assert s == 201

        # 12 万个近偏移：在 128x128 图上重算约数秒，制造稳定的并发窗口；
        # 另掺入少量 ±10^6 远偏移验证跨度无关的处理路径。
        offsets = [
            {"dx": (i % 401) - 200, "dy": (i % 397) - 198}
            for i in range(119_990)
        ]
        offsets += [
            {"dx": 1_000_000 + i, "dy": -1_000_000 - i} for i in range(10)
        ]

        big_result = {}

        def run_big():
            big_result["status"], big_result["body"] = _call(
                port, "POST", "/trials", {"offsets": offsets}, timeout=120
            )
            big_result["finished_at"] = time.monotonic()

        t0 = time.monotonic()
        worker = threading.Thread(target=run_big)
        worker.start()

        # 轮询等待大批请求进入处理中（线程已启动且尚未结束）
        deadline = time.time() + 5
        while time.time() < deadline and not worker.is_alive():
            time.sleep(0.01)
        assert worker.is_alive(), "大批试算未启动"
        # 留一点时间让请求体解析完成、进入重算
        time.sleep(0.2)
        big_started = worker.is_alive()
        assert big_started, "大批试算过早结束，无法验证并发换报窗口"

        # 大批进行中换报基准图 v2（全陆）
        replace_at = time.monotonic()
        s, base2 = _call(port, "POST", "/maps",
                         {"kind": "base", "width": width, "height": height,
                          "cells": [L] * n})
        assert s == 201 and base2["version"] == 2

        # 换报后的小批试算立即用新版（base v2 / target v1），不等旧批
        s, small = _call(port, "POST", "/trials",
                         {"offsets": [{"dx": 0, "dy": 0}]})
        assert s == 201, small
        assert small["base_version"] == 2
        assert small["target_version"] == 1
        small_finished_at = time.monotonic()

        worker.join(timeout=120)
        assert not worker.is_alive(), "大批试算超时未结束"
        assert big_result["status"] == 201, big_result
        big = big_result["body"]

        # 时序断言：换报与小批都发生在大批进行期间
        assert t0 < replace_at < big_result["finished_at"]
        assert small_finished_at < big_result["finished_at"]

        # 旧批锁定快照 base v1 / target v1，并按实际版号保存
        assert big["base_version"] == 1
        assert big["target_version"] == 1
        # 远偏移完全不重叠 -> 10 个远偏移必须全部存活（无冲突可报）；
        # 近偏移的冲突与否由试算规则决定，这里只校验去重后的总数守恒。
        remaining_set = {
            (o["dx"], o["dy"]) for o in big["remaining_offsets"]
        }
        excluded_set = {
            (o["dx"], o["dy"]) for o in big["excluded_offsets"]
        }
        for i in range(10):
            assert (1_000_000 + i, -1_000_000 - i) in remaining_set
        assert len(remaining_set) + len(excluded_set) == 120_000
        # 被排除偏移的冲突格数必须为正数
        assert all(o["conflict_count"] > 0 for o in big["excluded_offsets"])

        got_status, got = _call(port, "GET", f"/trials/{big['trial_id']}")
        assert got_status == 200
        assert got["base_version"] == 1 and got["target_version"] == 1

        # 换报后确认旧批：基准图版本不一致 -> 409
        s, err = _call(port, "POST", f"/trials/{big['trial_id']}/confirm")
        assert s == 409
        assert "基准图已换报" in err["detail"]

        # 小批（base v2 全 L、target v1 全 L、偏移 (0,0)）无冲突，可确认入仓
        s, archived = _call(port, "POST", f"/trials/{small['trial_id']}/confirm")
        assert s == 200, archived
        assert archived["base_version"] == 2
        s, latest = _call(port, "GET", "/archives/latest")
        assert s == 200 and latest["trial_id"] == small["trial_id"]
    finally:
        proc.terminate()
        try:
            proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
