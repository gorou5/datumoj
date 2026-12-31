---
id: DATUMOJ-CHRYSANTHEMUM-113
title: 租约接管后旧持有者在途的删除请求不破坏新代次（#130）
project: DATUMOJ
status: ready
priority: 1
depends_on: []
runner: claude
model: null
tier: high
resources: {mem_gb: 6, disk_gb: 2, api: [], port: 0}
scope: ["src/datumoj/rikolto/core/lease.py", "src/datumoj/rikolto/core/state_s3.py", "src/datumoj/rikolto/core/state.py", "tests/core/test_lease.py", "tests/core/test_state_s3.py", "tests/regressions/test_audit_chrysanthemum_113.py", "results/DATUMOJ-CHRYSANTHEMUM-113/**"]
out_of_scope: [".orch/**", "plan/**", "CLAUDE.md", "AGENTS.md", "pyproject.toml", "uv.lock", "Makefile", "handoff/**", "catalog/**", "sources/**", "docs/**", ".github/**", "scripts/**", "src/datumoj/rikolto/crawlers/**", "src/datumoj/rikolto/parsers/**"]
protected: ["tests/fixtures/**", "eval/questions/**"]
acceptance:
  automated:
    - cmd: make check T="tests/core/test_lease.py tests/core/test_state_s3.py tests/test_cloud_cleanup_only.py tests/test_cloud_cleanup_report.py tests/regressions/test_audit_chrysanthemum_113.py"
    - cmd: make lint
    - cmd: make check T="tests --deselect=tests/integration/test_wisteria_m1.py::test_us_dollar_series_ranks_first_for_gdp_usd"
  evidence: ["测试输出日志", "变更文件清单", "results/DATUMOJ-CHRYSANTHEMUM-113/summary.md：逐条对应要求，写明选了哪种修法、时间上限怎么算出来的、对应哪个测试；随代码提交，不写本机绝对路径、账号或密钥"]
  review: {by: other_family, checklist: ["竞态序列下新代次引用的对象仍在，能无本地缓存恢复", "时间上限从实际的客户端超时和重试配置推出，不是拍脑袋的常数", "删除结果不明时租约不提前释放", "批量删除和逐个删除回退两条路径都有覆盖", "不依赖 R2 的 DELETE If-Match", "正常清理、正常续租、正常接管行为不回退", "测试是否覆盖每条要求", "是否越界"]}
  human: sampled
max_attempts: 3
---
# 目标
旧持有者发出的删除请求，即使在租约被接管之后才执行完，也删不到新持有者发布的代次所引用的对象。

# 背景
- issue #130。已在仓库外用假存储复现：旧持有者 `check()` 通过后发出删除请求 → 请求在途时租约到期、被新持有者接管 → 新持有者发布的代次复用同一个内容对象 → 旧请求完成，对象被删 → 新代次在没有本地缓存时恢复失败。
- `src/datumoj/rikolto/core/state_s3.py` 的 `delete_retired_object`、`delete_retired_objects`（批量 200 个一批，没有批量方法时逐个删除）在每次请求前调一次 `check()`；`lease.py` 的 `check` 只确认租约**此刻**还属于自己、没到期，不保证请求执行完之前还有效。
- S3 客户端配置是 `connect_timeout=10, read_timeout=60, retries={"max_attempts": 2}`，一次删除调用（含重试）可能持续一分钟以上；租期是 5 分钟（`ttl=timedelta(minutes=5)`）。接管用 `acquire(..., force=True)`，只要求旧租约已到期。
- 新持有者上传时，`state.py` 的 `_upload` 看到 key 已存在就跳过，所以不会重新写一份把对象补回来。
- 可行的修法（不依赖 R2 的 DELETE `If-Match`，R2 可能忽略这个条件）：
  - A：发每个删除请求前，要求租约剩余时间大于单次删除调用的时间上限；
  - B：强制接管时，要求旧租约到期后再多过一个请求时间上限。
  
  选一个或组合，在结果说明里写理由。时间上限要从客户端超时和重试配置推出来，并说明算法。
- 客户端超时不代表服务端已停止执行。删除结果不明（超时、重试过、被中断）时，不能提前释放租约，要等它自然到期。服务端拖到租约到期后才执行删除的情况，客户端无法排除，作为已知剩余风险写进结果说明。

# 要求
1. 离线复现竞态：用假时钟和假存储（或假客户端），让旧持有者的删除请求在途时租约被接管、新持有者发布复用该对象的代次、旧请求随后完成。修复后，新代次引用的对象仍在，无本地缓存恢复成功。批量删除和逐个删除回退各一个测试。
2. 剩余时间不够时，本轮停止删除，未删的对象留到下一轮，不报成删除失败以外的错误、不丢已确认的删除记录。写测试。
3. 原有行为不变：租约充足时正常删除；正常续租；租约正常到期后的接管（选 B 时，等待时间变长要有测试写明新的时间点）。
4. 回归测试放在 `tests/regressions/test_audit_chrysanthemum_113.py`，离线，不访问 R2。

# 不做
- 不改租期、续租频率、清理开关和保留时长。
- 不依赖 R2 的 DELETE `If-Match` 做协调。
- 不改 `cloud.py`；不改已完成任务的副本（`docs/tasks/DATUMOJ-MAPLE-135.md`）。
