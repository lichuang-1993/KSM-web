# kd-ksm-mac

金蝶云客服「客户工单处理」CLI。支持查看工单、查询级联选项、新建、变更模块并指派、关单。操作权限由云客服判定。

## 构建与登录

在工作区根目录执行。构建会打包已有的云之家扫码模块，产物 `kd-ksm-mac/dist/kd-ksm.pyz` 可单独分发，运行需要 Python 3.11 或更高版本。

```sh
python3 -m venv .venv
source .venv/bin/activate
python kd-ksm-mac/build.py
python kd-ksm-mac/dist/kd-ksm.pyz --help
python kd-ksm-mac/dist/kd-ksm.pyz login
```

首次运行时，用云之家 App 扫码并确认。`status` 即时检查云客服会话，`logout` 清除本地 CLI 登录缓存。将 `--no-open` 放在子命令前可手动打开扫码图片。会话目录默认为 `~/Library/Application Support/kd-ksm/`，也可用 `KD_KSM_STATE_DIR` 指定。会话文件权限为 `0600`。

`login --json` 和 `status --json` 可读取当前云之家账号的标识和姓名。云之家身份资料不可用时返回空账号。将 `--no-scan` 放在子命令前可在后台使用，CLI 可用现有云之家会话续登，需扫码时返回会话失效。

## 查看工单

```sh
python kd-ksm-mac/dist/kd-ksm.pyz list
python kd-ksm-mac/dist/kd-ksm.pyz list --view available --page 2
python kd-ksm-mac/dist/kd-ksm.pyz list --view query --number D00000000-0000
python kd-ksm-mac/dist/kd-ksm.pyz show D00000000-0000
python kd-ksm-mac/dist/kd-ksm.pyz show D00000000-0000 --view submitted
```

| `--view` | 云客服页面 |
| --- | --- |
| `pending` | 我待处理的反馈，`list` 默认视图 |
| `available` | 我可处理的反馈 |
| `handled` | 我已处理的反馈 |
| `unsubmitted` | 我的反馈 · 未提交 |
| `submitted` | 我的反馈 · 已提交 |
| `supplement` | 我的反馈 · 补充资料 |
| `returned` | 我的反馈 · 已退回 |
| `watched` | 我关注的反馈 |
| `customers` | 我的客户反馈 |
| `query` | 反馈查询，`show` 默认视图 |

`list` 输出分页信息和 `items`，以 `--number` 按网页的编号搜索栏筛选。页面要求先搜索时，`needs_search` 为 `true`。未返回的总数和总页数为 `null`。未分配编号的草稿以空 `number` 返回。`show` 按完整编号查询，校验详情中的工单主键，输出主题、问题描述、状态及可见的客户和产品信息。

## 查询选项

`options` 输出选项名称 `name` 和标识 `id`。用 `--search` 搜关键字、`--page` 翻页、`--all` 获取当前条件的全部结果。下一级查询使用上一级返回的 ID。

```sh
python kd-ksm-mac/dist/kd-ksm.pyz options product --search 发票云 --all
python kd-ksm-mac/dist/kd-ksm.pyz options version --product-id 产品ID --all
python kd-ksm-mac/dist/kd-ksm.pyz options module --version-id 版本ID --search 开票 --all
python kd-ksm-mac/dist/kd-ksm.pyz options transfer-product --number 工单号 --all
python kd-ksm-mac/dist/kd-ksm.pyz options transfer-module --version-id 版本ID --all
python kd-ksm-mac/dist/kd-ksm.pyz options transfer-assignee --number 工单号 --product-id 产品ID --version-id 版本ID --module-id 原料模块ID --all
```

| 选项类型 | 依赖参数 |
| --- | --- |
| `customer` | 可按公司名称或客户编码搜索。 |
| `serial`、`project`、`product` | `--customer-id`，可沿用新建表单的当前客户。 |
| `transfer-product` | `--number` 和 `--view`，按原单序列号查询可选的目标产品。 |
| `version` | `--product-id`。 |
| `module`、`transfer-module` | `--version-id`。新建模块的原料 ID 为 `moduleId`，转派模块的原料 ID 为 `mid`。 |
| `transfer-assignee` | `--number`、`--product-id`、`--version-id`、`--module-id`。模块参数填目标模块的 `mid`。`--view` 默认为 `available`，本人待办可填 `pending`。 |
| `assignee` | `--number`，查看普通指派候选。 |
| `database`、`serial-module` | `--serial`。 |
| `system`、`flow-type`、`handling-result`、`priority` | 直接查询新建表单的选项。 |
| `deal-flow-type`、`deal-priority`、`deal-handling-result`、`cloud-type` | `--number` 和对应工单视图，读取当前有权限办理的工单表单。 |
| `subtype` | `--flow-type` 和 `--handling-result`，应用支持为 `4`，处理为 `1`，处理完成为 `2`。 |
| `method` | `--subtype-id`。关单时加 `--handling-result 2`，可用 `--node-code` 按办理节点过滤。 |
| `close-reason`、`close-service` | 原因直接查。专业服务类型按 `--product-id` 查询，序列号模块用 `--module-id` 和 `--customer-product-id`。 |
| `close-service-item` | `--number`、`--view`。查询原单可用的服务项目和剩余次数。 |
| `patch-code`、`patch-group` | 按关键词查补丁及补丁开发组。 |
| `function-point` | `--module-id` 填原料模块 ID。 |
| `problem-type`、`problem-detail` | 分类用 `--product-id`，明细用 `--problem-type-id`。 |

## 新建、转派和关单

