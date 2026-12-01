"""实际发货窗内的组件有效期与可发日顺延裁决。"""

from .contracts import (
    COMPONENT_EXPIRED,
    COMPONENT_NOT_EFFECTIVE,
    SHIP_WINDOW_UNAVAILABLE,
    ShelfSpan,
    ShipmentPlan,
    SlotVerdict,
    choose_slot,
    mismatch_reason,
)
from .planner import build_plan, component_spans, parse_shelf_span

__all__ = [
    'COMPONENT_EXPIRED',
    'COMPONENT_NOT_EFFECTIVE',
    'SHIP_WINDOW_UNAVAILABLE',
    'ShelfSpan',
    'ShipmentPlan',
    'SlotVerdict',
    'choose_slot',
    'mismatch_reason',
    'build_plan',
    'component_spans',
    'parse_shelf_span',
]
