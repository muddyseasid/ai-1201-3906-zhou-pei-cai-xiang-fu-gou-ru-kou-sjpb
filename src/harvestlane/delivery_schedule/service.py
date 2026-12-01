from collections import Counter
from dataclasses import replace
import math

from ..model import ContractError, mapping
from .delivery_schedule_rules import check, settings


def validate(body):
    return settings(mapping(body.get('operation', {}), 'operation'))


def assess(snapshot, request, entries, route, plans=None):
    limits = validate(snapshot.policy)
    accepted, reasons = [], Counter()
    plans = plans or {}
    for prior in entries:
        try:
            verdict = check(prior.row, request, limits, route)
        except ContractError:
            reasons['INVALID_OPERATION_FIELDS'] += 1
            continue
        if verdict.denial:
            reasons[verdict.denial] += 1
        else:
            if not math.isfinite(verdict.multiplier) or not 0 <= verdict.multiplier <= 3:
                raise ContractError('INVALID_DOMAIN_WEIGHT')
            multiplier = verdict.multiplier
            details = dict(verdict.details or {})
            plan = plans.get(prior.key)
            extra_evidence = ()
            if plan:
                extra_evidence = ({'type': 'shipping_window', **plan},)
                # 顺延到后一个可发日会改变到货节奏：权重按实际选中槽位的
                # 日偏移重算，并在证据中保留顺延痕迹。
                offset = plan.get('chosen_offset_days')
                if plan.get('postponed') and isinstance(offset, int) and offset > 0:
                    multiplier = max(0.0, min(3.0, 1.1 - .25 * offset / limits.max_wait))
                    details['planned_ship_day'] = plan.get('chosen_day')
                    details['postponed'] = True
            evidence_details = ({'type': 'operator_check', **details},) if details else ()
            accepted.append(replace(prior, signal=prior.signal * multiplier,
                                    evidence=(*prior.evidence, *evidence_details, *extra_evidence)))
    return accepted, dict(reasons)
