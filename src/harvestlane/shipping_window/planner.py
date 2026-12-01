"""发货窗规划：解析组件保质期、组装可发日槽位并裁决顺延。"""

from datetime import date
from typing import Mapping

from ..delivery_schedule.delivery_schedule_rules import (
    DeliveryCalendar,
    date_value,
    dispatch_days,
    scheduled_delivery,
)
from ..model import ContractError, identifier, integer, mapping, sequence
from ..box_composition.contracts import Window
from .contracts import ShelfSpan, ShipmentPlan, choose_slot


def parse_shelf_span(raw) -> ShelfSpan:
    """解析一个组件的保质期。

    支持两种时钟：

    - 整数秒区间 ``[start, end]``（与登记记录、请求 ``at`` 同一时钟）；
    - ISO 日期区间 ``["2026-12-04", "2026-12-12"]``（与配送日历同一时钟）。

    区间一律左闭右开，颠倒或类型错误抛 ``ContractError``。
    """
    part = mapping(raw, 'component')
    kind = identifier(part.get('kind'), 'component kind')
    quantity = integer(part.get('quantity', 1), 'quantity', 1, 300)
    raw_window = part.get('window', [0, (1 << 53) - 1])
    if isinstance(raw_window, list) and len(raw_window) == 2 and all(isinstance(item, str) for item in raw_window):
        start = date_value(raw_window[0])
        end = date_value(raw_window[1])
        if start >= end:
            raise ContractError('window', 'INVERTED_WINDOW')
        return ShelfSpan(kind, quantity, start, end)
    span = Window.parse(raw_window)
    return ShelfSpan(kind, quantity, span.start, span.end)


def component_spans(row: Mapping) -> tuple[ShelfSpan, ...]:
    raw_components = row.get('attributes', {}).get('components', []) if isinstance(row.get('attributes'), dict) else []
    return tuple(parse_shelf_span(item) for item in raw_components)


def planned_days(row, request, calendar: DeliveryCalendar) -> tuple[str, ...]:
    """复用配送线路规则核算起送日之后的有序可发日。

    与 ``delivery_schedule_rules.check`` 中带 ``delivery_from`` 的分支保持
    同一套日历（闭店、周排班、日期覆盖、会员覆盖）。没有起送日时返回空。
    """
    desired_day = request.facets.get('delivery_from')
    if not desired_day:
        return ()
    entry = row['attributes']
    start = date_value(desired_day)
    weekdays = {integer(day, 'weekday', 0, 6) for day in sequence(
        entry.get('weekdays', [1, 4]), 'weekday list', 7)}
    overrides = scheduled_delivery(entry, request, start)
    return tuple(dispatch_days(start, calendar, weekdays, overrides))


def shift_window(window: Window, day_gap: int, scale: int) -> Window:
    """把首个可发日对应的发货窗按日历日差平移到后续可发日。"""
    shift = day_gap * scale
    return Window(window.start + shift, window.end + shift)


def clock_slots(request_window: Window | None, days: tuple[str, ...], scale: int) -> tuple[Window, ...]:
    if request_window is None:
        return ()
    if not days:
        return (request_window,)
    first = date_value(days[0])
    slots = []
    for day in days:
        gap = (date_value(day) - first).days
        slots.append(shift_window(request_window, gap, scale))
    return tuple(slots)


def date_slots(days: tuple[str, ...]) -> tuple[Window, ...]:
    """日期保质期组件对应的日级发货窗 ``[day, day+1)``（端点为 date）。"""
    slots = []
    for day in days:
        start = date_value(day)
        slots.append(Window(start, date.fromordinal(start.toordinal() + 1)))
    return tuple(slots)


def build_plan(row, request, calendar: DeliveryCalendar, *, day_scale: int = 86400) -> ShipmentPlan | None:
    """为一箱构造发货窗规划。

    返回 ``None`` 表示本次请求没有提供任何发货窗上下文（既没有请求级
    ``starts/ends``，组件也不是日期保质期且没有起送日槽位），调用方应
    保持既有的截单时刻校验语义。
    """
    spans = component_spans(row)
    if not spans:
        return None
    days = planned_days(row, request, calendar)
    request_window = None
    if getattr(request, 'starts', None) is not None and getattr(request, 'ends', None) is not None:
        request_window = Window(request.starts, request.ends)

    clock_spans = [span for span in spans if not span.is_calendar]
    calendar_spans = [span for span in spans if span.is_calendar]

    candidates: list[ShipmentPlan] = []
    if clock_spans:
        slots = clock_slots(request_window, days, day_scale)
        if slots:
            candidates.append(choose_slot(clock_spans, slots, days, system='clock'))
    if calendar_spans and days:
        slots = date_slots(days)
        candidates.append(choose_slot(calendar_spans, slots, days, system='calendar'))

    if not candidates:
        return None
    if len(candidates) == 1:
        return candidates[0]

    # 同一箱混用两种时钟的组件时，只有在所有体系于同一槽位索引都可行，
    # 才采纳该顺延槽位；否则按主体系（整数时钟）的首个裁决结果排除。
    feasible_sets = [{v.index for v in plan.slots if v.ok} for plan in candidates]
    common = set.intersection(*feasible_sets) if feasible_sets else set()
    primary = candidates[0]
    if common:
        chosen = min(common)
        slot = primary.slots[chosen]
        return ShipmentPlan(primary.days, primary.slots, chosen, '', primary.system)
    return primary
