# 云端 Compose 运行说明

此配置不影响默认免登录 SQLite 模式。需要 Docker Engine、Compose 2.24.4 或以上版本。真实域名、GCP、Firebase 和备份运维属于后续阶段；本地验收不需要创建云资源。

## 配置与启动

在仓库根目录执行：

```sh
umask 077
cp .env.cloud.example .env.cloud
chmod 600 .env.cloud
# 在私有文件中填值，不要提交或粘贴到日志。可用 openssl rand -hex 32 生成数据库密码。
npm run setup:api:cloud
storage/local/cloud-dev-venv/bin/python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'
docker compose --env-file .env.cloud -f docker-compose.prod.yml config --quiet
docker compose --env-file .env.cloud -f docker-compose.prod.yml up -d --build --wait
```

- `APP_DOMAIN` 是域名，不含 `https://`。生产仅通过 Caddy 发布 80/443（含 HTTP/3 的 443/UDP），由 Caddy 申请 TLS。`/api/*` 保留完整路径代理到 FastAPI，SSE 不做缓冲；其余路径交给 Web。Web 的 Next rewrite 保留供本地启动器使用。PostgreSQL、Redis、Web、API 和 Worker 均无宿主机端口；API 与 Worker 仍需访问公共 HTTPS 上游。
- `NEXT_PUBLIC_FIREBASE_*` 是 Firebase **Web 应用公开配置**，构建时进入浏览器包，变动后需重建 Web。Admin JSON 与 `FIREBASE_PROJECT_ID` 仅注入 API。数据库地址、主密钥和可选服务端凭证只注入需要它们的服务，不作为构建参数。把 `.env.cloud` 和密钥文件放在受控目录，不分享带展开变量的 Compose 输出或容器检查结果。稳定保存 `ENCRYPTION_MASTER_KEY`，丢失它会让原 BYOK 密文无法解密。
- PostgreSQL 就绪后，`migrate` 单次执行 `alembic upgrade head`；API 和 Worker 等它成功后才启动，并验证数据库已经到 Alembic head。升级前先备份数据库并安排停机；停止旧 API/Worker，再启动新版本。不要把迁移命令放进 API 或 Worker 的启动参数。不要对生产项目执行 `down -v`。
- Redis 开启 AOF，不主动淘汰队列或取消标志；请监控内存和失败任务。4 GB 主机上建议使用预构建镜像或在维护窗口构建，按实测调整 Worker 并发。

## 一次性本地验收

如果 Docker Desktop/BuildKit 在包含中文等非 ASCII 字符的仓库路径下报 `x-docker-expose-session-sharedkey`，请在路径只含 ASCII 字符的干净检出中构建，并将私有测试环境文件留在构建上下文之外。不要把实际账本、浏览器数据或凭证复制过去。

在仓库外建立空白测试目录，把绝对路径设为 `TEST_DIR`。准备 `stage5.env`：依据示例设置 `APP_DOMAIN=:80`、独立测试数据库密码及匹配的 `DATABASE_URL`、临时 Fernet 密钥、`CLOUD_API_IMAGE=stocklab-stage5-verify-api:local` 与合成 `FIREBASE_PROJECT_ID`；留空 Admin 凭证和真实上游密钥，不尝试真实登录。另建 `ports.yml`：

```yaml
services:
  caddy:
    ports: !override ['127.0.0.1:18080:80']
```

```sh
compose_test() {
  docker compose -p stocklab-stage5-verify --env-file "$TEST_DIR/stage5.env" \
    -f docker-compose.prod.yml -f "$TEST_DIR/ports.yml" "$@"
}
compose_test config --quiet
compose_test up -d --build --wait
compose_test ps -a
compose_test exec -T caddy caddy validate --config /etc/caddy/Caddyfile
compose_test exec -T api alembic current
compose_test exec -T api alembic upgrade head
compose_test exec -T worker arq --check app.worker.WorkerSettings
```

在 `http://127.0.0.1:18080` 验证登录页、安装清单、`/api/health`、`/api/meta`；匿名访问 `/api/trading-state` 应返回 401。用合成任务验证 ARQ 消费和取消状态持久化，不需要外部 LLM。验收完成后执行 `compose_test down -v --remove-orphans`，移除临时配置；这一清理命令**只用于上述临时项目**。

## 每日数据库备份（GCS）

在 GCE 安装 Google Cloud CLI，使用绑定到虚拟机的服务账号；在目标**私有** GCS 桶授予该账号桶级 `Storage Object Creator`（`roles/storage.objectCreator`）与 `Storage Object Viewer`（`roles/storage.objectViewer`），不需要分发服务账号密钥。`gcloud storage cp` 上传前需要检查目标路径/对象元信息，因此需要 Viewer 权限，但该账号仍然**没有任何删除或覆盖权限**。建议在桶上开启统一桶级访问、阻止公开访问，并设置 30 天生命周期规则。

用生产 Compose 的同一操作账号先手动试跑（下列桶名与路径须替换）：

```sh
GCS_BACKUP_URI=gs://your-private-bucket/daily /opt/stocklab/deploy/backup_db.sh
```

脚本默认在仓库根目录读取 Compose 配置和 `.env.cloud`，可通过 `PROJECT_DIR`、`COMPOSE_FILE`、`ENV_FILE` 覆盖。数据库名和用户名默认读取示例中的同名配置，也可设置 `POSTGRES_DB`、`POSTGRES_USER`；如果部署使用自定义 Compose 项目名，请同时设置相同的 `COMPOSE_PROJECT_NAME`。每次备份生成独立对象（`--if-generation-match=0`），不覆盖既有备份；脚本内已显式设置 `CLOUDSDK_STORAGE_PARALLEL_COMPOSITE_UPLOAD_ENABLED=false` 关闭并行分片上传，避免较大备份生成临时分片后因缺少对象删除权限导致上传失败。备份先校验压缩文件，随后上传并删除临时副本。备份含私有业务数据；应用的加密主密钥必须单独安全保管。

手动试跑成功并由有读取权限的人员确认对象后，用同一操作账号执行 `crontab -e`（按系统时区每天 03:00）：

```cron
PATH=/usr/local/bin:/usr/bin:/bin:/snap/bin
0 3 * * * GCS_BACKUP_URI=gs://your-private-bucket/daily /opt/stocklab/deploy/backup_db.sh
```

Ubuntu GCE 上通过 Snap 安装的 `gcloud` 位于 `/snap/bin`，cron 的 `PATH` 必须包含 `/snap/bin` 以同时找到 `docker` 和 `gcloud`，并建议重定向日志与配置失败告警。上线前，使用有读取权限的身份下载备份到受控目录，先用 `gzip -t` 校验，再恢复到**隔离的空数据库**并核对 Alembic 版本与合成记录；不要把演练恢复指向生产库。
