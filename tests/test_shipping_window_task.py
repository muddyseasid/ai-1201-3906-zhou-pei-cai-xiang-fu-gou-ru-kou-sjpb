"""发货窗有效期、可发日顺延与禁售召回生效刻的回归测试。

覆盖任务描述中的四条裁决规则：
1. 最终候选只能使用实际发货窗内仍有效的组件；
2. 带起送日时按有序可发日尝试顺延，选中首个组件全覆盖的槽位；
3. 含禁售/召回件的箱在生效后立即失效，且不从召回前的旧索引流出；
4. 未到生效刻的截单不提前拦截，生效后再裁决。
"""

import json
from dataclasses import replace
from datetime import date

from harvestlane.box_composition.service import available, available_with_shipping
from harvestlane.cohort_routing.contracts import Cohort
from harvestlane.delivery_schedule.service import assess
from harvestlane.model import Candidate, ContractError, Request
from harvestlane.shipping_window import choose_slot, parse_shelf_span
from harvestlane.box_composition.contracts import Window
from tests.fixture import Base, DATA, QUERY, REGISTRY, SAMPLE


def query(**overrides):
    raw = dict(QUERY)
    raw.update(overrides)
    return Request.parse(raw)


class TestShippingWindowPure(Base):
    def test_component_must_cover_entire_window(self):
        spans = [parse_shelf_span({'kind': 'base', 'quantity': 1, 'window': [11000, 14700]})]
        failing = choose_slot(spans, [Window(14000, 15000)])
        self.assertIsNone(failing.chosen)
        self.assertEqual(failing.reason, 'COMPONENT_EXPIRED')
        self.assertEqual(failing.slots[0].failing_kind, 'base')

        boundary = choose_slot(spans, [Window(14000, 14700)])
        self.assertEqual(boundary.chosen, 0)  # 右端点相等：左闭右开，仍有效

    def test_postponement_picks_first_feasible_later_day(self):
        # 首批组件在首个发货窗开始时尚未生效，到后一个可发日窗口已全覆盖。
        spans = [parse_shelf_span({'kind': 'fresh', 'quantity': 1, 'window': [1020, 2000]})]
        slots = [Window(1000, 1100), Window(1040, 1140)]
        plan = choose_slot(spans, slots, ('2026-12-04', '2026-12-08'))
        self.assertEqual(plan.chosen, 1)
        self.assertTrue(plan.postponed)
        self.assertEqual(plan.chosen_day, '2026-12-08')
        self.assertEqual(plan.chosen_offset_days, 4)
        trace = plan.evidence()
        self.assertEqual([s['ok'] for s in trace['slots']], [False, True])
        self.assertEqual(trace['slots'][0]['reason'], 'COMPONENT_NOT_EFFECTIVE')

    def test_expiry_cannot_be_rescued_by_later_slot(self):
        spans = [parse_shelf_span({'kind': 'base', 'quantity': 1, 'window': [0, 145]})]
        plan = choose_slot(spans, [Window(120, 150), Window(160, 190)])
        self.assertIsNone(plan.chosen)
        self.assertEqual(plan.reason, 'COMPONENT_EXPIRED')
        self.assertTrue(all(not slot.ok for slot in plan.slots))

    def test_calendar_date_windows_follow_half_open_days(self):
        spans = [parse_shelf_span({'kind': 'leaf', 'window': ['2026-12-04', '2026-12-08']})]
        first = choose_slot(spans, [Window(date(2026, 12, 4), date(2026, 12, 5))],
                             ('2026-12-04',), system='calendar')
        self.assertEqual(first.chosen, 0)
        self.assertEqual(first.evidence()['slots'][0]['window'], ['2026-12-04', '2026-12-05'])
        second = choose_slot(spans, [Window(date(2026, 12, 8), date(2026, 12, 9))],
                             ('2026-12-08',), system='calendar')
        self.assertIsNone(second.chosen)  # 区间右端 12-08 排他，当天已不在保质期内

    def test_inverted_windows_are_rejected(self):
        with self.assertRaisesRegex(ContractError, 'INVERTED_WINDOW'):
            parse_shelf_span({'kind': 'x', 'window': [9, 2]})
        with self.assertRaisesRegex(ContractError, 'INVERTED_WINDOW'):
            parse_shelf_span({'kind': 'x', 'window': ['2026-12-10', '2026-12-01']})

    def test_request_requires_pair_and_ordered_shipping_window(self):
        self.assertEqual(Request.parse({**QUERY, 'starts': 100, 'ends': 200}).starts, 100)
        self.assertEqual(Request.parse({**QUERY, 'shipping_window': [100, 200]}).ends, 200)
        with self.assertRaisesRegex(ContractError, 'SHIPPING_WINDOW_PAIR_REQUIRED'):
            Request.parse({**QUERY, 'starts': 100})
        with self.assertRaisesRegex(ContractError, 'INVERTED_SHIPPING_WINDOW'):
            Request.parse({**QUERY, 'starts': 200, 'ends': 200})