三个写入命令默认预览，加入 `--apply` 后提交。每次处理一个工单。提交回执不明确时，先用 `list` 或 `show` 核对原单状态。

`create --input FILE` 读取 JSON，也支持 `--input -`。新建需要公司 `customer`、序列号 `serial`、流转类型 `flow_type`、联系人 `contact`、联系手机 `mobile`、联系邮件 `email`、主题 `title` 和问题描述 `description`。KSM 带出的默认值可直接沿用。用 `create-defaults [--customer 客户ID] [--serial 序列号]` 查询默认项和产品选择分支。内部客户等走 `product`、`version`、`module`，普通客户按序列号选择 `serial_module`。

普通应用支持新建可留空 `handling_result`（处理意见）、`subtype`（细分类型）和 `method`（处理方式）。选了「处理完成」时需填写 `opinion`（处理说明）。关单原因 `close_reason` 触发专业服务时，需填写 `service_type` 和正数 `work_days`。

```json
{
  "customer": "内部客户",
  "product": "金蝶发票云",
  "version": "金蝶发票云与EAS组合产品V5.0",
  "module": "KP开票-服务咨询-服务咨询",
  "flow_type": "应用支持",
  "title": "填写实际工单主题",
  "description": "填写实际工单描述"
}
```

项目号 `project`、联系电话 `phone`、紧急程度 `priority`、数据库 `database`、操作系统 `system` 可留空。境外手机号填写 `"overseas_mobile": "1"`。客户有多个序列号时通过 `options serial` 选定。需要确认服务余额的场景在 KSM 原页面办理。

```sh
python kd-ksm-mac/dist/kd-ksm.pyz create --input ticket.json
python kd-ksm-mac/dist/kd-ksm.pyz transfer 工单号 --product-id 产品ID --version-id 版本ID \
  --module 目标版本模块ID --assignee 处理人ID --reason '填写变更原因'
python kd-ksm-mac/dist/kd-ksm.pyz close 工单号 --subtype 其他 --method 指导解决 \
  --reason 未给方案-其他 --function-point 其他 --problem-type 信息咨询 \
  --problem-detail 信息咨询 --opinion '填写实际处理说明'
```

`transfer` 可选择原单序列号允许的目标产品和版本。`transfer-defaults 工单号` 读取原单的产品与版本。`--module` 填模块名称或 `transfer-module` 返回的 `id`，变更说明必填。处理人默认使用目标模块候选的第一位，`--assignee` 可指定其他候选。分开运行预览与提交时，可传入预览返回的 `assignee_id` 锁定人选。本人待办加 `--view pending`。如需领取「我可处理的反馈」中的工单，提交时指定 `--view available --claim --apply`。

`close-defaults 工单号 --options` 可列出当前细分及处理方式。加 `--subtype`、`--method` 可让 KSM 判断最终环节并带出关单字段。继续传 `--reason`、`--problem-type` 和 `--problem-detail` 可查联动候选、必填项及处理说明模板。超时按 KSM 时限填写 `--delay-reason`。关单原因要求专业服务时，填写 `--service-type` 和 `--work-days`。选定服务项目时使用 `--service-item` 和 `--deduct-amount`，预览会列出所选扣减。`form-contract` 输出 CLI 和工作台共用的必填和依赖规则。

```sh
python kd-ksm-mac/dist/kd-ksm.pyz create-defaults --flow-type 4 --handling-result 2
python kd-ksm-mac/dist/kd-ksm.pyz transfer-defaults 工单号 --product-id 产品ID --version-id 版本ID --module 目标模块ID
python kd-ksm-mac/dist/kd-ksm.pyz close-defaults 工单号 --view available --options --subtype 其他
```

## 接口

| 用途 | 请求 |
| --- | --- |
| 云之家会话 | 复用 `getloginercode`、`erloginpic`、`checkloginstatus` 和 `checkLogin`。 |
| 云客服换票 | 云之家 `POST /gateway/ticket/terminal/lappAccess`，表单 `appId=500031785`、`urlParam` 为空、`deviceType=2`。校验 `data.url` 中的 Passport HTTPS 入口、应用 ID、票据和有效期，换票后验证 `GET /index.action`。 |
| 工单列表 | 读取各工单视图的 GET 页面。`currentPage` 从 1 开始，编号使用 `quickSearch`，已提交视图使用 `status=1`。 |
| 工单详情 | `GET /ccsp/feedBack!lookFeedBack.action`，`feedBackId` 取自该编号的列表记录。 |
| 级联选项 | 产品等目录使用 `GET /system/commonSelect.action`，搜索用 `searchText`。转派处理人用 `POST /ccsp/feedBack!getStepUser.action`，参数含当前工单、产品、版本和目标原料模块。 |
| 新建 | 从 `/ccsp/feedBackSubmit!save.action` 读取表单默认值，经选项校验后单次 `POST /ccsp/feedBackSubmit!addSubmit.action`，用回执中的编号核对「已提交」。 |
| 转派 | `selectProductByClass` 根据原单序列号筛选目标产品。核对办理权限与 `lastUpdated` 后读取 `toModule` 表单，单次 `POST /ccsp/feedBack!moduleChange.action` 提交目标产品、版本、模块及 `dealUserId`，再查询同一工单核对结果。 |
| 关闭 | `getNextStepUser` 读取最终动作，`checkSubmitFeedBack` 校验最终环节，`checkDealStatus` 核对工单版本后单次 `POST /ccsp/opercache!submitCurrentNode.action`，再查询同一工单状态。 |

换票地址只在内存中使用。业务请求与本地会话都由 `kd-ksm` 独立管理。工作台的 HTTP 接口见 [网页接口文档](../接口文档.md)。
