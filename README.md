# 47 邮箱冷邮件触达排班（整数规划）

基于 cohort 变量 `x[邮箱, 启动日]` 的 CP-SAT 排班器，配套容量校验与公司→任务展开。

## 触达时间窗口（可选）

第 2、3 封可在窗口内由求解器选择具体日，以**摊平每日负载、缩短总天数**：

```yaml
schedule:
  touch_windows:
    - [0]       # 第1封：启动当天
    - [2, 3]    # 第2封：启动后第3或第4天
    - [6, 7]    # 第3封：启动后第7或第8天
```

在 47 账号 / 日总 cap 302 的配置下实测：

| 模式 | 最短天数 H |
|------|------------|
| 固定 Day1/3/7 | **46** |
| 灵活 3–4 / 7–8 天 | **42**（少 **4** 天） |

恢复固定节奏可改回：`touch_offsets: [0, 2, 6]`（或 `touch_windows: [[0],[2],[6]]`）。

## 需求对照

| 需求 | 是否满足 | 说明 |
| --- | --- | --- |
| 47 个邮箱、每日上限 5～8（可各不相同） | ✅ | `accounts[].daily_capacity` 或 `per_day_capacity` |
| 按每日容量排满触达 | ✅（在可行域内） | 约束 `send[a,d] ≤ cap[a,d]`；先最小化 `H`，再最小化 `Σ s·x[a,s]` 使启动尽量靠前 |
| 周末也排期发送 | ✅ | `calendar.send_on_weekends: true`（默认）；周末容量不为 0 即可 |
| 排班后校验每账号未超限 | ✅ | `validate_cohort_solution` + `validate_email_tasks` |

文档第 13.2 节写的「周末不发」是第一版**未做**的假设；若业务要求**周末也发**，应保持周末 `cap > 0`，且不要将 Day 1/3/7 改成「仅工作日计数」（除非明确选规则 B）。

## 数学模型（核心）

**决策变量**

\[
x_{a,s} \in \mathbb{Z}_{\ge 0}
\quad\text{邮箱 } a \text{ 在第 } s \text{ 天启动的公司数}
\]

**派发送信量**（offsets \(O=\{0,2,6\}\)）

\[
\text{send}_{a,d} = \sum_{o \in O} x_{a,\,d-o}
\quad (d-o \notin [1, S] \text{ 时该项为 } 0)
\]

**约束**

\[
\sum_{a,s} x_{a,s} = N,\quad
\text{send}_{a,d} \le \text{cap}_{a,d},\quad
s \le H - \max(O)
\]

**目标（推荐顺序）**

1. 最小化完成天数 \(H\)（对外层天数二分/递增）
2. 固定 \(H\) 后最小化 \(\sum_{a,s} s \cdot x_{a,s}\)（任务前移）

## 使用

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# 粗算下界（47 账号样例 5～8 封/天）
python -m scheduler --sample-47 --analyze-only

# 求解并导出 cohort / 利用率
python -m scheduler --sample-47 --output-dir output
```

配置文件见 `config/example.yaml`。

## 输出

- `cohorts.csv`：每个 (邮箱, 启动日) 启动多少家公司
- `utilization.csv`：每日每邮箱 sent / capacity
- `summary.json`：最短天数 H 等摘要

## 导出邮件明细（中文列）

```bash
# 已有 cohorts.csv 时，从公司表导出（需 4030 行 companies.csv）
python -m scheduler --config config/example.yaml --export-only \
  --cohorts output/cohorts.csv --companies data/companies.csv

# 求解并一并导出
python -m scheduler --config config/example.yaml --export-tasks --companies data/companies.csv

# 无公司 CSV 时预览列格式（占位数据）
python -m scheduler --config config/example.yaml --export-only --placeholder-companies
```

输出 `output/email_tasks.csv` 列：

| 列名 | 说明 |
|------|------|
| 发信人 | sender 邮箱 |
| 客户公司 | company_name |
| 收信人 | recipient 邮箱 |
| 发信时间 | YYYY-MM-DD HH:MM:SS |
| 标题 / 正文 | 来自 `email_templates` 渲染 |
| 当前状态（第几封） | 如 `待发送-第1封/共3封` |
| 发送完成后状态（第几封） | 如 `第1封已完成` |

公司 CSV 格式见 `data/companies.example.csv`。

## Notion：Entity → InteractionLOG

1. 复制 `.env.example` 为 `.env`，填入 `NOTION_API_KEY`（Integration 需有权访问两个库）。

2. 查看字段类型与选项（写入 `output/notion_schema.json`）：

```bash
python -m scheduler --config config/example.yaml --inspect-notion
```

将输出的 `interaction_log_database_id` 填入 `config/example.yaml` 的 `notion.interaction_log_database_id`。

3. 一键：从 Entity 筛选（`ICPStatus=Yes` 且 `Formula` 已勾选）→ 用已有 `cohorts.csv` 排班 → 分配 **UTC** 触发时间 → 以 **上海时区** 写入 InteractionLOG：

```bash
python -m scheduler --config config/example.yaml --push-notion \
  --cohorts output/cohorts.csv
