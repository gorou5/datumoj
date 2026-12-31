# DATUMOJ-CHRYSANTHEMUM-113：旧持有者在途的删除请求不破坏新代次（#130）

## 选的修法：A（剩余时间够才发请求），结果不明时保留租约到自然到期

1. **发送前检查**：清理里每个删除请求的每次 HTTP 尝试（含 SDK 重试，挂在 botocore 的
   `before-send.s3.DeleteObject(s)` 上）发出前，要求 `现在 + 上限 < 租约到期时间`。先读远端租约，再取当前时间。
2. **结果不明不释放**：同一次删除调用发生过重试（含重试成功、重试被第 1 步拒绝），或删除抛出 `ContractError`、
   `KeyboardInterrupt`、`SystemExit` 时（异常照常上抛），记下本租约：心跳停止续租，`release` 核对归属后直接返回、不写 released，别人要等到期才能接管。

第 1 步只限制“什么时候可以开始发”，不保证请求返回时服务端已经处理完；靠第 2 步把接管推迟到到期之后。
不依赖 DELETE `If-Match`。

照常释放的情况：第一次尝试发出前就被剩余时间检查拒绝；`PreconditionFailed`（没有修改对象）；
上面三类之外的异常（`tests/test_cloud_run.py` 要求 `OSError` 后租约已释放）。

中断怎么到达：生产环境取消工作流时信号到不了 Python（runner 只向入口 shell 发信号，最后用 `SIGKILL`），
进程直接结束、没有释放，租约自然到期；终端里直接运行时按 Ctrl-C 现在也会保留租约。

服务端明确拒绝（如 403）：S3 适配层把拒绝响应和超时都转成同一个 `ContractError`，这里分不清，一并保留。

没选 B（接管时到期后再多等）：接管时间点会后移；`cloud.py`（本任务不改）在租约已到期但拿不到时会按失败处理而不是跳过；
范围外的已有测试按“到期即可接管”编写。

## 时间上限怎么算

客户端配置：`connect_timeout=10`、`read_timeout=60`、`retries={"max_attempts": 2}`（共 3 次尝试）。

- 上限 `DELETE_ATTEMPT_BOUND` = 3 × 连接超时 + 读超时 = **90 秒**，与传给客户端的是同一对常量。
  连接超时还分别用于 TCP 连接、TLS 握手、发送请求体，单地址最坏 10 + 10 + 10 + 60。
- 没用整个调用的 3 × 90 秒加退避：租期 300 秒、每 100 秒续一次，健康持有者剩余最低约 200 秒，
  按整个调用要求会让正常清理停下。逐次尝试复查，不需要把尝试次数算进上限。

## 保留租约后的余量

- 每次尝试发出时剩余 > 90 秒，服务端最晚在 30 秒后收到，所以**从收到请求到租约到期至少还有 60 秒**（等于读超时）。
- 心跳正常时：调用期间心跳照常续租，作标记时剩余不低于约 200 秒，即客户端放弃之后服务端还有约 200 秒。
- 最差情形（心跳已停、发出时剩余刚过 90 秒）：客户端放弃时，连接各步都很快则还剩约 30 秒；
  三步都耗满超时则接近 0。
- 服务端处理时间没有文档给出的上界，超过上述余量仍可能出问题。

## 逐条要求

| 要求 | 做法 | 测试 |
| --- | --- | --- |
| 1 离线复现竞态，批量和逐个回退各一个 | 旧请求在途时接管，新持有者发布复用该对象的代次，旧请求随后完成；另测剩余恰好等于上限 | `test_audit_chrysanthemum_113.py::test_successor_generation_survives_stale_delete` |
| 2 时间不够就停、留到下轮、记录不丢 | 沿用清理已有的异常处理：`failures` 加 1、本轮停止，已确认的删除数保留，下一轮删完；这种情况照常释放租约 | `::test_short_lease_stops_and_leaves_rest_for_next_round` |
| 3 原行为不变 | 租期、续租间隔、接管条件未改；普通 `check()` 不受上限影响 | `::test_request_sent_with_enough_time_finishes_before_takeover`、`test_lease.py::test_delete_window_requires_more_than_the_margin`、`::test_healthy_heartbeat_always_leaves_room_for_a_delete` |
| 4 回归测试离线 | 内存假存储和假时钟 | `tests/regressions/test_audit_chrysanthemum_113.py` |
| 超时后释放：接管被拒，到期后可接管，旧请求落地后新代次能无缓存恢复 | 批量、逐个各一条 | `::test_unknown_delete_result_keeps_the_lease_until_expiry` |
| 删除在途时 Ctrl-C 或退出：同样保留租约 | `KeyboardInterrupt`、`SystemExit` × 批量、逐个 | `::test_unknown_delete_result_keeps_the_lease_until_expiry` |
| 结果明确时照常释放 | `OSError`、`PreconditionFailed` | `::test_delete_with_a_definite_outcome_still_releases` |
| 重试成功 / 重试被拒 / 首次发送前被拒 | moto，两种删除操作；并检查 `_delete_guard` 已复位 | `test_state_s3.py::test_sdk_delete_attempts_and_the_lease` |
| 保留后不续租、不释放，归属仍核对 | | `test_lease.py::test_kept_lease_is_neither_renewed_nor_released` |
| 读租约慢时检查不失真 | 读取时假时钟前进 | `test_lease.py::test_slow_lease_read_counts_against_the_delete_window` |
| `maintain` 的 check 带两个保护属性 | 缺了清理会静默失去保护 | `test_lease.py::test_maintain_check_always_carries_the_delete_protection` |

本任务开始前已有测试的断言没有改动。审查后把本任务自己新增的上限断言从 10 + 60 改为 3 × 10 + 60。

## 行为变化

- 时间不够或删除失败时清理报告 `failures=1`。仅清理模式和容量停止清理会按 `cleanup_failed` 类原因以失败退出；普通轮次照常发布。
- 保留租约后最长约 5 分钟内，下一轮会因“写入租约已占用”跳过。
- 重试成功后清理继续删，但不再续租；清理和其后的步骤须在到期前完成，否则停下。

## 后续建议

- 租约被有意保留时没有任何日志；重试成功后下一轮因“写入租约已占用”跳过，看不出原因。
  建议在收尾处记一条固定代码（`cloud.py` 不在本任务 scope）。

## 没覆盖的风险

- 服务端在客户端放弃后、租约到期后才执行该请求。
- 超时只限单步：域名解析出多个地址时每个地址各算一次连接超时，经代理还有额外握手，
  `read_timeout` 是单次读而非总时长；实际单次尝试可能超过 90 秒。
- 进程在检查与发送之间被挂起（休眠、虚拟机暂停）超过剩余时间。
- 依赖两台机器时钟大致一致（原租约机制同样依赖）。
- 只验证了假存储和 moto，没有访问 R2。
