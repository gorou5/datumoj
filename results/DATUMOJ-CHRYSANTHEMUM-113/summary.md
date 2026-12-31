# DATUMOJ-CHRYSANTHEMUM-113：旧持有者在途的删除请求不破坏新代次（#130）

## 选的修法：A（发请求前要求租约剩余时间大于时间上限），按每次 HTTP 尝试执行

- 清理里的每个删除请求发出前，要求 `现在 + 上限 < 租约到期时间`（`LeaseManager.require_remaining`）。
- S3 客户端的重试也要过同一道检查：在 botocore 的 `before-send.s3.DeleteObject(s)` 事件上复查，剩余不够就不发这次重试。
- 于是旧持有者发出的每个请求都在到期前结束，而别人最早到期时刻才能接管。不依赖 DELETE `If-Match`。

没选 B（接管时到期后再多等）：接管时间点会后移；`cloud.py`（本任务不改）在租约已到期但拿不到时会按失败处理而不是跳过；
范围外的已有测试按“到期即可接管”编写。

## 时间上限怎么算

客户端配置：`connect_timeout=10`、`read_timeout=60`、`retries={"max_attempts": 2}`（共 3 次尝试）。

- 上限 `DELETE_ATTEMPT_BOUND` = 单次尝试 = 10 + 60 = **70 秒**，与传给客户端的是同一对常量。
- 整个调用（含重试和退避）约 3 × 70 + 1 + 2 = 213 秒。没用这个数：租期 300 秒、每 100 秒续一次，
  健康持有者的剩余时间最低约 200 秒，按 213 秒要求会让正常清理每个续租周期末尾都停下。
  逐次尝试复查后，不需要把尝试次数和退避加进上限。
- 70 秒小于 200 秒，心跳正常时不会触发；心跳停了，剩余不足 70 秒就停止删除。

## 逐条要求

| 要求 | 做法 | 测试 |
| --- | --- | --- |
| 1 离线复现竞态，批量和逐个回退各一个 | 假时钟、假存储：旧请求在途时接管，新持有者发布复用该对象的代次，旧请求随后完成；另测剩余恰好等于上限 | `test_audit_chrysanthemum_113.py::test_successor_generation_survives_stale_delete`（bulk / single） |
| 2 时间不够就停、留到下轮、记录不丢 | 沿用清理已有的异常处理：`failures` 加 1、本轮停止，已确认的删除数保留，下一轮删完 | `::test_short_lease_stops_and_leaves_rest_for_next_round`（bulk / single） |
| 3 原行为不变 | 租期、续租、接管条件未改；普通 `check()` 不受上限影响 | `::test_request_sent_with_enough_time_finishes_before_takeover`、`test_lease.py::test_delete_window_requires_more_than_the_margin`、`::test_healthy_heartbeat_always_leaves_room_for_a_delete` |
| 4 回归测试离线 | 只用内存假存储和假时钟 | `tests/regressions/test_audit_chrysanthemum_113.py` |
| 时间上限与重试复查 | 见上 | `test_state_s3.py::test_delete_bound_matches_client_timeouts`、`::test_sdk_retry_rechecks_the_delete_window`（moto，两种删除操作） |

已有测试的断言没有改动，只在 `test_lease.py`、`test_state_s3.py` 里新增用例和对应的 import。

改代码前回归文件的结果：竞态 4 条和“时间不够” 2 条失败（对象被删）；“时间充足” 2 条通过。

## 行为变化

时间不够时清理报告 `failures=1`。仅清理模式和容量停止清理会因此按 `cleanup_failed` 类原因以失败退出；普通轮次照常发布。

## 没覆盖的风险

- `read_timeout` 是单次读写的超时，不是整个请求的总时长；响应极慢地分段返回、DNS 卡住时可能超过 70 秒。
- 客户端超时放弃之后，服务端仍可能稍后执行该请求；本轮失败后会释放租约，新持有者可以立即拿到。A、B 都无法从客户端排除。
- 进程在检查与发送之间被挂起（休眠、虚拟机暂停）超过剩余时间，仍可能发出过期请求。
- 依赖两台机器时钟大致一致（原租约机制同样依赖）。
- 只验证了假存储和 moto，没有访问 R2。
