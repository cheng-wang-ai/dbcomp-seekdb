# 本地性能评测入口（2026-11-14）

后续完整性能比较使用 `tests/local_performance.py`。旧的
`tests/benchmark_vector.py` 和 `.validation/optimization-*/score_*.py`
保留为历史诊断入口，原始结果不迁移、不覆盖。新旧资源窗口不同，不能直接拼接比较。
本工具不触发联网、镜像拉取、正式提测、代码提交或 Agent 材料修改。

## 运行

在本仓库根目录执行，先按项目 Dockerfile 构建实际提交镜像，并完整运行公开工具：

```sh
docker build -t minivectordb:local-check .
python3 protocol_check/run.py --image minivectordb:local-check --output .validation/public-local-check
python3 tests/test_local_performance.py
python3 tests/local_performance.py --image minivectordb:local-check \
  --output .validation/local-performance-candidate
```

比较两个锁定镜像时增加 `--baseline-image <本地参考镜像>`。默认运行三个完整轮次，
顺序为参考→候选、候选→参考、参考→候选；每轮分别测写入和查询。
输出目录必须是仓库内的新目录。没有参考镜像时仅输出原始 T/B/M，E 为 null。
需要宿主机 C/C++ 编译器、静态 C 链接支持、本地 Docker 及读取所创建容器 cgroup 的权限。
监督程序和独立 oracle 只编译到本次结果目录，数据库镜像、入口程序和源码不被修改。

自定义本地情景：复制 `tests/local_performance_config.json` 到仓库内，修改后用
`--config <路径>` 指定。支持均匀、正态、归一化正态和簇状四种本地分布；
`filter_selectivity` 可设为 0～1，覆盖空集合和少于 K 条的集合。
所有情景须事先确定并保留；不同情景的结果分别报告，不能挑选种子或平均成官方 E。

## 已对齐的公开要求

- 默认 10,000 条、128 维、1,000 次查询、K=10、单客户端、exact；每批 100 条多行
  INSERT，自动提交成功响应须代表持久化完成。恰好一半查询含普通列等值过滤。
- 使用实际镜像的默认 Entrypoint/Cmd，通过 JSONL 逐请求发送并等待响应；严格 JSON、
  主动 ready、请求 ID、成功状态、输出上限、请求/阶段超时及退出后额外输出均检查。
- 写入 T 只覆盖所有批次请求到响应；查询 T 覆盖完整正式序列，排除装载、建索引和预热。
- 各阶段使用全新容器、cgroup、数据目录，关闭 swap，/data 为唯一可写数据挂载；
  驱动在容器外。自定义驱动/数据库 CPU 集必须互不重叠；默认不绑单核。
- 数据库启动前采集 I/O 起点；B/M 窗口包含启动、查询数据装载、建索引、预热、测量、
  数据库退出和 syncfs。监督程序等待驱动采集最后计数后才退出，避免 cgroup 先被删除。
  B 只取所选数据设备的 rbytes+wbytes 增量，不累加堆叠设备；M 是完整 memory.peak，
  不能用 RSS 替代或减去装载峰值。OOM、同步失败、资源采集缺失不会当作零开销。
- 独立 C++ oracle 不引用数据库代码，对所有查询、所有过滤后记录计算存储 float32
  语义下的 double 欧氏距离，按距离和有符号主键排序。所有返回结果检查数量、唯一性、
  过滤、真实距离、排序和真值；exact 要求完整 ID 顺序一致。两组平均 Recall@K 分别
  ≥0.95，分母为 min(K,N)，空集合返回空结果且不参与召回平均。
- 性能计量结束后才在独立验证容器中读取同一数据目录，核对全部 ID、普通列、向量内容
  和记录数；每个镜像另有一次未计分的加载后强杀检查，验证已确认批次保留及未提交
  修改回滚。验证不与任何性能测量并发，也不计入性能容器资源。
- 本地参考镜像运行三轮后，每项基线取三轮中位数；候选每轮先计算完整 E，三轮 E 取
  中位数后 ROUND_HALF_UP 到六位。任一轮或持久性失败使整个实验无效，不替换失败轮。
  六项基线分别以 0.1/1/10 倍做 729 组敏感性分析，包含 I/O；不是概率或置信区间。
- 请求结果、计数原文、失败、配置、运行顺序、源码/工具/真值哈希和不可变镜像 ID 保存。
  工作树哈希仅用于溯源；镜像对应的源码须另由构建记录建立，不能仅靠旁边源码推断。

## 不能声称已复现的部分

1. 官方固定基线、参考实现、冻结生成器和完整性能驱动尚未取得。全部 E 均标为
   `LOCAL_SURROGATE_ONLY`，不计算官方排名分、不换算平台数千量级的 E。
2. 默认 2 CPU/2 GiB/128 PID 来自公开协议工具，性能配置尚未确认；准备/测量各 600 秒、
   收尾 120 秒、预热前 20 次、种子、分布及过滤选择率均是**本地假设**。
   官方只有“一半查询带过滤”，没有公开确认每个过滤集合保留一半记录。
3. 使用新容器和新目录，不操作宿主全局缓存，不等于官方冷缓存流程。验证容器同样会
   影响随后运行的主机缓存；顺序预先固定并报告，不能认为已消除缓存影响。
4. 数据目录默认位于现有文件系统。`io_device` 从 st_dev 和 sysfs 分区父设备解析，复杂设备映射须明确
   配置，无法确认时失败。所选设备可能与镜像/rootfs 共用，并非专用设备；文件系统
   的 cgroup 写回归属尚未由官方环境验证。syncfs 会同步整个文件系统，可能受其他
   写入影响。全部资源均包含小型静态监督程序开销。
5. 为隔离统计使用写入/查询两个容器，是本地实现选择；官方明确的是每轮独立容器，
   未明确要求两项拆容器。不能将这种选择写成官方强制规则。
6. `disk_limit_bytes` 只检查结束时已分配块，不覆盖运行期间峰值或硬磁盘配额；默认
   无磁盘/I/O 带宽限制。可设 io_read_bps/io_write_bps 限速，但实际官方值仍未知。
7. 进程强杀后同一文件系统及页缓存仍保留，监督进程随后 syncfs；这验证进程崩溃
   恢复，不能证明断电安全，也不能独立证明数据库提交路径正确调用了 fsync。
8. 公开 20 例通过不等于正式 29 例准入。该工具不评价 conversation.json，也不证明
   官方总分提高；功能、性能和 Agent 材料仍须属于同一锁定提交。

## 来源与冲突

核对日：2026-11-14。

- [官方题面 3.2/3.3](https://oceanbase.yuque.com/org-wiki-obtech-vh7w9r/hc3pio/lg8enxlmwg69unt6)
- [官方算分规则](https://oceanbase.yuque.com/org-wiki-obtech-vh7w9r/hc3pio/dbf6uzmwsuupp7hn)
- [固定公开题包](https://github.com/oceanbase/seekdb/tree/f4d4e26653af823a7601668802f80e374ad6643c)
- [Linux cgroup v2](https://www.kernel.org/doc/html/latest/admin-guide/cgroup-v2.html)

题面旧的非 JSON 措辞与实际公开题包冲突，本工具遵守当前 STDIO_PROTOCOL.md 的 JSONL。
最终版本选择在题面、算分页、平台介绍中不一致，不在本地工具中猜测或自动选择正式版本。