```

测试：`--notion-dry-run --notion-limit 5`

### Trigger Time 规则

| 项目 | 说明 |
|------|------|
| 排程时区 | **UTC**（美国客户白天 ≈ 上海晚上） |
| 周一至五 UTC | 07:50 – 13:10（覆盖 08:15/07:50 ～ 12:15/13:10） |
| 周六日 UTC | 10:05 – 16:45 |
| 每分钟上限 | 全账号合计 ≤ 5 封 |
| Notion 展示 | `Trigger Time` 带 `Asia/Shanghai` + include time |

### InteractionLOG 字段映射

| Notion 字段 | 来源 |
|-------------|------|
| DTC Entity | Entity 页 relation |
| DTC Key Person | 第1/2封 → First Contact，第3封 → Second Contact |
| Current / Target Status | 第1封 0→1 letters，第2封 1→2，第3封 2→3 |
| Trigger Time | UTC 窗口内随机后转上海时区 |
| cc | 见下方 CC 规则；`cc_enabled: false` 时不写入、不拉联系人 |

### 第二封正文追加第一封

第二封是新线程时，可把同一个 `DTC Entity` 的第 1 封 `Outreach Body`
追加到第 2 封 `Outreach Body` 后面，形成类似 Gmail quoted reply 的展示：

```text
第二封信内容

On Wed, May 20, 2026 at 10:04 AM sender@example.com wrote:
第一封信内容
```

先 dry-run 看统计，不更新 Notion：

```bash
python -m scheduler --config config/example.yaml --append-first-body-to-second
```

确认后实际更新：

```bash
python -m scheduler --config config/example.yaml --append-first-body-to-second \
  --apply-append-first-body
```

测试少量页面可加 `--notion-limit 10`。脚本会跳过已经追加过的第二封，避免重复追加。
如果需要把旧追加格式重写成当前 Gmail-like 格式，追加：
`--rewrite-appended-first-body`。

如果发送端支持把正文作为 HTML 插入 Gmail，可生成真正的 Gmail 引用块
（左侧灰色竖线/缩进）：

```bash
python -m scheduler --config config/example.yaml --append-first-body-to-second \
  --apply-append-first-body --rewrite-appended-first-body --gmail-quote-html
```

注意：`Outreach Body` 是 Notion 文本属性时，只会存储 HTML 字符串；
必须由发送端按 HTML 渲染，Gmail 才会显示成截图里的引用效果。

### CC（抄送）与 Key Person

| 触达 | cc |
|------|-----|
| 第 1 封 | 无 |
| 第 2 封 | Second Contact 邮箱（若与 First 不同人） |
| 第 3 封 | First Contact 邮箱（若与 Second 不同人） |

开启 `cc_enabled: true` 时需要联系人邮箱。实现方式**不是**对每个 Key Person 调用 `pages.retrieve`（约 6000+ 次，易 502），而是：

1. **批量分页**查询 Key Person 库（`notion.key_person_database_id`，默认约每 100 条 1 次 API）
2. 结果写入 **`data/person_cache.json`**，下次 `--push-notion` 直接读缓存，不再打 Notion

配置示例：

```yaml
cc_enabled: true
notion:
  key_person_database_id: "35b9166f-d9fd-8005-9172-fea1f413b9a0"
  person_cache_file: "data/person_cache.json"
```

若暂时不需要 cc，设 `cc_enabled: false` 即可跳过整段拉取。

**先只建缓存、不写 Notion：**

```bash
python -m scheduler --config config/example.yaml --build-person-cache
```

Notion 单次查询最多 **10000** 条。程序按 **`created_time` 分月**拉取（默认 **2026-04** 起）；若某月超限会自动 **拆周、再拆日** 续拉并去重。配置：`person_fetch_month_start` / `person_fetch_month_end`。`meta.complete: true` 表示已完整。

若上次卡在第 15 段后「新增 0」仍继续，请 **Ctrl+C 停掉** 后重新运行（会合并已有 `data/person_cache.json`）。要清空重来：

```bash
python -m scheduler --config config/example.yaml --build-person-cache --refresh-person-cache
```

之后再 `--push-notion` 且 `cc_enabled: true` 时会读该文件，不再打 Key Person API。




-- 插入第一封信到第二封信
python -m scheduler --config config/example.yaml --append-first-body-to-second --apply-append-first-body