class TestRecallEncodings(Base):
    def setUp(self):
        super().setUp()
        self.publish()
        self.view = self.desk.catalog.read()
        self.row = self.view.rows['first'] | {
            'attributes': {'components': [{'kind': 'recalled', 'quantity': 1}]}}

    def test_object_form_prohibited_is_time_gated(self):
        policy = {'guard': {'prohibited': [{'kind': 'recalled', 'effective_at': 13000}]}}
        state = replace(self.view, rows={'first': self.row}, policy=policy)
        early = Request.parse({**QUERY, 'at': 12000})
        late = Request.parse({**QUERY, 'at': 13000})
        self.assertIn('first', available(state, early)[0])
        eligible, denials = available(state, late)
        self.assertNotIn('first', eligible)
        self.assertEqual(denials['PROHIBITED_COMPONENT'], 1)

    def test_top_level_recalls_are_compiled_into_guard_and_gated(self):
        policy = json.loads(json.dumps(REGISTRY['policy']))
        policy['guard']['prohibited'] = []
        revised = json.loads(json.dumps(SAMPLE))
        revised['revision'] = 2
        revised['attributes']['components'].append({'kind': 'recalled', 'quantity': 1})
        receipt = self.desk.catalog.promote(
            {'expected_epoch': 1, 'policy': policy,
             'recalls': [{'kind': 'recalled', 'effective_at': 13000}],
             'records': [revised]})
        self.assertEqual((receipt['epoch'], receipt['version']), (2, 2))
        head = self.desk.catalog.read()
        self.assertEqual(head.policy['guard']['recalls'][0]['kind'], 'recalled')

        early = self.desk.find({**QUERY, 'at': 12000, 'request_id': 'top-recall-early'})
        self.assertIn('first', [item['key'] for item in early['items']])
        late = self.desk.find({**QUERY, 'at': 13000, 'request_id': 'top-recall-late'})
        self.assertEqual(late['items'], [])
        self.assertEqual(late['filtered']['PROHIBITED_COMPONENT'], 1)


