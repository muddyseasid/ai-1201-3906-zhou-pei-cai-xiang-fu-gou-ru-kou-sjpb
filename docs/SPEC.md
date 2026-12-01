# 周配菜箱复购入口接口契约

## 请求与状态

`at`、`starts`、`ends` 使用同一时钟的整数秒，区间包含开始、不包含结束。`starts`/`ends` 可选，成对出现，表示本次决定对应的**实际发货窗**；缺省时组件有效期按截单时刻 `at` 做点判。也接受 `shipping_window: [starts, ends]` 数组写法。`region` 与 `roles` 由运营入口提供。`actor` 表示业务主体，`request_id` 是一次决定的幂等键，在同一个激活代际内必须绑定相同请求体。

`records[]` 是登记的完整修订，含 `key`、`revision`、`title`、`body`、有效区间、敏感角色、展示分组、标签、分面和业务属性。删除写入 `remove[]`，元素只需业务键和新修订号。发版、回滚和实时冻结均比较 `expected_epoch`。固定 `version` 标识内容版本，`epoch` 则在激活内容版本或实时冻结变化时前进。

发版事务可选 `effective_at`（整数秒，默认 0 立即生效）：带未来生效刻的发版照常登记并推进头部代际，但 `at < effective_at` 的决定仍沿版本链裁决上一已生效内容，`at >= effective_at` 后才切换到新发版。禁售召回另有两条等价的时间门控编码：`policy.guard.prohibited` 中可放 `{kind, effective_at}` 对象，或在 `policy.guard.recalls[]` / 事务顶层 `recalls[]` 中声明 `{kind, effective_at, reason}`；未到生效刻不拦截，生效后含该组件的箱立即按 `PROHIBITED_COMPONENT` 失效。

## 决策

- 逐项校验配包件的有效期、总件数、必备项与禁止项。
- 发货窗裁决（`shipping_window`）：每个组件的保质期区间必须覆盖最终选中的发货窗 `[window_start, window_end)`（左闭右开，右端点相等有效）；覆盖失败按方向记 `COMPONENT_EXPIRED`（撑不到窗末）或 `COMPONENT_NOT_EFFECTIVE`（窗始尚未生效）。
- 带起送日 `facets.delivery_from` 时，按配送日历得到有序可发日；请求发货窗锚定首个可发日，并按可发日间的日历日差与 `operation.clock_day_seconds`（默认 86400）平移出各槽位窗口。规划器依次裁决，选择第一个全部组件覆盖的槽位并在证据中保留 `slots` 全量痕迹、`chosen_day` 与 `postponed`；所有槽位均不可行时整箱排除。组件 `window` 也接受 ISO 日期区间，此时按 `[可发日, 次日)` 的日级窗裁决。
- 标题、标记、分面独立召回，按有并列处理的 RRF 合并。
- 按实验优先级与稳定主体分桶互斥分流，按期限内曝光失败率熔断。在线得分是候选相关性与信号权重之积。`signals.origins` 声明各信号来源及退化原因计数。
- 按配送线路、下单日期和会员条件核算可送日期。通过的条目在 `operator_check` 证据中附带该场景的计算结果；若发货规划选中了顺延槽位，`operator_check` 追加 `planned_ship_day`、`postponed`，域权重按实际选中槽位的日偏移重算，并附 `type=shipping_window` 证据。
- 按组权重使用最大余数法分配位置，可在类别稀缺时回收容量。候选分数必须有限，`selection_metrics` 来自当前可见集合及最终展示条目。
- 响应顶层 `shipping` 给出本次发货窗规划汇总（`enabled/checked/feasible/postponed/excluded/reasons/choices`）。召回前先完成可见性与发货窗过滤，被禁售/召回或发货窗不可行的键不会进入召回集合，旧索引通道中的残留键不会流出。

## 返回状态

- `ready` 返回可执行的条目，`no_match` 返回空列表和解释字段。
- 发布回执中的 `rejected` 标识未进入状态的坏行，歧义变更与陈旧输入分别返回 422 与 409。
- 不可见的条目由后台在召回前排除。实时冻结在回滚时继续生效。已提交的决定可以通过原来相同条件重试，当前登记代际变化后使用新状态重新求值。

## 本地样本

`register.json` 初始化在班记录以及策略，`request.json` 重放生鲜周配会员的续箱曝光请求，`late_changes.json` 同时携带修订、撤回和期限上下界颠倒的坏行。`hold.json` 适合交接时临时冻结备用项。
