# 云客服工单工作台

`ksm-web` 是 `kd-ksm.pyz` 的云客服工单工作台。Python 标准库提供 HTTP 服务，前端为 HTML、CSS 和 JavaScript。页面直接调用 CLI，CLI 负责云客服会话、接口校验和工单回执。

## 本机运行

需要 Python 3.11 或更高版本。本仓库包含 KSM CLI 0.4.2 的源码，从仓库根目录构建。工作台在 `data/session/` 保存网页专用会话。

```sh
python3 -m venv .venv
.venv/bin/python kd-ksm-mac/build.py
./start.sh
```

`./start.sh` 在后台启动工作台，已运行时会显示当前地址。用 `./start.sh restart` 重启并读取当前配置，用 `./stop.sh` 停止。工作台有 CLI 操作在运行时，等操作结束后再关闭或重启。

后台脚本面向 macOS，需要 `screen`、`shlock` 和 `lsof`，启动时使用项目的 `.venv`。在其他支持的平台，可通过 `.venv/bin/python -B app.py` 前台运行。日志在 `data/run/ksm-web-<端口>.log`。自定义端口时，启动、重启和关闭须使用同一个 `KSM_WEB_PORT`。

进入侧栏「授权列表」可查看已授权用户和切换默认处理人。点击「批量检查授权」可一次检查全部账号，查看进度和结果汇总。点击「新增授权」后，让需要办理工单的人员用自己的云之家账号扫码。授权失效时，可在对应账号所在行点击「重新授权」。二维码弹窗会显示目标账号，由该账号本人扫码确认后，原位恢复授权。首个识别到的授权账号设为默认。重启后保留账号与云客服会话，操作预览及服务器网页登录需要重新建立。[本机工作台](http://127.0.0.1:8863/)

| 环境变量 | 默认值和用途 |
| --- | --- |
| `KSM_WEB_PORT` | `8863`。服务只绑定 `127.0.0.1`。 |
| `KSM_CLI_PATH` | `kd-ksm-mac/dist/kd-ksm.pyz`。指定其他本机发布包时使用绝对路径。 |
| `KSM_WEB_DATA_DIR` | 本项目的 `data/`，保存网页专用 CLI 会话。 |

## 服务器运行

`deploy/` 提供 systemd 和 Nginx 配置模板。示例把程序、虚拟环境和构建后的 CLI 保存在 `/opt/ksm-web/`，以 `ksmweb` 用户运行。服务绑定 `127.0.0.1:18863`，由 Nginx 代理 `/ontology/ksm/`。安装前按实际部署修改服务用户、路径和 HTTPS 域名。

`KSM_WEB_PUBLIC_URL` 使用带结尾斜杠的完整 HTTPS 地址。设置后，网页用同机 KBC 控制台的 `/api/access` 核验账号密码，端口由 `KSM_WEB_KBC_PORT` 指定，默认 `18783`。退出工作台会结束当前网页登录。已授权账号共享给有工作台访问权限的人员。不同网页登录可各自发起扫码。升级后可先检查原有授权，能识别姓名和账号时会加入名单，否则可继续使用原会话并重新扫码登记姓名。更新时保留服务器的 `data/session/`。

| 操作 | 命令 |
| --- | --- |
| 启动并启用开机自启 | `sudo systemctl enable --now kd-ksm-web.service` |
| 重启 | `sudo systemctl restart kd-ksm-web.service` |
| 停止 | `sudo systemctl stop kd-ksm-web.service` |
| 查看状态与日志 | `systemctl status kd-ksm-web.service`、`sudo journalctl -u kd-ksm-web.service -n 80` |

安装或更换服务单元后执行 `sudo systemctl daemon-reload`。Nginx 加载配置前先运行 `sudo nginx -t`。健康检查为 `GET https://ksm.example.com/ontology/ksm/api/health`，工单 API 及扫码二维码需有效的 KSM 网页会话。

## 外部模块变更

外部调用采用 Bearer 令牌。将生成的令牌写入服务目录的私有 `.env`，例如 `/opt/ksm-web/.env`。可用 `openssl rand -hex 32` 生成，文件权限设为 `0600`。重启服务后生效。空值时停用该接口。

```dotenv
KSM_WEB_EXTERNAL_TOKEN=替换为生成的令牌
```

外部调用方可以先查产品、版本、模块和候选处理人，再提交变更。在侧栏「授权列表」查看和切换默认处理人。[外部接口地址、参数和示例](接口文档.md#外部模块变更)

## 请求日志

工作台按北京时间创建 `log/yyyy-MM-dd/info.log` 和 `log/yyyy-MM-dd/error.log`，每行是一个 JSON 事件。`info.log` 记录请求开始、上游调用和最终结果，`error.log` 同时收录失败事件。日志目录和文件权限分别为 `0700` 和 `0600`。

用响应头的 `X-Request-ID` 查找日志中的 `request_id`，可定位请求地址、发起账号、实际操作账号、参数、HTTP 状态、耗时、返回和失败原因。外部调用可查看请求指定的操作人及是否回退到默认账号。上游 JSON 返回保留脱敏内容和摘要，HTML 与二维码只记录类型、状态和大小。令牌、票据、密码、Cookie、预览 ID、工单问题描述及联系方式会脱敏。较长字段和列表会截取，并标明省略内容。升级时保留 `log/`。

## 验证 CLI

1. 在「工单列表」搜索区选择「操作账号」。当前视图、编号查询、翻页和详情均按此账号读取。从详情进入模块变更或关单时会带入该账号。
2. 「我的反馈」可单独选择操作账号，查看该账号未提交、已提交、补充资料和已退回的反馈。无编号草稿显示为「未编号」，已编号工单可按编号查询和查看详情。两个页面初始使用默认账号。
3. 在「新建工单」确认公司、序列号和联系信息。表单根据公司和序列号显示「产品、版本、模块」或「序列号模块」。普通应用支持的处理意见、细分类型、处理方式可留空。选「处理完成」会出现必填处理说明和可选关单原因。专业服务类原因会联动服务类型和工作量。选项弹窗支持搜索和翻页。
4. 从详情进入「模块变更」或「关闭工单」，也可自行输入编号并点「读取原单」。模块变更带出原单产品与版本，允许改选 KSM 许可的目标。选择目标模块后默认选第一位处理人，可以改选。关单按原单节点及选定的细分和处理方式查询最终环节。最终环节带出原因、功能点、分类和处理说明，并按选择带出分类明细、专业服务或服务项目使用次数。超时场景带出延时说明。
5. 「选项查询」可运行任一已接入的 `options` 查询。根据页面字段填入上一级选项的 ID，勾选「读取全部结果」相当于 `--all`。
6. 新建、模块变更与指派、关闭均可选择「操作账号」。原单、联动选项、预览和提交均由所选账号处理。模块变更的「目标处理人」指变更后的接单人。确认弹窗显示实际操作账号。确认后，服务向 CLI 添加 `--apply` 并提交一次。回执未确认时，先回到工单列表核对原单状态。

接口与开发约定见 [网页接口文档](接口文档.md)、[KSM CLI 使用说明](kd-ksm-mac/README.md) 和 [项目规则](AGENTS.md)。

右侧「CLI 回执」显示实际运行的命令、退出码、耗时和返回 JSON。新建表单通过标准输入传给 CLI。回执留在当前浏览器页面内存，预览在服务端内存中保留 10 分钟并限用一次。

## 回归

测试使用本地 CLI 夹具覆盖账号隔离、预览账号绑定、外部鉴权及姓名回退。

```sh
.venv/bin/python -B -m unittest discover -s tests -v
.venv/bin/python -B -m unittest discover -s kd-ksm-mac/tests -v
node --check public/app.js
node --check public/login.js
```
