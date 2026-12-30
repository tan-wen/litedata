# LiteData 单机最小部署

面向业务量较小、能接受单机维护窗口和备份恢复的环境。常驻服务为平台、MySQL 8.4.11、Doris 4.1.3 FE、Doris 4.1.3 BE 和 DolphinScheduler 3.4.0 Standalone（含 DataX）。不创建演示库、演示任务或业务表。单 FE、单 BE、单副本存在单点故障。

**旧版升级前请先看这里。** 旧版单容器把 FE 和 BE 登记在 `127.0.0.1`。拆分后节点地址变化，不能直接挂载旧版 Doris 数据目录启动。已有数据时先停调度并等待任务结束，完整备份原目录，保留可回退的旧环境。在独立目录建新集群，通过经演练的 Doris 备份恢复或逻辑导出导入迁移表和数据，保留平台和调度元数据库、加密密钥及项目令牌的一致性，核对行数、水位和任务后切换。旧环境不得同时调度。启动检查发现旧目录或地址变化会停止，切勿删除元数据或伪造节点记录来跳过检查。

## 启动

使用 Linux x86_64 和 Docker Compose v2.20+。将完整的 `minimal/` 目录放在本地 SSD。首次启动需能拉取基础镜像并访问 Ubuntu 软件源，服务器无需安装 Java、Maven 或 Python。上线前按 [Doris 主机环境检查](https://doris.apache.org/docs/4.x/install/preparation/env-checking/) 核对时钟、Swap 和内核参数，建议 `vm.max_map_count` 至少为 2000000。部署脚本不修改宿主机。

首次启动前确认 Docker 的 `172.29.81.0/24` 与内网、VPN 及其他 Docker 网络不冲突。需要调整时在目录的私有 `.env` 中设置前三段，例如 `DORIS_NET_PREFIX=172.30.77`。FE 固定使用 `.10`，BE 使用 `.11`。首次初始化后保持该值不变，冷备份时一并保存自定义的 `.env`。

在 `compose.yaml` 所在目录运行

```sh
docker compose up -d
docker compose ps -a
```

等五个常驻服务显示 `healthy` 后访问 <http://127.0.0.1:18080>。管理员账号为 `admin`，初始密码在宿主机 `data/secrets/credentials.json` 的 `PLATFORM_ADMIN_PASSWORD` 字段。仅限管理员在本机查看，勿复制或发送整个文件。

默认只向宿主机回环地址发布平台端口。远程管理可通过 SSH 转发 `ssh -L 18080:127.0.0.1:18080 user@server`。在反向代理后部署时可通过环境变量 `PLATFORM_BIND` 和 `PLATFORM_PORT` 调整监听地址和端口。正式对外使用时在代理上启用 HTTPS 并设置 `COOKIE_SECURE=true`。默认不发布数据库、调度器和 Doris 的端口。

### 临时映射基础服务端口

将 `compose.ports.yaml` 放在 `compose.yaml` 旁边。它是可选的，普通启动不会加载。映射固定绑定宿主机 `127.0.0.1`，不继承 `PLATFORM_BIND`。端口冲突时在 `.env` 覆盖下表变量，容器内的连接地址、账号权限和 Doris 节点地址不变。

| 用途 | 宿主机 → 容器 | 宿主机端口变量 |
| --- | --- | --- |
| MySQL 元数据库 | 13306 → 3306 | `MYSQL_PORT` |
| Doris FE SQL（MySQL 协议） | 9030 → 9030 | `DORIS_FE_MYSQL_PORT` |
| Doris FE HTTP | 8030 → 8030 | `DORIS_FE_HTTP_PORT` |
| Doris BE HTTP | 8040 → 8040 | `DORIS_BE_HTTP_PORT` |
| DolphinScheduler Web / API | 12345 → 12345 | `DOLPHINSCHEDULER_PORT` |

已有部署启用或撤销映射均需重新创建相关容器，会短暂中断服务。先暂停调度、等待任务结束，在维护窗口确认宿主机端口空闲和镜像齐全。以下命令在原 minimal 目录执行，保留 `.env`、`data/` 和 `log/`，无需重新构建或下载镜像：

```sh
docker compose -f compose.yaml -f compose.ports.yaml config --quiet
docker compose -f compose.yaml -f compose.ports.yaml up -d --no-build --pull never
docker compose -f compose.yaml -f compose.ports.yaml ps -a
```

等待五个常驻服务 `healthy`，再用宿主机上的数据库客户端连接 `127.0.0.1` 和对应端口，使用已有授权账号（MySQL 的 `root` 限容器内本地访问）。默认端口下可验证：

```sh
curl -fsS http://127.0.0.1:8030/api/health
curl -fsS http://127.0.0.1:8040/api/health
curl -fsS http://127.0.0.1:12345/dolphinscheduler/actuator/health
```

远程排查通过 SSH 转发，按需选择端口，例如 `ssh -N -L 13306:127.0.0.1:13306 -L 9030:127.0.0.1:9030 -L 12345:127.0.0.1:12345 user@server`。Docker Engine 28 之前的版本还应通过网络访问控制隔离同一二层网络上的其他主机。映射不会改写 Doris Stream Load 从 FE 重定向到 BE 的内网地址，外部客户端不一定可直接跟随跳转。

排查期间再次执行 `up` 时沿用两个 `-f`。排查结束后按同样的停调度要求，运行 `docker compose -f compose.yaml up -d --no-build --pull never` 撤销映射，再确认服务健康并恢复调度。仅 `restart` 不会更新端口映射。

## 8 核、32 GiB 内存、500 GB SSD 的起步配置

| 服务 | CPU 上限 | 容器内存上限 | 运行参数 |
| --- | ---: | ---: | --- |
| `platform` | 2 | 2 GiB | JVM 512 MiB～1 GiB，数据库连接池上限 10，Tomcat 最多 60 个工作线程 |
| `mysql` | 1 | 3 GiB | InnoDB 缓冲池 1536 MiB，redo 512 MiB，最多 100 个连接，提交刷盘，binlog 保留 7 天 |
| `doris-fe` | 2 | 3 GiB | JVM 堆 2 GiB，最多 256 个连接 |
| `doris-be` | 4 | 11 GiB | BE 进程内存预算 9 GiB，内嵌 JVM 堆 512 MiB，单盘最多 2 个 Compaction 任务 |
| `dolphinscheduler` | 3 | 6 GiB | 调度 JVM 512 MiB～2 GiB，Master 并发工作流保护阈值 8，Worker 物理任务线程 2，每个 DataX 进程堆 1 GiB、2 通道 |

CPU 上限相加为 12 核，各服务共享 8 核。常驻容器内存上限合计 25 GiB，约留 7 GiB 给宿主机和缓存。两个初始化任务各限制 1 核、256 MiB。建议大表首次全量错峰串行，日常增量先从 1～2 个并发任务开始，按数据规模实测调整。调度器保留负载保护。

500 GB 共用一块盘时先把 BE 实际数据控制在约 230 GB，给系统、镜像、MySQL、日志和临时文件预留约 120 GB，保持约 150 GB 空闲。建议磁盘使用率达到 70% 时告警。FE 高水位设为 75% 或剩余不足 100 GiB，FE 和 BE 的洪水位设为使用率超过 85% 且剩余不足 64 GiB，达到后可能拒绝写入或修复。详见 [Doris 磁盘容量管理](https://doris.apache.org/docs/4.x/admin-manual/maint-monitor/disk-capacity/)。这些是规划值和保护阈值，未对宿主机目录做硬配额。备份保存到另一台主机或对象存储。

两个 Doris 服务使用相同的 `apache/doris:all-in-one-4.1.3` 镜像。`config/doris.sh` 分别运行发行包内的 FE、BE 启动程序，去除镜像附加的集成测试参数，并分别加载 `config/fe.conf`、`config/be.conf`。官方将 [All-in-One 默认部署](https://doris.apache.org/community/developer-guide/all-in-one-image/) 定位于测试和开发。本方案低于官方生产硬件推荐，正式上线前应按业务负载验证同步、查询、备份和恢复。

## 初始化与持久化

- `prepare` 在首次启动时随机生成各服务的密码、平台加密密钥和内部令牌。它和 `engine-init` 完成后显示 `Exited (0)` 属于正常现象。
- MySQL 空目录首次启动时创建 `platform` 和 `dolphinscheduler` 两个库，使用独立账号。调度建表 SQL 位于 `config/mysql/generated/dolphinscheduler_mysql.sql`，由 `config/mysql/init.sh` 调用。平台表由 `litedata.jar` 内的 Flyway 迁移维护。
- `engine-init` 通过 `doris-fe:9030` 注册固定 BE 的 9050 心跳端口，等待其 `Alive=true` 后创建 `warehouse`、读写账号、调度项目及令牌，再启动平台。重复启动会校验并复用已有项目与令牌。节点地址记录在 `data/secrets/doris-nodes.json`。
- JDBC 连接 FE 的 9030 端口。DataX 向 `doris-fe:8030` 发起 Stream Load，随后连接 FE 选出的 BE 的 8040 端口。平台建表显式设置副本数，单 BE 时选 1。手写 SQL 建表也需明确指定 `PROPERTIES ("replication_num"="1")`。
- `config/application.yml` 保存平台配置，`config/engine/` 提供调度镜像构建文件、插件及执行脚本。SQL 节点使用只读挂载的 `config/engine/generated/run_sql_task.py`，由打包脚本从 `deploy/dolphinscheduler/run_sql_task.py` 生成。离线更新时先确认无运行或即将触发的任务，替换脚本后执行 `docker compose up -d --no-deps --force-recreate --no-build --pull never dolphinscheduler`（已启用端口映射时沿用两个 `-f`）。其他镜像内运行文件变更仍需重建镜像。
- 新执行的 SQL 节点失败后，在运行实例中选择该节点查看日志。按失败阶段、运行编号和错误码排查，日志不会回显 SQL 原文、异常全文或源数据行。若提示写入结果不确定，请先核对 Doris 和平台运行记录，不要直接重跑或解锁。
- `data/mysql/` 存放元数据库，`data/doris/{fe,be}/` 分别保存元数据和表数据，`data/scheduler/` 保存任务目录和资源。`data/secrets/` 保存私密配置，须限制宿主机访问权限。请勿手动替换加密密钥，否则已保存的数据源密码无法解密。

## 日志与清理

首次启动自动创建以下目录。日志可能包含业务信息，请限制访问并按需单独备份。各项限制按文件类型分别计算。

| 宿主机目录 | 日志 | 滚动和清理策略 |
| --- | --- | --- |
| `log/platform/` | `litedata.log` | Logback 按天或 20 MB 归档并压缩，最多保留 7 天，归档合计上限 200 MB |
| `log/mysql/` | `error.log` | 每分钟检查，达到 20 MiB 后重开错误日志，保留最近 5 份归档。供数据库恢复使用的 binlog 仍由 MySQL 管理 |
| `log/doris/fe/`、`log/doris/be/` | FE 系统、审计日志及 BE 运行日志 | Doris 按 20 MB 轮转，保留数配置为 5，FE 系统及审计日志另设 7 天过期。GC 日志由 JVM 轮转，启动输出及 JNI 日志每分钟检查，达到 20 MiB 时归档，保留 5 份 |
| `log/dolphinscheduler/` | `dolphinscheduler-standalone.log` 和各任务日志 | 主日志按小时或 20 MB 归档，最多保留 168 小时，归档合计上限 200 MB。每小时清理子目录中 7 天未写入的任务日志 |

五个常驻容器的标准输出和错误输出还可通过 `docker compose logs --tail 100` 查看，Docker 为每个容器保留最多 3 个 20 MB 的日志文件。日志清理由各服务内部完成，无需另配宿主机定时任务。

## 维护

先暂停调度并等运行中的任务结束，再用 `docker compose down` 停机。冷备份整个 `data/`（含 `secrets/`）、`config/`、`compose.yaml` 和 JAR，保留属主和权限。恢复后仍使用 `docker compose up -d`。不要将已经启动过的目录作为新安装包分发。

调度令牌有效期为 365 天，过期时间记录在 `data/secrets/engine.json` 的 `expiresAt` 字段。到期前在维护窗口停机，妥善移走该文件并保留 `credentials.json`，再次启动会签发新令牌。按需在调度端撤销旧令牌。

初始化失败可先看 `docker compose logs prepare engine-init`。启动成功后若任务持续等待，检查宿主机可用内存和 `log/dolphinscheduler/` 中的负载保护提示。单机共享资源，服务健康只代表进程就绪，实际并发需按负载验证。

## 后续跨主机增加 BE

建议保留原 BE，在两台不同宿主机各加一个存储型 BE，形成 3 BE、每个分片 3 副本。三个副本按默认多数派写入时可容忍一个 BE 离线。仅有两个副本时默认写入仍需要两份确认。单 FE、单 MySQL 以及平台所在主机仍是单点，主机级高可用还需考虑三个投票 FE 和元数据库容灾。副本会同步误删和错误写入，需要独立的异机备份和恢复演练。

1. **先规划网络。** 当前 [Docker bridge](https://docs.docker.com/engine/network/drivers/bridge/) 仅覆盖本机。跨主机需打通各节点实际登记地址的双向路由，例如为每台主机使用不重叠的可路由子网。保留原节点地址，或单独规划迁移。只映射新 BE 的 9050 端口无法满足数据传输要求。按内网来源放行 FE 的 SQL/HTTP（9030、8030）和节点 RPC（9020）、BE 的心跳/服务/BRPC/HTTP（9050、9060、8060、8040）。扩展 FE 时还需 FE 间的 9010。特别检查调度容器到每个 BE 的 8040 能否直连，避免 Stream Load 重定向失败。不要向公网开放这些端口。
2. **逐台加节点。** 新主机只运行 BE，使用匹配版本、独立空数据盘和独立日志目录。给每个节点稳定可达的地址，`priority_networks` 须选中该地址，保留 `tag.location.default` 和 `mix` 角色。不要直接复制整套 Compose 到另一台机器启动，也不要复用原 BE 的数据目录。用管理员账号在现有 FE 执行 [ADD BACKEND](https://doris.apache.org/docs/4.x/sql-manual/sql-statements/cluster-management/instance-management/ADD-BACKEND/)，下面的 IP 仅为示例。

   ```sql
   ALTER SYSTEM ADD BACKEND "10.20.0.12:9050", "10.20.0.13:9050";
   SHOW BACKENDS;
   ```

3. **确认三个 BE 均为 Alive，预估每台磁盘空间后分批增加副本。** 新增 BE 会使现有分片有机会重新分布，原表的单副本策略仍然保留。先备份并选一张小表验证，再按 [Doris 修改表属性](https://doris.apache.org/docs/4.x/sql-manual/sql-statements/table-and-view/table/ALTER-TABLE-PROPERTY/) 操作。下列两组语句分别适用于非分区表和普通分区表，表名需替换。若有动态分区，还要核对动态分区副本策略。

   ```sql
   ALTER TABLE warehouse.orders SET ("replication_num" = "3");

   ALTER TABLE warehouse.orders_by_day SET ("default.replication_num" = "3");
   ALTER TABLE warehouse.orders_by_day MODIFY PARTITION (*) SET ("replication_num" = "3");
   ```

4. **等待后台复制完成。** 用 `SHOW REPLICA STATUS FROM warehouse.orders` 检查每个 Tablet 在三个不同 BackendId 上都有正常副本，核对行数与关键汇总值。更新 LiteData 对应模型的副本配置并重新核对物理结构。新建模型、自动 ODS 和后续分区也要明确选择三副本。单个分片的三个副本各占一份空间，三台同容量 BE 配三副本不能按三倍可用数据容量规划。

## 从源码生成部署包

仅源码仓库需要这一步。使用 JDK 25、Python 3.10+ 和 Docker，在仓库根目录执行 `python3 deploy/package_minimal.py`（Windows 使用 `py -3 deploy/package_minimal.py`）。脚本构建并校验平台和引擎，填充 `deploy/minimal/` 中未入库的 JAR、运行文件和初始化 SQL，同时生成 `output/litedata-minimal.zip`。压缩包只包含指定的交付文件及空 `data/`、`log/` 目录。
