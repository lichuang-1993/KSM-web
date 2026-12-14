"""把已知的页面操作映射到 kd-ksm 命令。"""

import json
import shlex
from dataclasses import dataclass


FEEDBACK_VIEWS = {"unsubmitted": "未提交", "submitted": "已提交", "supplement": "补充资料", "returned": "已退回"}
VIEWS = {
    "pending": "我待处理的反馈",
    "available": "我可处理的反馈",
    "handled": "我已处理的反馈",
    **{key: f"我的反馈 · {label}" for key, label in FEEDBACK_VIEWS.items()},
    "watched": "我关注的反馈",
    "customers": "我的客户反馈",
    "query": "反馈查询",
}
WORK_VIEWS = {key: label for key, label in VIEWS.items() if key == "submitted" or key not in FEEDBACK_VIEWS}
AUTO_TRANSFER_VIEW = "auto"
OPTIONS = {
    "customer": ("客户", ()),
    "serial": ("产品序列号", ("customer_id",)),
    "project": ("项目号", ("customer_id",)),
    "product": ("产品", ("customer_id",)),
    "transfer-product": ("转派目标产品", ("number", "view")),
    "version": ("版本", ("product_id",)),
    "module": ("新建模块", ("version_id",)),
    "transfer-module": ("目标模块", ("version_id",)),
    "transfer-assignee": ("目标模块处理人", ("number", "view", "product_id", "version_id", "module_id")),
    "assignee": ("普通指派候选", ("number", "view")),
    "database": ("数据库", ("serial",)),
    "serial-module": ("序列号模块", ("serial",)),
    "system": ("操作系统", ()),
    "patch-code": ("补丁", ()),
    "patch-group": ("补丁开发组", ()),
    "flow-type": ("流转类型", ()),
    "handling-result": ("处理意见", ()),
    "priority": ("紧急程度", ()),
    "deal-flow-type": ("工单流转类型", ("number", "view")),
    "deal-priority": ("工单紧急程度", ("number", "view")),
    "deal-handling-result": ("工单处理意见", ("number", "view")),
    "cloud-type": ("云类型", ("number", "view")),
    "subtype": ("细分类型", ("flow_type", "handling_result")),
    "method": ("处理方式", ("subtype_id", "handling_result", "node_code")),
    "close-reason": ("关单原因", ()),
    "close-service": ("专业服务类型", ("product_id", "module_id", "customer_product_id")),
    "close-service-item": ("关单服务项目", ("number", "view")),
    "function-point": ("功能点", ("module_id",)),
    "problem-type": ("问题分类", ("product_id",)),
    "problem-detail": ("问题分类明细", ("problem_type_id",)),
}
FIELDS = {
    "number": "工单编号", "view": "工单视图", "customer_id": "客户 ID", "serial": "产品序列号",
    "product_id": "产品 ID", "version_id": "版本 ID", "module_id": "原料模块 ID",
    "customer_product_id": "客户产品 ID", "flow_type": "流转类型", "handling_result": "处理意见",
    "operator_id": "操作账号", "operator_name": "操作人姓名",
    "subtype_id": "细分类型 ID", "problem_type_id": "问题分类 ID", "node_code": "办理节点代码",
    "product": "产品", "version": "版本", "module": "模块", "title": "主题", "description": "问题描述",
    "subtype": "细分类型", "method": "处理方式", "assignee": "处理人", "reason": "说明或原因",
    "function_point": "功能点", "problem_type": "问题分类", "opinion": "处理说明", "delay_reason": "延时说明",
    "close_reason": "关单原因", "service_item": "服务项目", "deduct_amount": "本次使用次数",
}
CREATE_FIELDS = {
    "customer", "serial", "project", "product", "version", "module", "flow_type", "subtype", "method",
    "title", "description", "contact", "mobile", "email", "phone", "priority", "database", "system",
    "opinion", "serial_module", "handling_result", "close_reason", "service_type", "work_days", "overseas_mobile",
}
CREATE_CONTEXT_FIELDS = ("customer", "serial", "flow_type", "handling_result", "subtype", "close_reason", "product_id", "module_id")
TRANSFER_CONTEXT_FIELDS = ("product_id", "version_id", "module")
TRANSFER_OPTION_FIELDS = {
    "product": (),
    "version": ("product_id",),
    "module": ("product_id", "version_id"),
    "assignee": TRANSFER_CONTEXT_FIELDS,
}
CLOSE_CONTEXT_FIELDS = ("subtype", "method", "reason", "problem_type", "problem_detail", "service_item")
REQUIRED_OPTIONS = {
    "transfer-product": ("number",),
    "version": ("product_id",), "module": ("version_id",), "transfer-module": ("version_id",),
    "transfer-assignee": ("number", "product_id", "version_id", "module_id"), "assignee": ("number",),
    "deal-flow-type": ("number",), "deal-priority": ("number",), "deal-handling-result": ("number",),
    "cloud-type": ("number",), "database": ("serial",), "serial-module": ("serial",),
    "method": ("subtype_id",), "function-point": ("module_id",),
    "problem-type": ("product_id",), "problem-detail": ("problem_type_id",),
    "close-service-item": ("number",),
}