class TestShippingEligibility(Base):
    def setUp(self):
        super().setUp()
        self.publish()
        self.view = self.desk.catalog.read()
        self.request = Request.parse(QUERY)

    def test_shipping_window_beyond_component_end_excludes_boxes(self):
        req = query(at=12000, starts=14000, ends=15000, request_id='ship-overrun')
        eligible, denials = available(self.view, req)
        self.assertEqual(eligible, {})
        self.assertEqual(denials['COMPONENT_EXPIRED'], 3)  # first/backup/unrelated；private 受角色隔离
        richer, denials2, plans = available_with_shipping(self.view, req)
        self.assertEqual(richer, {})
        self.assertEqual(denials2, denials)
        self.assertEqual(plans['first']['reason'], 'COMPONENT_EXPIRED')
        self.assertEqual(plans['first']['slots'][0]['failing_kind'], 'base')

    def test_shipping_window_ending_at_component_end_is_valid(self):
        req = query(at=12000, starts=14000, ends=14700, request_id='ship-boundary')
        eligible, denials, plans = available_with_shipping(self.view, req)
        self.assertEqual(set(eligible), {'first', 'backup', 'unrelated'})
        self.assertEqual(denials, {})
        self.assertTrue(plans['first']['slots'][0]['ok'])
        self.assertEqual(plans['first']['window'], [14000, 14700])

    def test_no_shipping_context_keeps_decision_clock_semantics(self):
        eligible, denials, plans = available_with_shipping(self.view, self.request)
        self.assertIn('first', eligible)
        self.assertEqual(denials, {})
        self.assertEqual(plans, {})

    def test_delivery_from_drives_postponement_to_next_feasible_day(self):
        row = self.view.rows['first'] | {
            'starts': 0, 'ends': 10**9,
            'attributes': {
                'components': [
                    {'kind': 'base', 'quantity': 1, 'window': [0, 10**9]},
                    {'kind': 'fresh', 'quantity': 1, 'window': [1020, 2000]},
                ],
                'weekdays': [1, 4], 'delivery_route': 'south', 'price_cents': 4200,
            }}
        policy = {'guard': {'required_components': {}, 'prohibited': [], 'max_pieces': 20},
                  'operation': {'closed_days': [], 'clock_day_seconds': 10, 'deliveries': 2}}
        state = replace(self.view, rows={'first': row}, policy=policy)
        req = Request.parse({'query': '蔬菜周箱', 'at': 1050, 'actor': 'family-21',
                             'starts': 1000, 'ends': 1100,
                             'facets': {'delivery_from': '2026-12-04'}})
        eligible, denials, plans = available_with_shipping(state, req)
        self.assertIn('first', eligible)
        self.assertEqual(denials, {})
        plan = plans['first']
        self.assertEqual(plan['slot'], 1)
        self.assertEqual(plan['chosen_day'], '2026-12-08')
        self.assertTrue(plan['postponed'])
        self.assertEqual(plan['chosen_offset_days'], 4)
        self.assertEqual(plan['window'], [1040, 1140])

    def test_postponement_fails_when_no_later_slot_covers(self):
        row = self.view.rows['first'] | {
            'starts': 0, 'ends': 10**9,
            'attributes': {
                'components': [
                    {'kind': 'base', 'quantity': 1, 'window': [0, 10**9]},
                    {'kind': 'fresh', 'quantity': 1, 'window': [0, 1060]},
                ],
                'weekdays': [1, 4],
            }}
        policy = {'guard': {'required_components': {}, 'prohibited': []},
                  'operation': {'closed_days': [], 'clock_day_seconds': 10}}
        state = replace(self.view, rows={'first': row}, policy=policy)
        req = Request.parse({'query': '蔬菜周箱', 'at': 1050, 'starts': 1000, 'ends': 1100,
                             'facets': {'delivery_from': '2026-12-04'}})
        eligible, denials, plans = available_with_shipping(state, req)
        self.assertNotIn('first', eligible)
        self.assertEqual(denials['COMPONENT_EXPIRED'], 1)
        self.assertIsNone(plans['first']['slot'])

    def test_assess_records_chosen_slot_and_adjusts_cadence_weight(self):
        conditions = json.loads((DATA / 'operator_checks.json').read_text())['accept']
        req = replace(self.request, facets=self.request.facets | conditions)
        hit = Candidate('first', self.view.rows['first'], 1.0)
        plan = {'active': True, 'system': 'clock', 'ship_days': ['2026-12-04', '2026-12-08'],
                'slot': 1, 'chosen_day': '2026-12-08', 'postponed': True, 'chosen_offset_days': 4,
                'window': [1040, 1140], 'reason': '', 'slots': []}
        accepted, warnings = assess(self.view, req, [hit], Cohort(lane='renewal.pilot'), {'first': plan})
        self.assertEqual(warnings, {})
        self.assertEqual(len(accepted), 1)
        # 顺延 4 天 / max_wait 14：1.1 - 0.25*4/14
        self.assertAlmostEqual(accepted[0].signal, 1.1 - .25 * 4 / 14, places=9)
        evidence_types = [item['type'] for item in accepted[0].evidence]
        self.assertIn('shipping_window', evidence_types)
        check = [item for item in accepted[0].evidence if item['type'] == 'operator_check'][0]
        self.assertTrue(check['postponed'])
        self.assertEqual(check['planned_ship_day'], '2026-12-08')
        self.assertEqual(check['next_ship_days'], ['2026-12-04', '2026-12-08'])


