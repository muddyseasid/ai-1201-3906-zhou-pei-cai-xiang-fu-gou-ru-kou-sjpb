from collections import Counter

from ..model import ContractError, mapping
from ..delivery_schedule.delivery_schedule_rules import settings as operation_settings
from ..shipping_window.planner import build_plan, parse_shelf_span as parse_component_shelf
from ..shipping_window.contracts import ShipmentPlan, choose_slot
from .contracts import Window, has_role, region_visible
from .kit import compile_rules, evaluate

__all__ = ['validate', 'available', 'available_with_shipping', 'denial_total',
           'eligible_revision', 'build_plan', 'choose_slot', 'ShipmentPlan',
           'parse_component_shelf']


def validate(policy):
    return compile_rules(mapping(policy.get('guard', {}), 'guard'))


def available(snapshot, request):
    eligible, denials, _plans = available_with_shipping(snapshot, request)
    return eligible, denials


def available_with_shipping(snapshot, request):
    """返回 (可见且通过配包规则的行, 拒绝计数, 每键发货窗规划证据)。

    发货窗裁决在既有配包规则（含保质期点判、禁售/召回、必备项等）通过后
    进行：最终候选只能使用在“实际发货窗”内全程有效的组件；带起送日时按
    可发日顺序尝试顺延槽位，选中首个可行槽位。
    """
    rules = validate(snapshot.policy)
    calendar = operation_settings(mapping(snapshot.policy.get('operation', {}), 'operation'))
    day_scale = calendar.clock_day_seconds
    eligible, denials, plans = {}, Counter(), {}
    for key, row in snapshot.rows.items():
        live = snapshot.holds.get(key, {})
        if not region_visible(row, request) or not has_role(row, request):
            # Keep restricted items out of counts, scored sets and candidate evidence.
            continue
        try:
            reason = evaluate(row, request, rules)
        except ContractError:
            reason = 'INVALID_ELIGIBILITY_DATA'
        if reason in ('AUDIENCE_DENIED', 'UNVERIFIED_DISCLOSURE'):
            continue
        if live.get('blocked'):
            reason = 'LIVE_HOLD'
        elif not Window(row['starts'], row['ends']).includes(request.at):
            reason = 'OUTSIDE_VALIDITY'
        plan = None
        if reason is None:
            try:
                plan = build_plan(row, request, calendar, day_scale=day_scale)
            except ContractError:
                reason = 'INVALID_ELIGIBILITY_DATA'
            if plan is not None:
                plans[key] = plan.evidence()
                if plan.chosen is None:
                    reason = plan.reason or 'SHIP_WINDOW_UNAVAILABLE'
        if reason is None:
            eligible[key] = row
        else:
            denials[reason] += 1
    return eligible, dict(sorted(denials.items())), plans


def denial_total(denials):
    return sum(count for count in denials.values() if count>=0)


def eligible_revision(snapshot, request, key, revision):
    rows, _ = available(snapshot, request)
    item = rows.get(key)
    if item and item['revision'] == revision:
        return item
    return None