class RequestError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class Command:
    args: tuple[str, ...]
    stdin: str | None = None

    def display(self):
        return shlex.join(("kd-ksm", *self.args))

    def apply(self):
        return Command((*self.args, "--apply"), self.stdin)


@dataclass(frozen=True)
class TransferOptionQuery:
    kind: str
    catalog: Command | None
    context: Command | None
    selected: tuple[tuple[str, str], ...]


def checked_keys(values, allowed):
    if not isinstance(values, dict) or values.keys() - set(allowed):
        raise RequestError("请求包含不支持的字段")


def text(values, key, *, required=False, multiline=False):
    value = values.get(key, "")
    label = FIELDS.get(key, key)
    if not isinstance(value, str):
        raise RequestError(f"{label}必须是文本")
    value = value.strip()
    if required and not value:
        raise RequestError(f"请填写或选择{label}")
    if len(value) > (12000 if multiline else 1024) or any(
        (ord(char) < 32 and (not multiline or char not in "\n\r\t")) or ord(char) == 127 for char in value
    ):
        raise RequestError(f"{label}长度或格式有误")
    return value


def flag(args, key, value):
    if value != "":
        args.append(f"--{key.replace('_', '-')}={value}")


def switch(values, key):
    value = values.get(key, False)
    if type(value) is not bool:
        raise RequestError(f"{key} 必须是布尔值")
    return value


def pagination(args, values, *, allow_all=False):
    page = values.get("page", 1)
    if type(page) is not int or not 1 <= page <= 100000:
        raise RequestError("页码必须是正整数")
    if allow_all and switch(values, "all"):
        args.append("--all")
    elif page != 1:
        flag(args, "page", page)


def view(values, default, *, for_work=False, allow_auto=False):
    value = text(values, "view") or default
    if allow_auto and value == AUTO_TRANSFER_VIEW:
        return value
    if value not in (WORK_VIEWS if for_work else VIEWS):
        raise RequestError("未知的工单视图")
    return value


def ticket_number(values):
    number = text(values, "number", required=True)
    if number.startswith("-"):
        raise RequestError("工单编号格式有误")
    return number


