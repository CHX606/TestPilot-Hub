# 部署

一台 Linux 服务器，一条命令：

```bash
git clone <仓库地址> testpilot && cd testpilot
bash deploy/start.sh
```

第一次会问大模型的地址、密钥、名称和域名，然后自动打包并启动，建好管理员账号，最后打印网址和初始密码（只显示一次）。同事不用装任何东西：在“账号管理”里点“邀请同事”，把链接发过去，自己设密码就能用。

刚部署好时测的是自带的演示应用，可以先试；接入自己的系统在“运行环境”里做。

## 服务器要求

- 装好 Docker 和 Docker Compose，当前用户能运行 `docker`；
- 建议 4 核、8 GB 内存、40 GB 硬盘以上（知识库检索和浏览器比较占内存）；
- 能访问到要测的系统：测内网系统就部署在内网；
- 有域名的话先把它解析到这台服务器，并放行 80 和 443 端口，HTTPS 证书会自动申请和续期；没有域名时网页不加密，只适合内网或临时试用。

## 日常操作

| 要做什么 | 命令 |
|---|---|
| 更新到新版本 | `git pull && bash deploy/start.sh`（数据保留；正在跑的“找 bug”会中断，重新开始即可） |
| 改配置 | 编辑 `deploy/.env`，再运行 `bash deploy/start.sh` |
| 看日志 | `docker compose -f deploy/docker-compose.yml logs -f app` |
| 停止 | `docker compose -f deploy/docker-compose.yml down`（**不要加 `-v`**，那会删掉全部数据） |

服务器重启后会自动启动。公司统一登录等其他设置见仓库根目录的 `.env.example`，把需要的行加到 `deploy/.env`。

国内服务器下载慢时，第一次运行前设好镜像：

```bash
export PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple NPM_REGISTRY=https://registry.npmmirror.com
```

## 让知识库检索更准（可选）

精排模型有 587 MB，没有随代码一起分发，默认不启用。同一套 88 个问题上：不启用时正确资料排第一的占 64%，启用后约 74%；前五条里能找到的分别是 94% 和约 98%。启用后每次检索多花 2 秒左右。

有这个模型（`BAAI/bge-reranker-v2-m3` 导出的 ONNX INT8 版本）时，把整个文件夹放到 `deploy/models/bge-reranker-v2-m3-onnx`，在 `deploy/.env` 里改成 `RERANKER_BACKEND=onnx`，再加一行 `RERANKER_ONNX_FILE=onnx/model_qint8_avx512.onnx`，重新运行 `bash deploy/start.sh`。

## 备份与恢复

**数据不会自动备份**，请放进定时任务。账号、测试、找到的问题在 `data` 里，上传的资料在 `search` 里，两个要一起备份。备份时会停几十秒：

```bash
cd deploy
docker compose stop app opensearch
docker run --rm -v testpilot_data:/data -v testpilot_search:/search -v "$PWD/backups:/out" alpine \
  tar czf "/out/testpilot-$(date +%F).tar.gz" /data /search
docker compose start opensearch app
```

恢复到新机器：放好代码、`deploy/.env` 和备份文件，然后

```bash
cd deploy
docker run --rm -v testpilot_data:/data -v testpilot_search:/search -v "$PWD/backups:/in" alpine tar xzf /in/备份文件.tar.gz -C /
cd .. && bash deploy/start.sh
```

备份文件里有测试账号的令牌和密码，按密码的标准保管。

## 常见问题

**提示“防火墙拦住了容器之间的通信”**：多见于同时装了两套防火墙规则（`iptables-legacy` 和 `nftables`），或 ufw、firewalld 默认禁止转发的机器。先看是哪一套在拦：

```bash
sudo iptables-legacy -S FORWARD | head -1    # 显示 -P FORWARD DROP 就是这一套在拦
sudo iptables -S FORWARD | head -1
```

然后只给本平台的容器网络放行（下面以 `iptables-legacy` 为例），再运行 `bash deploy/start.sh`：

```bash
br=br-$(sudo docker network inspect -f '{{slice .Id 0 12}}' testpilot_default)
sudo iptables-legacy -I FORWARD -i "$br" -j ACCEPT
sudo iptables-legacy -I FORWARD -o "$br" -j ACCEPT
```

这样加的规则重启机器后会消失，长期使用要按系统的方式保存（比如装 `iptables-persistent`）。

**测网页时提示登录不了**：“运行环境”里的网页地址要填平时登录用的那个网址；账号要能只用账号密码登录，不能带验证码或短信验证。
