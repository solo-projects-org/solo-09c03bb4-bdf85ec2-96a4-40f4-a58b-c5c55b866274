"""新旧试算算法等价性与耗时对照脚本（纯标准库）。

* reference_run_trial：改造前“按每个偏移逐格扫描”的原算法（逐字保留语义）；
* run_trial：当前成组位运算引擎。

脚本对多组随机场景（含上万偏移与 ±10^7 远偏移）逐字段核对两算法结果完全
一致，并对照耗时。建议用隔离模式运行：

    python -I scripts/benchmark_trial.py
"""
from __future__ import annotations

import os
import random
import sys
import time

# 允许 python -I（隔离模式）下从仓库根目录导入 app 包
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.service import Grid, run_trial  # noqa: E402

W, L, U = "water", "land", "unknown"
KNOWN = (W, L)


def reference_run_trial(base: Grid, target: Grid, offsets):
    """改造前的逐格标量实现（原 service.py 逻辑，仅用于对照）。"""
    seen = set()
    unique = []
    for off in offsets:
        if off not in seen:
            seen.add(off)
            unique.append(off)

    def value_at(g, x, y):
        if 0 <= x < g.width and 0 <= y < g.height:
            return g.cells[y * g.width + x]
        return None

    remaining, excluded = [], []
    for dx, dy in unique:
        conflicts = 0
        for y in range(base.height):
            for x in range(base.width):
                b = value_at(base, x, y)
                if b not in KNOWN:
                    continue
                t = value_at(target, x - dx, y - dy)
                if t in KNOWN and t != b:
                    conflicts += 1
        if conflicts == 0:
            remaining.append((dx, dy))
        else:
            excluded.append((dx, dy, conflicts))

    filled = list(base.cells)
    filled_count = 0
    for y in range(base.height):
        for x in range(base.width):
            idx = y * base.width + x
            if filled[idx] in KNOWN or not remaining:
                continue
            agreed = None
            unanimous = True
            for dx, dy in remaining:
                t = value_at(target, x - dx, y - dy)
                if t not in KNOWN:
                    unanimous = False
                    break
                if agreed is None:
                    agreed = t
                elif t != agreed:
                    unanimous = False
                    break
            if unanimous and agreed in KNOWN:
                filled[idx] = agreed
                filled_count += 1

    return remaining, excluded, tuple(filled), filled_count


def make_grid(rng, width, height):
    return Grid(
        width, height,
        tuple(rng.choice((W, L, U, U)) for _ in range(width * height)),
    )


def assert_equivalent(base, target, offsets, label):
    rem_ref, exc_ref, cells_ref, cnt_ref = reference_run_trial(base, target, offsets)
    res = run_trial(base, target, offsets)
    assert list(res.remaining) == rem_ref, f"{label}: remaining 不一致"
    assert list(res.excluded) == exc_ref, f"{label}: excluded 不一致"
    assert res.filled_cells == cells_ref, f"{label}: filled_cells 不一致"
    assert res.filled_count == cnt_ref, f"{label}: filled_count 不一致"
    return len(rem_ref), len(exc_ref), cnt_ref


def timed(fn, *args):
    start = time.perf_counter()
    result = fn(*args)
    return result, time.perf_counter() - start


def main() -> int:
    rng = random.Random(20261205)

    # 1) 小规模随机场景：原算法也很快，做全量逐字段等价核对
    print("== 等价性核对（随机小场景，含重复/远偏移/不同尺寸） ==")
    for case in range(20):
        bw, bh = rng.randint(1, 18), rng.randint(1, 18)
        tw, th = rng.randint(1, 18), rng.randint(1, 18)
        base = make_grid(rng, bw, bh)
        target = make_grid(rng, tw, th)
        offsets = [
            (rng.randint(-50, 50), rng.randint(-50, 50))
            for _ in range(rng.randint(0, 60))
        ]
        if offsets:
            offsets.append(offsets[0])
        assert_equivalent(base, target, offsets, f"random-{case}")
    print("  20 组随机场景全部一致 ✓")

    # 2) 演示场景（与 tests/test_service.py 手工场景同源）
    base = Grid(4, 4, tuple([
        W, L, U, L, W, L, U, L, U, U, L, L, U, U, U, L,
    ]))
    target = Grid(4, 4, tuple([
        U, U, U, U, W, U, U, U, W, U, L, U, W, W, U, U,
    ]))
    rem, exc, cnt = assert_equivalent(base, target, [(0, 0), (0, 1), (1, 0)], "demo")
    print(f"  演示场景一致 ✓（入选 {rem} / 排除 {exc} / 补齐 {cnt} 格）")

    # 3) 大批场景耗时对照
    print("\n== 耗时对照（64x64 图，上万偏移） ==")
    base = make_grid(rng, 64, 64)
    target = make_grid(rng, 64, 64)
    scenarios = {
        "1 万近偏移": [
            (rng.randint(-80, 80), rng.randint(-80, 80)) for _ in range(10_000)
        ],
        "1 万远偏移(±10^7)": [
            (rng.randint(-10_000_000, 10_000_000),
             rng.randint(-10_000_000, 10_000_000))
            for _ in range(10_000)
        ],
    }
    for label, offsets in scenarios.items():
        (ref_out, ref_dt) = timed(reference_run_trial, base, target, offsets)
        (new_res, new_dt) = timed(run_trial, base, target, offsets)
        rem_ref, exc_ref, cells_ref, cnt_ref = ref_out
        assert list(new_res.remaining) == rem_ref
        assert list(new_res.excluded) == exc_ref
        assert new_res.filled_cells == cells_ref
        assert new_res.filled_count == cnt_ref
        speedup = ref_dt / new_dt if new_dt > 0 else float("inf")
        print(f"  {label:>18}：原算法 {ref_dt:8.3f}s | 新引擎 {new_dt:6.3f}s"
              f" | 提速 {speedup:6.1f}x | 结果一致 ✓")

    print("\n全部对照通过：成组引擎与原逐格算法结果完全一致。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
