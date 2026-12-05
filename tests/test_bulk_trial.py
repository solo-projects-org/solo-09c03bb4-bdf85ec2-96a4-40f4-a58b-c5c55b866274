"""大批试算引擎测试：与原逐格算法等价、远偏移、跨度无关内存、去重。"""
import random
import tracemalloc

from app.models import LAND, UNKNOWN, WATER
from app.service import Grid, run_trial

W, L, U = WATER, LAND, UNKNOWN


def grid(width, height, cells):
    assert len(cells) == width * height
    return Grid(width, height, tuple(cells))


def reference_run_trial(base, target, offsets):
    """改造前的逐格标量实现（复制自原 service.py），作为对照基准。"""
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
                if b not in (W, L):
                    continue
                t = value_at(target, x - dx, y - dy)
                if t in (W, L) and t != b:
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
            if filled[idx] in (W, L) or not remaining:
                continue
            agreed = None
            unanimous = True
            for dx, dy in remaining:
                t = value_at(target, x - dx, y - dy)
                if t not in (W, L):
                    unanimous = False
                    break
                if agreed is None:
                    agreed = t
                elif t != agreed:
                    unanimous = False
                    break
            if unanimous and agreed in (W, L):
                filled[idx] = agreed
                filled_count += 1

    return remaining, excluded, tuple(filled), filled_count


def _assert_matches_reference(base, target, offsets):
    rem, exc, cells, cnt = reference_run_trial(base, target, offsets)
    res = run_trial(base, target, offsets)
    assert list(res.remaining) == rem
    assert list(res.excluded) == exc
    assert res.filled_cells == cells
    assert res.filled_count == cnt


def test_small_handcrafted_cases_match_reference():
    # 复刻原测试集里的关键场景
    base = grid(4, 4, [
        W, L, U, L,
        W, L, U, L,
        U, U, L, L,
        U, U, U, L,
    ])
    target = grid(4, 4, [
        U, U, U, U,
        W, U, U, U,
        W, U, L, U,
        W, W, U, U,
    ])
    _assert_matches_reference(base, target, [(0, 0), (0, 1), (1, 0)])
    _assert_matches_reference(base, target, [])
    _assert_matches_reference(base, target, [(1, 0)])
    # 非正方、尺寸不同
    b2 = grid(3, 2, [W, U, L, U, W, L])
    t2 = grid(2, 3, [U, W, W, U, L, L])
    _assert_matches_reference(b2, t2, [(0, 0), (-1, 2), (2, -1)])


def test_randomized_fuzz_matches_reference():
    rng = random.Random(20261205)
    values = (W, L, U)
    for case in range(40):
        bw = rng.randint(1, 20)
        bh = rng.randint(1, 20)
        tw = rng.randint(1, 20)
        th = rng.randint(1, 20)
        base = grid(bw, bh, [rng.choice(values) for _ in range(bw * bh)])
        target = grid(tw, th, [rng.choice(values) for _ in range(tw * th)])
        n = rng.randint(0, 40)
        # 偏移范围故意拉得很开，覆盖大量完全不重叠的远偏移
        offsets = [
            (rng.randint(-40, 40), rng.randint(-40, 40)) for _ in range(n)
        ]
        # 掺入重复项验证首次出现去重
        if offsets:
            offsets.append(offsets[0])
            offsets.append(offsets[-1])
        _assert_matches_reference(base, target, offsets)


