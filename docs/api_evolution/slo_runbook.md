# SLO 与 Runbook（一页版）

状态：方案稿 v1（2026-12-24），随阶段 1/5 落地后启用
定位：企业 SRE 实践的最小可行版本——先把「目标、余量、处置」写成文字，再谈自动化。

---

## 1. SLO（服务等级目标）

| 指标 | 目标 | 依据 |
|---|---|---|
| 可用性 | 月度 99%（错误预算 ≈ 7.2 小时停机/月） | 个人项目、单点部署、无值班；99.9% 需要多副本，成本不成比例 |
| 延迟 | 非流式 ask p90 < 35s；流式首字节 p90 < 25s | LLM 响应是主要耗时（6 次 LLM 调用的轮次），桶与阶段 1 `/metrics` 对齐 |
| 错误率 | 5xx < 1%（429 额度拒绝不计入） | 429 是设计行为不是故障 |

用法（错误预算思维）：

- 预算烧得快（一周用掉一半以上）→ 冻结非必要变更，先修稳定性。
- 预算充裕 → 可以放心做迁移/升级这类有风险的动作。
- 数据来源：阶段 1 的 `/metrics`（错误率、延迟分位）+ `data/turns/*.jsonl`（可用性
  的代理口径）；上线前没有精确测量时，这套数字是「约定」，不是测量结果。

## 2. Runbook（现象 → 定位 → 处置）

**API 无响应 / 502**
1. `docker compose ps` 看容器状态；`docker logs --tail 50 gameguide-api` 看最后输出。
2. 容器 Exited → 看 logs 里 traceback（常见：磁盘满写 quota 失败、向量库缺失）。
3. `docker compose restart api`；反复重启进循环时 `docker compose down` +
   `bash scripts/deploy/api.sh` 回退宿主机模式，再排障。

**健康但回答全变「知识库未找到」**
- 先怀疑向量库：`curl -s 127.0.0.1:8765/readyz` 的 `checks.vectors`；
  再核对 `games/<game>/vectorstore/` 是否存在、`index.pkl` 是否有 `language` 标签
  （AGENTS.md 血泪教训：漏标会被 filter 静默过滤光）。
- 若刚更新过库：进程 lru_cache 未失效，`docker compose restart api`。

**额度/限速异常（大量 429）**
- 看 `data/quota.json` 的日期与计数；时区必须是 CST（`docker compose exec api date +%Z`，
  UTC 会让额度在北京时间早 8 点重置）。
- 单 IP 突发：看 `docker logs` 的 access JSON 行，按 `ip` 字段聚合。

**内存爬升 / OOM**
- `docker stats --no-stream`：正常 RSS ≈754MB；持续 >1.2G 说明 lru_cache 驻留库过多
  或有泄漏。重启容器即恢复（FAISS 懒加载，重启代价低），再查是否同时驻留 3 个以上游戏库。

**磁盘将满**
- `df -h /data`；大头依次是：Docker 旧镜像（`docker image prune -f`）、
  `data/turns/*.jsonl`（无轮转策略，按归档脚本处理）、`api_server.log`（应已被
  8MB×3 轮转管住，若失控说明 `GAMEGUIDE_LOG_FILE` 没生效）。

**DeepSeek 大面积 429/超时**
- 上游问题，处置是降级不是修：确认阶段 3 的并发上限生效（`/api/status` 的
  `concurrency.waiting` 不爆表），必要时临时把 `max_concurrent_asks` 调小并重启。

**升级后行为异常**
- 回滚：`GAMEGUIDE_TAG=<上一个 short sha> docker compose up -d`，镜像 tag 即提交号，
  不需要 revert 代码；确认后把异常提交单独 revert。

## 3. 启用检查单

- [ ] `/metrics` 已上线（阶段 1），指标里能算出错误率与 p90。
- [ ] 告警暂不接：攒一个月 `/metrics` 数据后再定告警阈值（接 Grafana Cloud 免费档
  时一起做），避免拍脑袋阈值产生的告警噪声。
- [ ] 本文件每季度对照真实事故复盘一次，处置步骤与实际不符就改文档。