class TestRecallEffectiveTime(Base):
    def setUp(self):
        super().setUp()
        self.publish()
        self.view = self.desk.catalog.read()
        self.request = Request.parse(QUERY)
        guard = dict(REGISTRY['policy']['guard'])
        guard['prohibited'] = []
        guard['recalls'] = [{'kind': 'recalled', 'effective_at': 13000, 'reason': '突发禁售召回'}]
        self.policy = dict(REGISTRY['policy'], guard=guard)
        self.recalled_row = self.view.rows['first'] | {
            'revision': 2,
            'attributes': dict(self.view.rows['first']['attributes'],
                              components=list(self.view.rows['first']['attributes']['components'])
                              + [{'kind': 'recalled', 'quantity': 1}]),
        }
        self.state = replace(self.view, policy=self.policy, rows={'first': self.recalled_row})

    def test_future_recall_is_not_enforced_before_effective_moment(self):
        early = replace(self.request, at=12999)
        eligible, denials = available(self.state, early)
        self.assertIn('first', eligible)
        self.assertEqual(denials, {})

    def test_recall_is_enforced_at_and_after_effective_moment(self):
        for moment in (13000, 13001):
            at_request = replace(self.request, at=moment)
            eligible, denials = available(self.state, at_request)
            self.assertNotIn('first', eligible)
            self.assertEqual(denials['PROHIBITED_COMPONENT'], 1)

    def test_recall_release_is_immediate_and_never_flows_from_old_index(self):
        release = {'expected_epoch': 1, 'operator': 'evening-desk', 'records': [self.recalled_row],
                  'policy': self.policy}
        receipt = self.desk.catalog.promote(release)
        self.assertEqual((receipt['epoch'], receipt['version']), (2, 2))
        # 发布索引仍由发版内容编译，键可能在 channels 中；流出前必须经当前状态过滤。
        head = self.desk.catalog.read()
        self.assertIn('first', head.index['channels'])

        early = self.desk.find({**QUERY, 'at': 12000, 'request_id': 'gated-recall-early'})
        self.assertEqual([item['key'] for item in early['items']], ['first'])
        self.assertEqual(early['filtered'], {})

        late = self.desk.find({**QUERY, 'at': 13000, 'request_id': 'gated-recall-late'})
        self.assertEqual([item['key'] for item in late['items']], [])
        self.assertEqual(late['filtered']['PROHIBITED_COMPONENT'], 1)
        self.assertNotIn('first', [item['key'] for item in late['items']])

        # 重启后召回限制仍然生效（策略与代际落 SQLite）。
        reopened = self.restart()
        again = reopened.find({**QUERY, 'at': 13001, 'request_id': 'gated-recall-late-restart'})
        self.assertEqual(again['version'], 2)
        self.assertEqual(again['items'], [])
        self.assertEqual(again['filtered']['PROHIBITED_COMPONENT'], 1)


class TestReleaseEffectiveAt(Base):
    def test_future_effective_release_awaits_effective_moment(self):
        self.publish()
        revised = json.loads(json.dumps(SAMPLE))
        revised['revision'] = 2
        revised['attributes'] = {
            'components': [{'kind': 'recalled', 'quantity': 1}],
            'subscription_only': True, 'weekdays': [1, 4],
            'price_cents': 4200, 'delivery_route': 'south',
            'ingredients': ['carrot', 'lettuce'],
        }
        receipt = self.desk.catalog.promote(
            {'expected_epoch': 1, 'operator': 'evening-desk', 'effective_at': 13000,
             'records': [revised]})
        self.assertEqual((receipt['epoch'], receipt['version']), (2, 2))
        self.assertEqual(receipt['effective_at'], 13000)

        before = self.desk.find({**QUERY, 'at': 12000, 'request_id': 'release-eff-before'})
        self.assertEqual(before['version'], 1)  # 仍裁决上一激活版本
        self.assertEqual([item['key'] for item in before['items']], ['first'])

        at_effective = self.desk.find({**QUERY, 'at': 13000, 'request_id': 'release-eff-at'})
        self.assertEqual(at_effective['version'], 2)
        self.assertEqual(at_effective['items'], [])
        self.assertEqual(at_effective['filtered']['PROHIBITED_COMPONENT'], 1)

        after = self.desk.find({**QUERY, 'at': 13500, 'request_id': 'release-eff-after'})
        self.assertEqual(after['version'], 2)
        self.assertEqual(after['filtered']['PROHIBITED_COMPONENT'], 1)

        reopened = self.restart()
        restarted = reopened.find({**QUERY, 'at': 13500, 'request_id': 'release-eff-restart'})
        self.assertEqual(restarted['version'], 2)
        self.assertEqual(restarted['filtered']['PROHIBITED_COMPONENT'], 1)
