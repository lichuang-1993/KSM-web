# ksm-web 项目协作规则

## 项目边界

- 用中文沟通。工作台使用 Python 标准库服务和原生 HTML、CSS、JavaScript。
- `app.py` 提供本机 HTTP 接口，`cli_contract.py` 映射允许的命令与参数，`gateway.py` 管理 CLI 子进程、会话与预览，`public/` 提供界面。
- 通过 `KSM_CLI_PATH` 调用 `kd-ksm-mac/dist/kd-ksm.pyz`。KSM 会话、业务请求及回执核验由 CLI 管理。网页 HTTP 参数与示例维护在本项目的 `接口文档.md`，CLI 命令在 `kd-ksm-mac/README.md`。[网页接口文档](接口文档.md) · [KSM CLI 使用说明](kd-ksm-mac/README.md) · [运行说明](README.md)

## 工单与表单

- 「我的反馈」按 KSM 原列表读取未提交、已提交、补充资料和已退回。「工单列表」和「我的反馈」各自选择操作账号，搜索、翻页和详情沿用所选账号，详情跳转办理表单时带入该账号。无编号草稿显示为「未编号」，已编号记录走查看接口并核对身份。未提交、补充资料和已退回的新增视图用于查看。
- 静态字段规则读取 CLI 的 `form-contract`。新建及关单联动使用 `create-defaults`、`close-defaults --options` 的 `visible_fields`、`required_fields` 和默认值。普通应用支持新建的处理意见、细分类型、处理方式可留空，处理完成时带出处理说明。
- 转派按原单序列号查目标产品，联动版本、模块和处理人，默认使用 `transfer-defaults` 的首位处理人并允许改选。上级变化清除对应下级。关单按 KSM 的 `final_step` 启用最终关单字段，并按当前分类、原因、服务项目及办理时限显示对应明细。
- 网页工单写入先预览，使用一次性预览 ID 绑定网页会话、操作账号与原命令。工单查询与联动使用表单所选账号。模块变更的目标处理人与执行变更的操作账号独立。超时或回执不明时查询原单后再决定是否重试。
- 外部模块变更使用私有 `.env` 的 `KSM_WEB_EXTERNAL_TOKEN` 鉴权。授权请求直接执行，姓名精确匹配授权名单，查无此人时用默认账号，同名或授权失效时返回冲突。查询与提交复用同一个操作账号选择规则。外部对接按完整工单编号在当前账号允许的办理范围内查找。目标目录按工单和上一级 ID 校验，省略目标处理人时取当前候选首位。提交沿用 CLI 的模块权限、领取校验和回执核对。

## 运行与验证

- 服务绑定本机回环地址，默认端口 `8863`。页面导航和 API 分别校验来源，API 保持命令与参数白名单。
- 用 `./start.sh` 后台启动，`./start.sh restart` 重启，`./stop.sh` 停止。启停按端口核对本项目进程和操作状态，启动成功以 `/api/health` 为准。服务关闭时等待已接收的 HTTP 请求完成。
- 服务器由 `kd-ksm-web.service` 和专用 Nginx 路由托管。设置 `KSM_WEB_PUBLIC_URL` 后，用同机 KBC 的登录接口核验账号。KBC 登录校验保护工作台及扫码管理，二维码与发起扫码的网页登录绑定。上线核对 HTTPS 子路径、两种鉴权、CLI 版本和服务器扫码入口。
- 账号名单和各自会话保存在 `data/session/`，可用 `KSM_WEB_DATA_DIR` 调整。扫描完成后用真实身份标识登记，同一身份更新原会话。发布保留会话目录及服务 `.env`，验证扫码、退出或换号使用隔离目录。发布包排除私有配置、Cookie、二维码、日志和业务文件。
- 使用仓库根目录的 Python 虚拟环境。构建 CLI 后，再用下面的命令回归工作台。

```sh
.venv/bin/python -B -m unittest discover -s tests -v
.venv/bin/python -B -m unittest discover -s kd-ksm-mac/tests -v
node --check public/app.js
node --check public/login.js
```

- 改动列表、选项或表单后，通过实际浏览器入口核对。真实业务验证以只读查询或预览为先，真实提交须有当次授权。