def test_far_non_overlapping_offset_survives_and_blocks_filling():
    # 完全不重叠的远偏移：必须入选（无冲突），并阻止未判格补齐
    base = grid(2, 2, [W, U, U, L])
    # (0,0) 下与基准已判格不冲突；未判格 (1,0) 对应待校 L，本可在只有
    # 近偏移时补 L
    target = grid(2, 2, [W, L, U, L])
    far = (10_000, -10_000)
    res = run_trial(base, target, [far])
    assert res.remaining == (far,)
    assert res.excluded == ()
    assert res.filled_cells == tuple(base.cells)
    assert res.filled_count == 0

    # 近偏移单独试算：(1,0) 可补 L
    near_only = run_trial(base, target, [(0, 0)])
    assert near_only.remaining == ((0, 0),)
    assert near_only.filled_cells == (W, L, U, L)
    assert near_only.filled_count == 1

    # 与远偏移组合：远偏移在所有格都越界（未判），一致表决失败，一律不补
    res2 = run_trial(base, target, [(0, 0), far])
    assert set(res2.remaining) == {(0, 0), far}
    assert res2.filled_cells == tuple(base.cells)
    assert res2.filled_count == 0


def test_conflict_counts_exact_for_mixed_offsets():
    base = grid(3, 3, [
        W, W, U,
        L, U, W,
        U, L, L,
    ])
    target = grid(3, 3, [
        L, W, W,
        L, W, U,
        W, L, U,
    ])
    offsets = [(0, 0), (1, 1), (-2, -2), (50, 50), (0, 0)]
    rem, exc, _, _ = reference_run_trial(base, target, offsets)
    res = run_trial(base, target, offsets)
    assert list(res.remaining) == rem
    assert list(res.excluded) == exc
    # 重复偏移只出现一次
    all_offsets = [o[:2] for o in res.excluded] + list(res.remaining)
    assert len(all_offsets) == len(set(all_offsets))


def _random_grid(rng, width, height):
    values = (W, L, U, U)  # 未判多一些，便于触发补齐
    return grid(width, height, [rng.choice(values) for _ in range(width * height)])


def test_bulk_ten_thousand_offsets_matches_reference():
    rng = random.Random(777)
    base = _random_grid(rng, 64, 64)
    target = _random_grid(rng, 64, 64)
    offsets = [(rng.randint(-300, 300), rng.randint(-300, 300)) for _ in range(10_000)]
    _assert_matches_reference(base, target, offsets)


def test_memory_does_not_grow_with_offset_span():
    # 同样 1 万个偏移，一组偏移坐标贴近 0，一组拉到 ±10^7。
    # 引擎内部结构不以坐标为下标，两组峰值内存应基本相同（留 2 倍容差）。
    rng = random.Random(99)
    base = _random_grid(rng, 64, 64)
    target = _random_grid(rng, 64, 64)
    near = [(rng.randint(-64, 64), rng.randint(-64, 64)) for _ in range(10_000)]
    far = [
        (rng.randint(-10_000_000, 10_000_000),
         rng.randint(-10_000_000, 10_000_000))
        for _ in range(10_000)
    ]

    def peak(offsets):
        tracemalloc.start()
        run_trial(base, target, offsets)
        _, peak_bytes = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        return peak_bytes

    near_peak = peak(near)
    far_peak = peak(far)
    assert far_peak <= near_peak * 2, (near_peak, far_peak)
    # 结果也必须与逐格算法一致
    _assert_matches_reference(base, target, far)


def test_no_huge_integer_allocation_for_giant_shifts(monkeypatch):
    # 远偏移若直接做 mask << dx 会构造出跨度量级的大整数；
    # 成组引擎对完全不重叠的偏移只做区间判定，不应触发巨型移位。
    import app.service as svc

    real_shift = svc._shift_row
    huge_shift_calls = []

    def spy(mask, shift):
        if abs(shift) > 10_000:
            huge_shift_calls.append(shift)
        return real_shift(mask, shift)

    monkeypatch.setattr(svc, "_shift_row", spy)
    base = grid(4, 4, [W, U, L, U, U, W, L, U, L, U, U, W, W, L, U, U])
    target = grid(4, 4, [L, U, W, U, W, L, U, U, U, W, L, U, U, U, W, L])
    res = run_trial(base, target, [(1_000_000, 1_000_000), (-2_000_000, 5)])
    assert huge_shift_calls == []
    assert set(res.remaining) == {(1_000_000, 1_000_000), (-2_000_000, 5)}
