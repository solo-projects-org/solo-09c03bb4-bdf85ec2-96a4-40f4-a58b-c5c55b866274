"""核心业务逻辑（纯函数，不依赖 Web/DB，便于单测）。

坐标约定
========
格点坐标 (x, y)，x 为列号（0..width-1），y 为行号（0..height-1），
cells 按行优先存储：cells[y * width + x]。

偏移 (dx, dy) 的含义：待校图整体平移 (dx, dy) 格后与基准图对齐，即
    基准图 (x, y)  对应  待校图 (x - dx, y - dy)
待校图越界位置按“未判”处理。

试算规则
========
1. 某偏移下，只要存在一个同位置双方均已判且取值不同（水陆冲突）的格，
   该偏移即被排除。
2. 保留基准图全部已判格；基准图未判格仅在“剩下的每一个偏移”下都得到
   同一个已判值时才补齐，否则保持未判。
3. 没有剩余偏移时，没有任何偏移可用于补齐，补齐图即基准图原样。

大批试算的成组算法
==================
朴素实现对每个偏移逐格扫描两张图，复杂度 O(偏移数 × 格数)，上万偏移时
很慢。这里把每张图编码成按行的水陆两张位掩码（Python 整数，第 x 位表示
第 x 列），整行整行地做位运算：

* 冲突统计：待校行掩码按 dx 整行平移后，与基准行掩码做按位与，
  ``bit_count()`` 一次数出整行的水陆冲突格；
* 一致补齐：对每个基准未判格，聚合全部存活偏移的“任一为水/陆”与
  “全部为水/陆”掩码，纯位运算判定一致表决，不再逐偏移逐格循环。

内存只与格数（行列掩码）和偏移条数（一个等长计数数组）有关，**与偏移
坐标的跨度无关**：所有结构都不以 dx/dy 为下标；对行列完全不重叠的偏移
直接跳过，不会构造跨度量级的大整数或数组（远偏移与近偏移同代价）。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple

from .models import KNOWN, UNKNOWN, WATER, LAND


@dataclass(frozen=True)
class Grid:
    width: int
    height: int
    cells: Tuple[str, ...]

    def get(self, x: int, y: int) -> Optional[str]:
        """返回格值；越界返回 None（按未判处理）。"""
        if 0 <= x < self.width and 0 <= y < self.height:
            return self.cells[y * self.width + x]
        return None


def target_value_at(
    base: Grid, target: Grid, x: int, y: int, dx: int, dy: int
) -> Optional[str]:
    """取偏移 (dx, dy) 下，基准格 (x, y) 对应的待校格值。越界 -> None。"""
    return target.get(x - dx, y - dy)


def offset_conflicts(base: Grid, target: Grid, dx: int, dy: int) -> int:
    """统计一个偏移下水陆冲突的已判格对数（单偏移标量实现，供小批量/核对）。"""
    count = 0
    for y in range(base.height):
        for x in range(base.width):
            b = base.get(x, y)
            if b not in KNOWN:
                continue
            t = target_value_at(base, target, x, y, dx, dy)
            if t in KNOWN and t != b:
                count += 1
    return count


@dataclass(frozen=True)
class _BitGrid:
    """按行存储的位掩码图：water[y]/land[y] 的第 x 位为 1 表示该格为水/陆。"""

    width: int
    height: int
    water: Tuple[int, ...]
    land: Tuple[int, ...]

    @classmethod
    def from_grid(cls, grid: Grid) -> "_BitGrid":
        water_rows: List[int] = []
        land_rows: List[int] = []
        for y in range(grid.height):
            wmask = 0
            lmask = 0
            base = y * grid.width
            for x in range(grid.width):
                value = grid.cells[base + x]
                if value == WATER:
                    wmask |= 1 << x
                elif value == LAND:
                    lmask |= 1 << x
            water_rows.append(wmask)
            land_rows.append(lmask)
        return cls(grid.width, grid.height, tuple(water_rows), tuple(land_rows))


def _shift_row(mask: int, shift: int) -> int:
    """把待校行掩码整体平移 shift 列（待校列 tx -> 基准列 tx + shift）。

    右移自动丢弃落到基准负列（越界）的位；落到基准宽度之外的位在后续与
    基准掩码相交时自然被滤掉。
    """
    if shift >= 0:
        return mask << shift
    return mask >> -shift


def _conflict_counts(
    base: _BitGrid, target: _BitGrid, offsets: Sequence[Tuple[int, int]]
) -> List[int]:
    """成组统计每个偏移的水陆冲突格数，顺序与 offsets 一一对应。"""
    counts = [0] * len(offsets)
    bw, bh = base.width, base.height
    tw, th = target.width, target.height

    for i, (dx, dy) in enumerate(offsets):
        # 行重叠区间：基准行 y 与待校行 ty = y - dy 同时在界
        y_lo = max(0, dy)
        y_hi = min(bh, th + dy)
        if y_lo >= y_hi:
            continue  # 纵向完全不重叠：没有任何格可冲突，计数保持 0
        # 列重叠区间（基准坐标）：x 与 tx = x - dx 同时在界
        x_lo = max(0, dx)
        x_hi = min(bw, tw + dx)
        if x_lo >= x_hi:
            continue  # 横向完全不重叠：同上
        # 只保留重叠列上的待校位，避免无关高位参与运算
        overlap_mask = ((1 << (x_hi - x_lo)) - 1) << x_lo
        total = 0
        for y in range(y_lo, y_hi):
            ty = y - dy
            # 待校列 tx 对齐到基准列 x = tx + dx：整行掩码左移 dx
            t_water = _shift_row(target.water[ty], dx) & overlap_mask
            t_land = _shift_row(target.land[ty], dx) & overlap_mask
            total += (base.water[y] & t_land).bit_count()
            total += (base.land[y] & t_water).bit_count()
        counts[i] = total
    return counts


def _fill_unknowns(
    base: Grid,
    base_bits: _BitGrid,
    target_bits: _BitGrid,
    remaining: Sequence[Tuple[int, int]],
) -> Tuple[Tuple[str, ...], int]:
    """按规则 2/3 用存活偏移对基准未判格做一致补齐（成组位运算）。"""
    filled = list(base.cells)  # 基准已判格原样保留，下面只改未判格
    if not remaining:
        return tuple(filled), 0

    bw, bh = base_bits.width, base_bits.height
    th = target_bits.height
    full_row_mask = (1 << bw) - 1
    filled_count = 0

    for y in range(bh):
        unknown_row = (~(base_bits.water[y] | base_bits.land[y])) & full_row_mask
        if not unknown_row:
            continue  # 该行没有未判格

        any_water = 0
        any_land = 0
        all_water: Optional[int] = None
        all_land: Optional[int] = None
        for dx, dy in remaining:
            ty = y - dy
            if not (0 <= ty < th):
                # 该偏移在这一整行全部越界（按未判）：一致表决必然失败，
                # 把“全部”聚合永久清零即可，后续偏移仍照常累计“任一”。
                all_water = 0
                all_land = 0
                continue
            t_water = _shift_row(target_bits.water[ty], dx)
            t_land = _shift_row(target_bits.land[ty], dx)
            any_water |= t_water
            any_land |= t_land
            all_water = t_water if all_water is None else (all_water & t_water)
            all_land = t_land if all_land is None else (all_land & t_land)

        # 每个存活偏移都给同一种已判值，且没有任何偏移给对立值：
        #   补水 = 未判 ∧ 全部为水 ∧ 无一为陆
        #   补陆 = 未判 ∧ 全部为陆 ∧ 无一为水
        fill_water = unknown_row & (all_water or 0) & ~any_land
        fill_land = unknown_row & (all_land or 0) & ~any_water

        row_base = y * bw
        bits = fill_water
        while bits:
            bit = bits & -bits
            x = bit.bit_length() - 1
            filled[row_base + x] = WATER
            filled_count += 1
            bits -= bit
        bits = fill_land
        while bits:
            bit = bits & -bits
            x = bit.bit_length() - 1
            filled[row_base + x] = LAND
            filled_count += 1
            bits -= bit

    return tuple(filled), filled_count


@dataclass(frozen=True)
class TrialResult:
    remaining: Tuple[Tuple[int, int], ...]
    excluded: Tuple[Tuple[int, int, int], ...]  # (dx, dy, conflict_count)
    filled_cells: Tuple[str, ...]
    filled_count: int


def run_trial(
    base: Grid, target: Grid, offsets: Sequence[Tuple[int, int]]
) -> TrialResult:
    """对一组候选偏移执行试算。

    offsets 中的重复项按首次出现去重；保持输入顺序。
    """
    # 去重保序（API 层模型也会去重，这里保留防御性去重并维持契约）
    seen: set = set()
    unique_offsets: List[Tuple[int, int]] = []
    for off in offsets:
        if off not in seen:
            seen.add(off)
            unique_offsets.append(off)

    base_bits = _BitGrid.from_grid(base)
    target_bits = _BitGrid.from_grid(target)

    conflict_counts = _conflict_counts(base_bits, target_bits, unique_offsets)

    remaining: List[Tuple[int, int]] = []
    excluded: List[Tuple[int, int, int]] = []
    for (dx, dy), conflicts in zip(unique_offsets, conflict_counts):
        if conflicts == 0:
            remaining.append((dx, dy))
        else:
            excluded.append((dx, dy, conflicts))

    filled_cells, filled_count = _fill_unknowns(
        base, base_bits, target_bits, remaining
    )

    return TrialResult(
        remaining=tuple(remaining),
        excluded=tuple(excluded),
        filled_cells=filled_cells,
        filled_count=filled_count,
    )


__all__ = [
    "Grid",
    "TrialResult",
    "run_trial",
    "target_value_at",
    "offset_conflicts",
    "WATER",
    "LAND",
    "UNKNOWN",
]
