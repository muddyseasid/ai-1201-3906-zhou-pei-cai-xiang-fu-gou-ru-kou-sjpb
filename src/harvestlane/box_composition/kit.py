from dataclasses import dataclass

from ..model import ContractError, identifier, integer, mapping, sequence, strings, text
from .contracts import Window


@dataclass(frozen=True)
class RecallRule:
    kind: str
    effective_at: int
    reason: str = ''


@dataclass(frozen=True)
class KitRules:
    requirements: dict
    banned: frozenset
    limit: int
    recalls: tuple = ()


def parse_prohibited(raw_entries):
    """解析禁售清单：纯字符串为永久禁售；对象 ``{kind, effective_at}`` 为带生效刻的召回。"""
    static, gated = [], []
    for entry in sequence(raw_entries, 'prohibited parts', 40):
        if isinstance(entry, str):
            kind = text(entry, 'prohibited part')
            if kind not in static:
                static.append(kind)
        else:
            rule = mapping(entry, 'recall ban')
            kind = identifier(rule.get('kind'), 'recalled part')
            effective_at = integer(rule.get('effective_at', 0), 'recall effective_at')
            reason = text(rule.get('reason', ''), 'recall reason', 120, blank=True)
            gated.append(RecallRule(kind, effective_at, reason))
    return frozenset(static), tuple(gated)


def compile_rules(settings):
    by_group = mapping(settings.get('required_components', {}), 'required components')
    parts = {identifier(group,'group'): frozenset(strings(tags,'part kinds')) for group,tags in by_group.items()}
    banned, gated = parse_prohibited(settings.get('prohibited', []))
    recalls = list(gated)
    for entry in sequence(settings.get('recalls', []), 'recalls', 40):
        rule = mapping(entry, 'recall')
        recalls.append(RecallRule(identifier(rule.get('kind'), 'recalled part'),
                                 integer(rule.get('effective_at', 0), 'recall effective_at'),
                                 text(rule.get('reason', ''), 'recall reason', 120, blank=True)))
    return KitRules(parts, banned,
                    integer(settings.get('max_pieces', 45), 'max pieces', 1, 300), tuple(recalls))


def is_calendar_window(raw_window):
    return (isinstance(raw_window, list) and len(raw_window) == 2
            and all(isinstance(item, str) for item in raw_window))


def tally(bundle, request, limits):
    inventory = {}
    count = 0
    for raw in sequence(bundle, 'components', 45):
        part = mapping(raw, 'component')
        key = identifier(part.get('kind'), 'component kind')
        quantity = integer(part.get('quantity', 1), 'quantity', 1, limits.limit)
        if key in limits.banned:
            return inventory, 'PROHIBITED_COMPONENT'
        # 突发禁售召回带生效刻：未到生效刻的截单不提前拦，生效后立即按禁售处理。
        for recall in limits.recalls:
            if recall.kind == key and recall.effective_at <= request.at:
                return inventory, 'PROHIBITED_COMPONENT'
        count += quantity
        if count > limits.limit:
            return inventory, 'KIT_TOO_LARGE'
        raw_window = part.get('window', [0, 2**53-1])
        if not is_calendar_window(raw_window):
            span = Window.parse(raw_window)
            if not span.includes(request.at):
                return inventory, 'COMPONENT_EXPIRED'
        # ISO 日期保质期由 shipping_window 规划器对照可发日发货窗裁决。
        inventory[key] = inventory.get(key, 0) + quantity
    return inventory, None


def verify_pairings(parts, declarations):
    pairs = mapping(declarations,'required pairings')
    for unit, dependencies in pairs.items():
        if unit not in parts:
            continue
        for companion, multiplier in mapping(dependencies,'companion count').items():
            needed = integer(multiplier,'pieces per main item',1,30)*parts[unit]
            if parts.get(companion,0)<needed:
                return False
    return True


def check_component_labels(attributes, request):
    raw = attributes.get('kind_labels',{})
    labels = mapping(raw,'component type labels')
    required = request.facets.get('label')
    if not required:
        return True
    admissible = [strings(items,'component labels',12) for items in labels.values()]
    return any(required in declared for declared in admissible)


def excluded_part(constraint, inventory):
    requested = {fragment.strip() for fragment in constraint.split(',') if fragment.strip()}
    return any(part in requested for part in inventory)


def evaluate(row, request, rules):
    inventory, reason = tally(row['attributes'].get('components', []), request, rules)
    if reason:
        return reason
    needed = rules.requirements.get(row['group'], frozenset()) | rules.requirements.get('all', frozenset())
    if needed.difference(inventory):
        return 'MISSING_COMPONENT'
    excluded = request.facets.get('avoid')
    if excluded and excluded_part(excluded,inventory):
        return 'REQUEST_EXCLUDES_COMPONENT'
    if not check_component_labels(row['attributes'],request):
        return 'MISSING_COMPONENT_LABEL'
    if not verify_pairings(inventory,row['attributes'].get('pairings',{})):
        return 'INCOMPLETE_COMPONENT_PAIR'
    return None