def read_command(payload):
    if not isinstance(payload, dict):
        raise RequestError("请传入 JSON 对象")
    kind = payload.get("command")
    if kind == "list":
        checked_keys(payload, ("command", "view", "page", "number"))
        args = ["list"]
        flag(args, "view", view(payload, "pending"))
        flag(args, "number", text(payload, "number"))
        pagination(args, payload)
        return Command(tuple(args))
    if kind == "show":
        checked_keys(payload, ("command", "view", "number"))
        args = ["show", ticket_number(payload)]
        flag(args, "view", view(payload, "query"))
        return Command(tuple(args))
    if kind == "create-defaults":
        checked_keys(payload, ("command", *CREATE_CONTEXT_FIELDS))
        args = [kind]
        for key in CREATE_CONTEXT_FIELDS:
            flag(args, key, text(payload, key))
        return Command(tuple(args))
    if kind in ("close-defaults", "transfer-defaults"):
        closing = kind == "close-defaults"
        selection = CLOSE_CONTEXT_FIELDS if closing else TRANSFER_CONTEXT_FIELDS
        extra = (*selection, "options") if closing else selection
        checked_keys(payload, ("command", "number", "view", *extra))
        args = [kind, ticket_number(payload)]
        default_view = "pending" if closing else "available"
        flag(args, "view", view(payload, default_view, for_work=True, allow_auto=not closing))
        for key in selection:
            flag(args, key, text(payload, key))
        if closing and switch(payload, "options"):
            args.append("--options")
        return Command(tuple(args))
    if kind != "options":
        raise RequestError("未知的 CLI 查询")
    option = text(payload, "kind", required=True)
    if option not in OPTIONS:
        raise RequestError("请选择可查询的选项类型")
    fields = OPTIONS[option][1]
    checked_keys(payload, ("command", "kind", "search", "page", "all", *fields))
    if option == "close-service" and not (text(payload, "product_id") or text(payload, "module_id")):
        raise RequestError("请提供产品 ID，或序列号模块 ID 和客户产品 ID")
    args = ["options", option]
    for key in fields:
        value = text(payload, key, required=key in REQUIRED_OPTIONS.get(option, ()))
        if key == "view" and value:
            view(payload, "available", allow_auto=option == "transfer-product")
        if key in ("flow_type", "handling_result") and value not in (
            ("", *"0123456789") if key == "flow_type" else ("", "0", "1", "2")
        ):
            raise RequestError(f"{FIELDS[key]}的选项无效")
        flag(args, key, value)
    flag(args, "search", text(payload, "search"))
    pagination(args, payload, allow_all=True)
    return Command(tuple(args))


def transfer_option_query(values):
    kind = text(values, "kind", required=True)
    if kind not in TRANSFER_OPTION_FIELDS:
        raise RequestError("请选择产品、版本、模块或目标处理人")
    fields = TRANSFER_OPTION_FIELDS[kind]
    paging = ("search", "page", "all") if kind != "assignee" else ()
    checked_keys(values, ("kind", "number", "view", *fields, *paging))
    scope = {"number": ticket_number(values), "view": view(values, AUTO_TRANSFER_VIEW, for_work=True, allow_auto=True)}
    selection = {key: text(values, key, required=True) for key in fields}
    context = read_command({"command": "transfer-defaults", **scope, **selection}) if fields else None
    if kind == "product":
        catalog = {"kind": "transfer-product", **scope}
    elif kind == "version":
        catalog = {"kind": "version", "product_id": selection["product_id"]}
    elif kind == "module":
        catalog = {"kind": "transfer-module", "version_id": selection["version_id"]}
    else:
        catalog = None
    if catalog:
        catalog = read_command({"command": "options", **catalog, **{key: values[key] for key in paging if key in values}})
    selected = tuple((key.removesuffix("_id"), value) for key, value in selection.items())
    return TransferOptionQuery(kind, catalog, context, selected)


def write_command(action, values, *, external_transfer=False):
    if action == "create":
        checked_keys(values, CREATE_FIELDS)
        flow = values.get("flow_type")
        if flow not in (None, "", "4", "8", "应用支持", "技术支持"):
            raise RequestError("请选择应用支持或技术支持")
        result = {}
        for key in sorted(values):
            value = text(values, key, multiline=key in ("description", "opinion"))
            if value:
                result[key] = value
        return Command(("create", "--input", "-"), json.dumps(result, ensure_ascii=False))

    if action == "transfer":
        required = ("product_id", "version_id", "module", "assignee", "reason")
        optional = ()
        default_view = "available"
    elif action == "close":
        required = ("reason", "function_point", "problem_type", "opinion")
        optional = ("subtype", "method", "problem_detail", "service_type", "work_days", "delay_reason", "service_item", "deduct_amount")
        default_view = "pending"
    else:
        raise RequestError("未知的工单操作")

    checked_keys(values, ("number", "view", "claim", *required, *optional))
    claim = switch(values, "claim")
    automatic = action == "transfer" and external_transfer and not claim
    selected_view = view(values, AUTO_TRANSFER_VIEW if automatic else default_view, for_work=True, allow_auto=automatic)
    args = [action, ticket_number(values)]
    flag(args, "view", selected_view)
    for key in required + optional:
        required_value = key in required and not (key == "assignee" and external_transfer)
        flag(args, key, text(values, key, required=required_value,
                             multiline=key in ("opinion", "delay_reason") or (action == "transfer" and key == "reason")))
    if claim:
        if selected_view != "available":
            raise RequestError("领取工单适用于我可处理的反馈")
        args.append("--claim")
    return Command(tuple(args))
