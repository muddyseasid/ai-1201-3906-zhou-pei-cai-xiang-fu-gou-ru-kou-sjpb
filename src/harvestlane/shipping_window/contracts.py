"""实际发货窗裁决。

续箱候选的组件都带保质期区间。裁决不再只看截单时刻 ``request.at``，
而是把组件区间放到“实际发货窗”上逐项覆盖：只有在最终选定的发货槽位
窗口内全程有效的组件，才允许进入最终候选。

带起送日（``facets.delivery_from``）时，配送日历给出有序的可发日。
首个可发日的窗口盖不住某个组件时，规划器会继续裁决后一个可发日，
选中第一个所有组件都能覆盖的槽位并记录顺延痕迹；所有槽位都不可行时
整箱排除，而不是把过期组件带进结果。
"""

from dataclasses import dataclass
from datetime import date
from typing import Sequence

from ..box_composition.contracts import Window


def window_pair(window):
    """返回 (start, end)，兼容 Window 与 (start, end) 元组。"""
    if hasattr(window, 'start'):
        return window.start, window.end
    return window[0], window[1]


def wire_value(value):
    """日期端点在证据/响应中序列化为 ISO 字符串，整数时钟原样输出。"""
    return value.isoformat() if isinstance(value, date) else value


# 裁决原因码。沿用 box_composition 的词汇，便于 filtered 计数与运营排查。
COMPONENT_EXPIRED = 'COMPONENT_EXPIRED'
COMPONENT_NOT_EFFECTIVE = 'COMPONENT_NOT_EFFECTIVE'
SHIP_WINDOW_UNAVAILABLE = 'SHIP_WINDOW_UNAVAILABLE'


@dataclass(frozen=True)
class ShelfSpan:
    """单个组件的保质期区间，整数时钟或 ISO 日期二选一。"""

    kind: str
    quantity: int
    start: int | date
    end: int | date

    @property
    def is_calendar(self) -> bool:
        return isinstance(self.start, date)


@dataclass(frozen=True)
class SlotVerdict:
    """一个候选发货槽位（某个可发日对应的发货窗）的裁决结果。"""

    index: int
    window: object
    day: str | None = None
    ok: bool = False
    reason: str = ''
    failing_kind: str = ''

    def as_dict(self) -> dict:
        start, end = window_pair(self.window)
        return {
            'index': self.index,
            'day': self.day,
            'window': [wire_value(start), wire_value(end)],
            'ok': self.ok,
            'reason': self.reason,
            'failing_kind': self.failing_kind,
        }


@dataclass(frozen=True)
class ShipmentPlan:
    """一箱在本次请求下的发货窗/顺延规划。"""

    days: tuple[str, ...]
    slots: tuple[SlotVerdict, ...]
    chosen: int | None
    reason: str = ''
    system: str = 'clock'

    @property
    def postponed(self) -> bool:
        return self.chosen is not None and self.chosen > 0

    @property
    def chosen_slot(self) -> SlotVerdict | None:
        return self.slots[self.chosen] if self.chosen is not None and self.chosen < len(self.slots) else None

    @property
    def chosen_day(self) -> str | None:
        slot = self.chosen_slot
        return slot.day if slot is not None else None

    @property
    def chosen_window(self) -> Window | None:
        slot = self.chosen_slot
        return slot.window if slot is not None else None

    @property
    def chosen_offset_days(self) -> int:
        if not self.days or self.chosen is None or self.chosen >= len(self.days):
            return 0
        try:
            first = date.fromisoformat(self.days[0])
            chosen = date.fromisoformat(self.days[self.chosen])
        except ValueError:
            return 0
        return (chosen - first).days

    def evidence(self) -> dict:
        """输出到候选 evidence / 响应摘要的纯 JSON 结构。"""
        window = self.chosen_window
        if window is None:
            serialized_window = None
        else:
            start, end = window_pair(window)
            serialized_window = [wire_value(start), wire_value(end)]
        return {
            'active': True,
            'system': self.system,
            'ship_days': list(self.days),
            'slot': self.chosen,
            'chosen_day': self.chosen_day,
            'postponed': self.postponed,
            'chosen_offset_days': self.chosen_offset_days,
            'window': serialized_window,
            'reason': self.reason,
            'slots': [slot.as_dict() for slot in self.slots],
        }


def mismatch_reason(span: ShelfSpan, window_start, window_end) -> str | None:
    """组件区间未能覆盖发货窗时返回原因；完全覆盖返回 None。

    区间均为左闭右开：组件在 ``[start, end)`` 内有效，发货窗也是
    ``[w_start, w_end)``。全程覆盖要求 ``span.start <= w_start`` 且
    ``w_end <= span.end``，端点相等按有效处理。
    """
    if span.start <= window_start and window_end <= span.end:
        return None
    if span.end <= window_start:
        return COMPONENT_EXPIRED
    if span.start >= window_end:
        return COMPONENT_NOT_EFFECTIVE
    if span.end < window_end:
        return COMPONENT_EXPIRED
    return COMPONENT_NOT_EFFECTIVE


def choose_slot(
    spans: Sequence[ShelfSpan],
    windows: Sequence,
    days: Sequence[str] = (),
    system: str = 'clock',
) -> ShipmentPlan:
    """按顺序裁决候选发货窗，选择第一个所有组件都覆盖的槽位。

    ``windows`` 与 ``spans`` 必须使用同一时间体系（整数 ``Window`` 或
    日期窗）。没有任何槽位可行时 ``chosen=None``，``reason`` 取首个槽位
    的拦截原因（即死守首个可发日时暴露的约束）。
    """
    verdicts: list[SlotVerdict] = []
    first_reason = ''
    for index, window in enumerate(windows):
        day = days[index] if index < len(days) else None
        ws, we = window_pair(window)
        bad: ShelfSpan | None = None
        reason = ''
        for span in spans:
            verdict_reason = mismatch_reason(span, ws, we)
            if verdict_reason is not None:
                bad = span
                reason = verdict_reason
                break
        if bad is None:
            verdicts.append(SlotVerdict(index, window, day, True, '', ''))
        else:
            if not first_reason:
                first_reason = reason
            verdicts.append(SlotVerdict(index, window, day, False, reason, bad.kind))
    chosen = next((v.index for v in verdicts if v.ok), None)
    return ShipmentPlan(tuple(days), tuple(verdicts), chosen,
                        '' if chosen is not None else first_reason or SHIP_WINDOW_UNAVAILABLE,
                        system)
