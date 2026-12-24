# K8s 学习支线（不进生产部署路径）

状态：方案稿 v1（2026-12-24），独立小任务，不阻塞阶段 0–5
定位：生产部署维持单容器 compose（阶段 5，理由是 2C/3.6G 单机的真实约束）；
K8s 作为**学习支线**在 Mac 本地集群练手，复用 CI 推送到 GHCR 的同一个镜像。
「生产为什么不选 K8s」本身已经写在总纲 §1 与 §8，这份文档解决的是「怎么学到」。

---

## 1. 学习环境

Mac 本地三选一，推荐 **kind**（Docker in Docker，删集群即清理干净）：

| 工具 | 特点 | 适用 |
|---|---|---|
| kind | 纯容器跑集群节点，`kind create cluster` 一条命令 | 首选，练 Deployment/Service/Ingress 足够 |
| k3d | k3s 套 Docker，启动更快，自带 LoadBalancer | 想接近「轻量生产发行版」语义时 |
| minikube | 老牌，自带 addons（dashboard/metrics-server） | 想要开箱即用的 metrics-server 练 HPA 时 |

**红线：不在服务器上装 k3s/k8s**——3.6G 内存跑 API 已用 ~750MB，
控制面 + kubelet 会直接把服务挤死；学习需求不构成在生产线引入控制面的理由。

镜像来源：CI 构建的 `ghcr.io/weirdsnap/gameguide-api:<sha>`（阶段 2/5）。
kind 用 `kind load docker-image` 或集群内配 GHCR pull secret。

## 2. 概念映射（compose → K8s，学习的抓手）

| compose（阶段 5 现状） | K8s 对应 | 注意点 |
|---|---|---|
| `restart: unless-stopped` | Deployment 的 `restartPolicy: Always`（隐式） | K8s 里进程守护是控制面职责，不是容器属性 |
| `HEALTHCHECK` | `livenessProbe` → `/healthz` | 语义完全对应 |
| （无） | `readinessProbe` → `/readyz` | compose 没有的概念：未就绪不接流量 |
| （无） | `startupProbe` | 慢启动服务（模型加载）避免 liveness 误杀 |
| `stop_grace_period: 60s` | `terminationGracePeriodSeconds: 60` + preStop | 优雅退出语义平移 |
| `env_file: .env` | Secret（key）+ `envFrom` | DeepSeek key 这类机密 |
| `api_config.json` bind mount | ConfigMap | 非机密配置 |
| `data/`、`games/` bind mount | hostPath（单节点）/ PV+PVC | **状态是核心难点，见 §3** |
| `network_mode: host` | `hostNetwork: true`（反模式）→ NodePort/Ingress | K8s 里正确解法是 Service+Ingress，不是 host 网络 |
| Caddy 反代 + basic_auth | Ingress（nginx）+ auth annotations | 看板闸门可改用 NetworkPolicy/认证注解表达 |

## 3. 核心教学点：这个应用为什么「不云原生」

拿这个真实应用过一遍，比跑 nginx demo 学到的多得多，因为它的每个
「K8s 反模式」都有具体理由：

1. **有状态且状态在本地盘**：向量库（~GB 级 FAISS）、SQLite、turns JSONL 都是
   bind mount。K8s 语境下要么 hostPath（把 Pod 钉死在节点上），要么 PV/PVC
   （单机集群里没有真正的分布式存储）——所以 `replicas: 1`，`strategy: Recreate`
   而不是 RollingUpdate。**什么条件下能 RollingUpdate？**数据外置（对象存储放向量库、
   网络数据库替 SQLite）之后——这是「十二要素」最实在的一课。
2. **扩副本没意义反而有害**：每个副本加载 FAISS + embedding 模型 ≈800MB，
   且 SQLite 单写。HPA 按 CPU 扩容会原地 OOM。**正确的弹性信号是队列深度**
   （阶段 3 的 `ask_queue_waiting`），扩的是并发度（信号量）不是副本数——
   对应 K8s 里「vertical 思考 vs horizontal 思考」的判断。
3. **探针语义**：`/healthz` 给 liveness、`/readyz` 给 readiness 的拆分（阶段 1），
   在 K8s 里才能发挥完整价值——readiness 不通过时 endpoints 摘除、滚动更新等待
   就绪，compose 里没有对应物。慢启动（首次检索加载库）用 `startupProbe`
   兜住，避免 liveness 在加载期误杀。

## 4. 学习路径（每步半小时到两小时，产出为 `deploy/k8s/` 下的 manifest）

1. **跑起来**：`kind create cluster`；写 `deployment.yaml`（replicas: 1、
   Recreate、resources requests/limits、envFrom Secret/ConfigMap）+
   `service.yaml`（ClusterIP）。`kubectl port-forward` 验证 `/api/status`。
2. **探针三件套**：liveness `/healthz`、readiness `/readyz`、startupProbe
   （`failureThreshold` 给足模型加载时间）。故意把探针改坏看 K8s 的重启/摘流量行为。
3. **存储**：`pv.yaml`/`pvc.yaml`（local hostPath 类），理解 bound 生命周期；
   删除 Pod 验证数据还在。
4. **流量**：装 ingress-nginx（`kubectl apply` 官方 manifest），
   `ingress.yaml` 把 `api.local` 路由到 Service；对照 Caddy 的角色。
5. **升级与回滚**：改 image tag `kubectl rollout restart` / `rollout undo`，
   对照 compose 的 `GAMEGUIDE_TAG` 回滚——体会声明式控制面的差异。
6. **（进阶）打包**：用 Kustomize（`kustomization.yaml`，无需装 Helm）做
   base + overlay（local/prod 两份），理解配置复用。
7. **（进阶）HPA 讨论**：不真开（理由见 §3-2），写一段注释说明
   「如果要扩，信号应该是什么、瓶颈在哪」——这段注释本身就是产出。

## 5. 边界

- `deploy/k8s/` 是学习产物，**不参与任何部署**；阶段 5 的 compose 路径是唯一生产线。
- 不为 K8s 学习改动应用代码（探针端点阶段 1 已有，正好够用）。
- 服务器、CI 里不引入 K8s 任何组件；CI 可以加一个 `kubectl apply --dry-run=client`
  或 `kubeval`/`kubeconform` 的 manifest 校验步骤（可选，成本极低）。
- 学完的判断标准：能口头讲清 §3 的三条「为什么不云原生」+ §2 映射表里任意一行。
