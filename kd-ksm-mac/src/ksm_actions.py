"""工单新建、模块变更和关单。每次提交使用当前工单及站点表单。"""

import json
import re
import sys
from decimal import Decimal, InvalidOperation
from html import unescape
from pathlib import Path

from ksm_auth import KsmError
from ksm_contract import DMP_CUSTOMERS, check_required, close_classification_required, product_mode, required_fields
from ksm_forms import KsmForm
from ksm_options import (
    all_catalog_options,
    catalog_options,
    choose_catalog,
    choose_option,
    close_service_items,
    create_form,
    deal_allowed,
    deal_form,
    deal_select_options,
    json_options,
    method_options,
    problem_details,
    problem_options,
    public_service_items,
    read_json_form,
    transfer_product_filters,
    transfer_users,
)
from ksm_tickets import AUTO_TRANSFER_VIEW, CLOSED_STATES, find_ticket, read_ticket_detail, show_ticket


MODULE_FORM = "/ccsp/feedBack!toModule.action"
MODULE_SUBMIT = "/ccsp/feedBack!moduleChange.action"
CLOSE_SUBMIT = "/ccsp/opercache!submitCurrentNode.action"
CONTACT_FIELDS = (
    ("feedback.linkMan", "contact", "uName"), ("feedback.mobile", "mobile", "uMobile"),
    ("feedback.email", "email", "uEmail"), ("feedback.phone", "phone", "uPhone"),
)


def read_create_input(filename):
    try:
        content = sys.stdin.read() if filename == "-" else Path(filename).read_text(encoding="utf-8")
        values = json.loads(content)
    except (OSError, ValueError) as exc:
        raise KsmError("无法读取新建工单的 JSON 文件") from exc
    if not isinstance(values, dict) or any(not isinstance(value, str) for value in values.values()):
        raise KsmError("新建工单输入应为 JSON 对象，各字段使用字符串")
    allowed = {
        "customer", "serial", "project", "product", "version", "module", "flow_type", "subtype", "method",
        "title", "description", "contact", "mobile", "email", "phone", "priority", "database", "system",
        "opinion", "serial_module", "handling_result", "close_reason", "service_type", "work_days", "overseas_mobile",
    }
    if values.keys() - allowed:
        raise KsmError("工单输入包含不支持的字段，请核对 README 中的字段名")
    return {key: value.strip() for key, value in values.items()}


def required(values, key, label=None):
    value = values.get(key)
    if not isinstance(value, str) or not value.strip():
        raise KsmError(f"缺少{label or key}")
    return value.strip()


def is_true(value):
    return value is True or value == "true"


def create_customer_serial(session, form, values):
    defaults = form.by_id
    payload = dict(form.fields)
    customer_value = values.get("customer")
    original_id = defaults.get("customerId", "")
    original_name = defaults.get("customerName", "")
    if not customer_value or customer_value in (original_id, original_name):
        customer = {"id": original_id, "name": original_name, "source": defaults.get("customerSource", "")}
    else:
        customer = choose_catalog(session, "customer", {"status": 1}, customer_value)
    customer_id = customer["id"]
    if not customer_id:
        return None, None

    serial_value = values.get("serial")
    default_serial = defaults.get("selectProductNo")
    params = {"customerId": customer_id}
    if customer_id == original_id and default_serial and serial_value in (None, "", default_serial):
        return customer, {
            "id": default_serial, "name": defaults.get("productName") or default_serial,
            "productId": payload.get("feedback.upProduct.id", ""),
            "serviceEndDate": payload.get("feedback.productServiceEndDate", ""),
        }
    if serial_value:
        return customer, choose_catalog(session, "serial", params, serial_value)
    page = catalog_options(session, "serial", params)
    return customer, page["items"][0] if page["total"] == len(page["items"]) == 1 else None


def create_contacts(form, customer, values):
    same_customer = customer["id"] == form.by_id.get("customerId")
    fields = dict(form.fields)
    result = {}
    for field, key, default_key in CONTACT_FIELDS:
        default = fields.get(field, "") if same_customer else ""
        if not default and customer["name"] == "内部客户":
            default = form.by_id.get(default_key, "")
        result[key] = (values.get(key) or default or "").strip()
    return result


def create_prefilled_product(session, serial):
    if not serial or serial["id"] != "1000000002":
        return {}
    info = read_json_form(session, "/ccsp/feedBackSubmit!selectProductAndVersion.action", "读取序列号默认产品版本",
                          {"productNo": serial["id"], "upProduct.id": serial.get("productId", "")})
    if info.get("isOk") != "1":
        return {}
    return {key: {"id": info[f"{key}Id"], "name": info.get(f"{key}Name") or info[f"{key}Id"]}
            for key in ("product", "version") if info.get(f"{key}Id")}


def create_defaults(session, values):
    form = create_form(session)
    customer, serial = create_customer_serial(session, form, values)
    result = {
        "customer": customer, "serial": serial,
        "mode": product_mode(customer, serial) if customer else None,
        "contacts": {key: bool(value) for key, value in create_contacts(form, customer, {}).items()} if customer else {},
        "prefilled": create_prefilled_product(session, serial),
    }
    groups = ["required"]
    if result["mode"]:
        groups.append(f'{result["mode"]}_required')
    choices = {"flow_type": form.selects.get("feedbackType", []), "priority": form.selects.get("troubleLevel", [])}
    defaults = {}
    visible = ["customer", "serial", "project", "flow_type", "priority", "title", "description",
               "contact", "mobile", "email", "phone", "overseas_mobile", "system"]
    if result["mode"] == "dmp":
        visible.extend(("product", "version", "module"))
    if result["mode"] == "serial":
        visible.extend(("serial_module", "database"))
    if values.get("flow_type"):
        flow = choose_option(choices["flow_type"], values["flow_type"], "流转类型")
        if flow["id"] == "4":
            handling = create_handling(form, values)
            visible.extend(("handling_result", "subtype", "method"))
            choices["handling_result"] = create_handling_options(form)
            if handling:
                choices["subtype"] = json_options(session, "subtype", {"type": "4", "isDeal": handling})
                subtype = chosen_or_single(choices["subtype"], values.get("subtype"), "细分类型")
                if subtype:
                    if not values.get("subtype"):
                        defaults["subtype"] = subtype
                    choices["method"] = method_options(session, subtype["id"], handling)
                    if len(choices["method"]) == 1:
                        defaults["method"] = choices["method"][0]
            if handling == "2":
                groups.append("completion_required")
                visible.extend(("close_reason", "opinion"))
                choices["close_reason"] = json_options(session, "close-reason", {})
                if values.get("close_reason"):
                    reason = choose_option(choices["close_reason"], values["close_reason"], "关单原因")
                    if needs_service(reason):
                        groups.append("service_required")
                        visible.extend(("service_type", "work_days"))
                        product_id = values.get("product_id") or result["prefilled"].get("product", {}).get("id", "")
                        module_id = values.get("module_id") or ""
                        if product_id or module_id:
                            choices["service_type"] = service_types(session, product_id, module_id, (serial or {}).get("productId", ""))
                            if len(choices["service_type"]) == 1:
                                defaults["service_type"] = choices["service_type"][0]
    return {**result, "visible_fields": visible, "required_fields": required_fields("create", *groups),
            "options": choices, "defaults": defaults}


def valid_work_days(value):
    try:
        days = Decimal(value)
    except (InvalidOperation, TypeError):
        days = Decimal("NaN")
    if not days.is_finite() or days <= 0:
        raise KsmError("工作量须为正数")


def needs_service(reason):
    value = (reason or {}).get("needs_service_type")
    return is_true(value) or str(value) == "1"


def service_types(session, product_id, module_id="", customer_product_id=""):
    options = json_options(session, "close-service", {
        "productid": product_id, "iModuleId": module_id, "upProductId": customer_product_id,
    })
    if not options:
        raise KsmError("当前产品未配置专业服务类型，请另选关单原因")
    return options


def chosen_or_single(options, value, label):
    if value:
        return choose_option(options, value, label)
    return options[0] if len(options) == 1 else {}


def create_handling_options(form):
    return [item for item in form.selects.get("handleResult", []) if item["id"] in ("1", "2")]


def create_handling(form, values):
    if values.get("handling_result"):
        return choose_option(create_handling_options(form), values["handling_result"], "处理意见")["id"]
    if values.get("subtype") or values.get("method"):
        # 兼容旧输入中用细分类型直接选择「处理」的用法。
        return "1"
    return ""


def create_ticket(session, values, apply):
    form = create_form(session)
    payload = dict(form.fields)
    if payload.get("feedback.number") or payload.get("feedback.copyById") or "feedback.title" not in payload:
        raise KsmError("新建表单已关联既有工单或结构有变")
    customer, product_serial = create_customer_serial(session, form, values)
    if not customer:
        raise KsmError("请选择客户")
    if not product_serial:
        raise KsmError("请选择产品序列号")
    customer_id, customer_name = customer["id"], customer["name"]
    serial = product_serial["id"]
    contacts = create_contacts(form, customer, values)
    resolved = {**values, **contacts, "customer": customer_id, "serial": serial}
    check_required("create", resolved)
    if not re.fullmatch(r"\w+([-+.]\w+)*@\w+([-.]\w+)*\.\w+([-.]\w+)*", contacts["email"], re.ASCII):
        raise KsmError("联系邮件格式有误")
    if values.get("overseas_mobile") != "1" and not re.fullmatch(r"[0-9]{11}", contacts["mobile"]):
        raise KsmError("联系手机须为 11 位数字，境外号码可勾选境外手机号")

    if customer_name not in DMP_CUSTOMERS:
        if customer_id != form.by_id.get("customerId") and customer.get("source") != "group":
            access = read_json_form(session, "/ccsp/feedBackSubmit!checkSubmitPremission.action", "检查客户提单权限",
                                    {"customerId": customer_id})
            if not is_true(access.get("isCheck")):
                raise KsmError("当前账号没有为所选客户提单的权限")
        quota = read_json_form(session, "/ccsp/feedBackSubmit!checkLimitCount.action", "检查提单额度",
                               {"customerId": customer_id, "productNo": serial})
        if not (quota.get("isReached") is False or quota.get("isReached") == "false"):
            raise KsmError("所选序列号的提单额度不可用或未确认")

    product = version = module = legacy = {}
    if product_mode(customer, product_serial) == "dmp":
        prefilled = create_prefilled_product(session, product_serial)
        for key, option in prefilled.items():
            if resolved.get(key) and resolved[key] not in (option["id"], option["name"]):
                label = "产品" if key == "product" else "版本"
                raise KsmError(f"所选序列号已固定{label}")
            resolved[key] = option["id"]
        check_required("create", resolved, "dmp_required")
        product = prefilled.get("product") or choose_catalog(session, "product", {"status": 1, "customerId": customer_id}, resolved["product"])
        version = prefilled.get("version") or choose_catalog(session, "version", {"status": 1, "productId": product["id"]}, resolved["version"])
        module = choose_catalog(session, "module", {"status": 1, "versionId": version["id"]}, resolved["module"])
    else:
        check_required("create", resolved, "serial_required")
        legacy = choose_catalog(session, "serial-module", {"productNo": serial}, resolved["serial_module"])
        if values.get("database"):
            database = choose_catalog(session, "database", {"status": 1, "productNo": serial}, values["database"])
            payload["feedback.database.id"] = database["id"]

    flow = choose_option(form.selects.get("feedbackType", []), resolved["flow_type"], "流转类型")
    if flow["id"] not in ("4", "8"):
        raise KsmError("新建工单请选择应用支持或技术支持")
    handling = ""
    subtype = method = reason = service = {}
    if flow["id"] == "4":
        handling = create_handling(form, values)
        if values.get("subtype"):
            subtype = choose_option(json_options(session, "subtype", {"type": "4", "isDeal": handling}),
                                    values["subtype"], "细分类型")
        if values.get("method"):
            if not subtype:
                raise KsmError("选择处理方式前请先选择细分类型")
            methods = method_options(session, subtype["id"], handling)
            method = choose_option(methods, values["method"], "处理方式")
        if handling == "2":
            check_required("create", resolved, "completion_required")
            if values.get("close_reason"):
                reason = choose_option(json_options(session, "close-reason", {}), values["close_reason"], "关单原因")
            if needs_service(reason):
                services = service_types(session, product.get("id", ""), legacy.get("id", ""), product_serial.get("productId", ""))
                service = chosen_or_single(services, values.get("service_type"), "专业服务类型")
                check_required("create", {**resolved, "service_type": service.get("id")}, "service_required")
                valid_work_days(values["work_days"])
    if customer_name not in DMP_CUSTOMERS and handling != "2" and method.get("name") != "服务派单":
        validation = read_json_form(session, "/ccsp/feedBackSubmit!checkUpProduct.action", "校验客户产品", {"productNo": serial})
        if not is_true(validation.get("isCheck")):
            raise KsmError("客户产品校验未通过")

    project = ""
    if values.get("project"):
        project = choose_catalog(session, "project", {"customerId": customer_id}, values["project"])["name"]
    if values.get("system"):
        payload["feedback.system"] = choose_catalog(session, "system", {}, values["system"])["name"]
    priority = choose_option(form.selects.get("troubleLevel", []), values.get("priority") or "一般", "紧急程度")
    payload.update({field: contacts[key] for field, key, _ in CONTACT_FIELDS})
    if values.get("overseas_mobile") == "1":
        payload["feedback.isOutlandsMobile"] = "1"
    else:
        payload.pop("feedback.isOutlandsMobile", None)
    payload.update({
        "feedback.customer.id": customer_id, "feedback.productNo": serial, "feedback.projectNo": project,
        "feedback.upProduct.id": product_serial.get("productId", ""),
        "feedback.productServiceEndDate": product_serial.get("serviceEndDate", ""),
        "feedback.product.id": product.get("id", ""), "feedback.version.id": version.get("id", ""),
        "feedback.versionModule.id": module.get("id", ""),
        "feedback.module.id": required(module, "moduleId", "原料模块 ID") if module else "",
        "feedback.productModule": legacy.get("name", ""), "iModuleId": legacy.get("id", ""),
        "feedback.type": flow["id"], "feedback.dealResult.isDeal": handling,
        "billTypeId": subtype.get("id", ""), "feedback.dealResult.dealMethod.id": method.get("id", ""),
        "feedback.closeReason.id": reason.get("id", ""), "feedback.closeServiceType.id": service.get("id", ""),
        "feedback.closeWorkDay": values.get("work_days", "") if service else "",
        "feedback.title": values["title"], "feedback.problem": values["description"], "feedback.troubleLevel": priority["id"],
        "feedback.dealResult.finalResult": values.get("opinion", ""),
    })
    plan = {"action": "create", "customer": customer_name, "product": product.get("name") or product_serial["name"],
            "version": version.get("name") or product_serial.get("versionNumber", ""),
            "module": (module or legacy)["name"], "flow_type": flow["name"], "subject": values["title"],
            "handling_result": handling, "subtype": subtype.get("name", ""), "method": method.get("name", ""),
            "close_reason": reason.get("name", "")}
    if not apply:
        return {**plan, "submitted": False}
    if form.by_id.get("isAcction") == "1" and form.by_id.get("userType") != "organ":
        raise KsmError("此类提单需要在云客服页面确认服务余额")
    receipt = read_json_form(session, "/ccsp/feedBackSubmit!addSubmit.action", "新建工单", payload, writing=True)
    if receipt.get("err") not in (None, ""):
        raise KsmError("云客服拒绝了新建工单，请核对提单权限及表单内容")
    message = unescape(str(receipt.get("msg", "")))
    number = re.search(r"编号为\s*([A-Za-z][0-9]{8}-[0-9]+)\s*的反馈提交成功", message)
    if not number:
        raise KsmError("云客服新建回执未确认，请在已提交视图核对后再操作")
    row = find_ticket(session, "submitted", number[1])
    if row["subject"] != values["title"]:
        raise KsmError("新建提交回执已有编号，但列表主题与本次申请不一致")
    return {**plan, "submitted": True, "number": number[1], "ticket_id": row["ticket_id"]}


def process_form(session, ticket, view, claim):
    identifier = ticket["ticket_id"]
    if not deal_allowed(session, identifier):
        if not claim or view != "available":
            raise KsmError("当前账号无法处理该工单。可在本人待办办理，或对可处理工单使用 --claim")
        check_claim_source(session, identifier)
        query = {"id": identifier, "isLock": "1"}
        status = read_json_form(session, "/ccsp/feedBack!checkLockUs.action", "检查领取状态", {}, query=query)
        if status.get("isok") not in (False, "false"):
            raise KsmError("云客服要求额外确认领取状态，请核对当前处理人")
        result = read_json_form(session, "/ccsp/feedBack!lock.action", "领取工单", {}, query=query, writing=True)
        if not is_true(result.get("isok")) or not deal_allowed(session, identifier):
            raise KsmError("领取结果未确认，请在本人待办核对该工单")
    return deal_form(session, ticket)


def check_claim_source(session, ticket_id):
    result = read_json_form(session, "/ccsp/feedBack!checkDealSource.action", "核对领取来源", {}, query={"id": ticket_id})
    if not is_true(result.get("ksmDealStatus")):
        raise KsmError("该工单不可从当前工作台领取")


def transfer_defaults(session, view, number, selection=None):
    ticket = find_ticket(session, view, number)
    if ticket.get("status") in CLOSED_STATES:
        if view == AUTO_TRANSFER_VIEW:
            raise KsmError("工单已关闭，无法变更模块")
        return {"number": number}
    original = transfer_original(ticket, deal_form(session, ticket).by_id) if deal_allowed(session, ticket["ticket_id"]) else {}
    result = {"number": number, **original}
    if selection is None:
        return result
    filters = transfer_product_filters(read_ticket_detail(session, ticket))
    target = transfer_target(session, filters, original, selection.get("product_id"), selection.get("version_id"), selection.get("module"))
    assignees = transfer_candidates(session, ticket, target) if target.get("module") else []
    return {**result, "target": target, "required_fields": required_fields("transfer", "required"),
            "options": {"assignee": assignees}, "default_assignee": assignees[0] if assignees else None}


def transfer_original(ticket, current):
    return {
        key: {"id": current[identifier], "name": current.get(label) or ticket.get(key) or current[identifier]}
        for key, identifier, label in (("product", "productId", "divOpProduct"), ("version", "versionId", "divOpVersion"))
        if current.get(identifier)
    }


def transfer_target(session, filters, original, product_value, version_value, module_value):
    product = original.get("product", {})
    version = original.get("version", {})
    if product_value and product_value != product.get("id"):
        product = choose_catalog(session, "transfer-product", filters, product_value)
        version = {}
    if version_value and version_value != version.get("id"):
        if not product:
            raise KsmError("请先选择目标产品")
        version = choose_catalog(session, "version", {"status": 1, "productId": product["id"]}, version_value)
    target = {"product": product or None, "version": version or None, "module": None}
    if module_value:
        if not version:
            raise KsmError("请先选择目标版本")
        target["module"] = choose_catalog(session, "transfer-module", {"status": 1, "versionId": version["id"]}, module_value)
    return target


def transfer_candidates(session, ticket, target):
    return transfer_users(session, ticket["ticket_id"], target["product"]["id"], target["version"]["id"],
                          required(target["module"], "mid", "原料模块 ID"))


def module_change_form(session, ticket, current, serial):
    if current.get("productNo") != serial:
        raise KsmError("工单序列号已变化，请重新读取原单及目标选项")
    check = read_json_form(session, "/ccsp/feedBack!checkModule.action", "检查模块变更权限", {},
                           query={"feedbackId": ticket["ticket_id"]})
    if not is_true(check.get("isFeedBack")):
        raise KsmError("云客服当前不允许变更该工单模块")
    query = {
        "id": ticket["ticket_id"], "pName": current.get("divOpProduct", ""), "vName": current.get("divOpVersion", ""),
        "mName": current.get("divOpModule", ""), "productId": current.get("productId", ""),
        "versionId": current.get("versionId", ""), "productNo": serial, "custName": current.get("customerName", ""),
        "lastUpdated": current["lastUpdated"],
    }
    form = KsmForm("moduleChangeForm", session.get_page(MODULE_FORM, "读取模块变更表单", query))
    payload = dict(form.fields)
    if form.action != MODULE_SUBMIT or payload.get("id") != ticket["ticket_id"] or payload.get("lastUpdated") != query["lastUpdated"]:
        raise KsmError("模块变更表单与当前工单或版本不一致")
    target_fields = {"newProduct", "newVersion", "newModule", "productId", "versionId", "moduleId", "mid", "changeReason"}
    if not target_fields <= payload.keys() or "dealUserId" not in form.selects:
        raise KsmError("云客服模块变更表单字段有变，请重新核对")
    return payload


def transfer_ticket(session, args):
    target_product = required(vars(args), "product_id", "目标产品 ID")
    target_version = required(vars(args), "version_id", "目标版本 ID")
    target_module = required(vars(args), "module", "目标模块")
    ticket = find_ticket(session, args.view, args.number)
    if ticket.get("status") in CLOSED_STATES:
        raise KsmError("工单已关闭，无法变更模块")
    work = None
    if deal_allowed(session, ticket["ticket_id"]):
        work = deal_form(session, ticket)
    elif args.view == "available" and args.claim:
        check_claim_source(session, ticket["ticket_id"])
    else:
        raise KsmError("当前账号无法处理该工单。可在本人待办办理，或对可处理工单使用 --claim")
    detail = read_ticket_detail(session, ticket)
    filters = transfer_product_filters(detail)
    original = transfer_original(detail, work.by_id) if work else {}
    target = transfer_target(session, filters, original, target_product, target_version, target_module)
    product, version, module = (target[key] for key in ("product", "version", "module"))
    mid = required(module, "mid", "原料模块 ID")
    users = transfer_candidates(session, ticket, target)
    if not users:
        raise KsmError("目标模块没有可指派的处理人")
    matched = [user for user in users if args.assignee in (user["id"], user["name"], user["real_name"])] if args.assignee else users[:1]
    if len(matched) != 1:
        raise KsmError("请从目标模块候选中指定唯一的处理人或 ID")
    assignee = matched[0]
    check_required("transfer", {**vars(args), "product": product["id"], "version": version["id"], "assignee": assignee["id"]})
    plan = {"action": "transfer", "number": ticket["number"], "product": product["name"],
            "version": version["name"], "module": module["name"], "assignee": assignee["name"],
            "assignee_id": assignee["id"]}
    if work is None and args.apply:
        work = process_form(session, ticket, args.view, args.claim)
    if work is None:
        return {**plan, "submitted": False}
    current = work.by_id
    same_module = module["id"] == current["versionModuleId"] if current.get("versionModuleId") else mid == current.get("moduleId")
    if same_module and (product["id"], version["id"]) == (current.get("productId"), current.get("versionId")):
        raise KsmError("目标模块与工单当前模块相同")
    payload = module_change_form(session, ticket, current, filters["productNo"])
    if not args.apply:
        return {**plan, "submitted": False}
    payload.update({"newProduct": product["name"], "productId": product["id"], "newVersion": version["name"],
                    "versionId": version["id"], "newModule": module["name"], "moduleId": module["id"],
                    "mid": mid, "dealUserId": assignee["id"], "changeReason": args.reason})
    reply = session.post_form(MODULE_SUBMIT, "模块变更与指派", payload, writing=True)
    if "操作成功" not in reply:
        raise KsmError("转派回执未确认，请先查询工单当前模块和处理人")
    verify_view = AUTO_TRANSFER_VIEW if args.view == AUTO_TRANSFER_VIEW else "query"
    updated = show_ticket(session, verify_view, ticket["number"])
    if (updated["ticket_id"], updated.get("product"), updated.get("version"), updated.get("module"), updated.get("assignee")) != (
        ticket["ticket_id"], product["name"], version["name"], module["name"], assignee["real_name"],
    ):
        raise KsmError("转派提交后，查询结果尚未确认目标产品、版本、模块和处理人")
    return {**plan, "submitted": True}


def close_delay_required(session, ticket, form):
    current = form.by_id
    if "delayReason" not in form.names_by_id or current.get("feedbackStatus") == "1":
        return False
    timing = read_json_form(session, "/ccsp/feedBack!getFeedbackTimeLimit.action", "读取工单处理时限", {
        "feedbackId": ticket["ticket_id"], "troubleLevel": "", "productId": "", "feedbackType": current.get("fType", ""),
    })
    try:
        remaining = Decimal(str(timing.get("feedbackMoreTime")))
        node_remaining = Decimal(current.get("nodeMoreTime") or "0")
    except InvalidOperation as exc:
        raise KsmError("云客服未返回可核对的工单剩余时限") from exc
    if not remaining.is_finite() or not node_remaining.is_finite():
        raise KsmError("云客服未返回可核对的工单剩余时限")
    return remaining < 0 and not (current.get("nodeCode") == "N004" and remaining > node_remaining)


def close_form_issue(form):
    if form.by_id.get("fType") == "6":
        return "该紧急故障工单须沿用云客服页面的处理流程"
    if not any(item["id"] == "2" for item in deal_select_options(form, "deal-handling-result")):
        return "当前处理表单没有处理完成选项"
    if (form.action or "").strip().partition("?")[0] != CLOSE_SUBMIT:
        return "云客服处理表单的关单入口有变，请核对原单"
    return None


def close_defaults(session, view, number, selection=None):
    ticket = find_ticket(session, view, number)
    result = {"number": number, "status": ticket.get("status"), "can_close": False}
    if ticket.get("status") in CLOSED_STATES:
        return {**result, "unavailable_reason": "该工单已关闭"}
    if not deal_allowed(session, ticket["ticket_id"]):
        return {**result, "unavailable_reason": "当前账号没有该工单的办理权限"}
    form = deal_form(session, ticket)
    current = form.by_id
    product_id, version_id, module_id = (current.get(key) for key in ("productId", "versionId", "moduleId"))
    issue = close_form_issue(form)
    can_close = issue is None
    delay_required = can_close and close_delay_required(session, ticket, form)
    result = {
        **result, "can_close": can_close, "unavailable_reason": issue, "delay_required": delay_required,
        "delay_prefilled": delay_required and bool(current.get("delayReason", "").strip()),
        "node_code": current.get("nodeCode"), "flow_type": current.get("fType"),
        "product": {"id": product_id, "name": ticket.get("product") or current.get("divOpProduct")} if product_id else None,
        "version": {"id": version_id, "name": ticket.get("version") or current.get("divOpVersion")} if version_id else None,
        "module": {"id": module_id, "name": ticket.get("module") or current.get("divOpModule"), "moduleId": module_id} if module_id else None,
    }
    if can_close and selection is not None:
        result.update(close_options(session, ticket, form, result, selection))
    return result


def current_or_single(options, value, current, label):
    if value:
        return choose_option(options, value, label)
    return next((item for item in options if item["id"] == current), None) or chosen_or_single(options, None, label)


def close_classification(session, current, subtype_value, method_value):
    subtype_items = json_options(session, "subtype", {"type": current["fType"], "isDeal": "2"})
    subtype = current_or_single(subtype_items, subtype_value, current.get("sbillClass"), "细分类型")
    method_items = method_options(session, subtype["id"], "2", current.get("nodeCode")) if subtype else []
    method = current_or_single(method_items, method_value, current.get("sdealMethod"), "处理方式")
    if method_value and not subtype:
        raise KsmError("请先选择细分类型")
    return subtype, method, {"subtype": subtype_items, "method": method_items}


def close_route(session, ticket, current, subtype, method):
    return read_json_form(session, "/ccsp/feedBack!getNextStepUser.action", "解析关单动作", {
        "feedBackTypeStr": current["fType"], "feedBackId": ticket["ticket_id"], "actionId": current.get("actionId", ""),
        "versionId": required(current, "versionId", "版本 ID"), "moduleId": required(current, "moduleId", "原料模块 ID"),
        "productId": required(current, "productId", "产品 ID"),
        "opercache.isDeal": "2", "opercache.billType.id": subtype.get("id", ""),
        "opercache.dealMethod.id": method.get("id", ""), "opercache.dealResult": current.get("odrsult", ""),
    })


def close_opinion_template(session, category_id, reason_id):
    reply = read_json_form(session, "/ccsp/dealTemplate!getTemplate.action", "查询关单处理说明模板", {
        "templateType": "1", "feedbackTypeId": category_id, "closeReasonId": reason_id,
    })
    template = reply.get("templataStr")
    return template if isinstance(template, str) and template != "undefined" else ""


def close_options(session, ticket, form, context, selection):
    current = form.by_id
    subtype, method, choices = close_classification(session, current, selection.get("subtype"), selection.get("method"))
    defaults = {key: item for key, item in (("subtype", subtype), ("method", method)) if item}
    requires_classification = close_classification_required(current.get("nodeCode"))
    route = close_route(session, ticket, current, subtype, method) if (subtype and method or not requires_classification) else {}
    final = is_true(route.get("isFinalStep")) if route else None
    fields = ["number", "product", "version", "module", "flow_type", "subtype", "method"]
    required_keys = ["number"]
    if requires_classification:
        required_keys.extend(required_fields("close", "classification_required"))
    if context["delay_required"]:
        fields.append("delay_reason")
        required_keys.extend(required_fields("close", "delay_required"))
    state = {"final_step": final, "visible_fields": fields, "required_fields": required_keys,
             "options": choices, "defaults": defaults}
    if not final:
        return state

    product_id = current["productId"]
    fields.extend(("reason", "function_point", "problem_type", "opinion"))
    required_keys.extend(key for key in required_fields("close", "required") if key != "number")
    choices["reason"] = json_options(session, "close-reason", {})
    choices["function_point"] = all_catalog_options(session, "function-point", {"status": 1, "moduleId": current["moduleId"]})["items"]
    choices["problem_type"] = problem_options(session, product_id)
    reason = chosen_or_single(choices["reason"], selection.get("reason"), "关单原因")
    category = choose_option(choices["problem_type"], selection["problem_type"], "问题分类") if selection.get("problem_type") else None
    detail = None
    if category:
        choices["problem_detail"] = problem_details(session, category["id"])
        if choices["problem_detail"]:
            fields.append("problem_detail")
            required_keys.extend(required_fields("close", "detail_required"))
            if selection.get("problem_detail"):
                detail = choose_option(choices["problem_detail"], selection["problem_detail"], "问题分类明细")
    if needs_service(reason):
        choices["service_type"] = service_types(session, product_id)
        fields.extend(("service_type", "work_days"))
        required_keys.extend(required_fields("close", "service_required"))
        if len(choices["service_type"]) == 1:
            defaults["service_type"] = choices["service_type"][0]
    if reason and category:
        defaults["opinion"] = close_opinion_template(session, (detail or category)["id"], reason["id"])
    choices["service_item"] = public_service_items(close_service_items(session, ticket["ticket_id"], current))
    if choices["service_item"]:
        fields.append("service_item")
    if selection.get("service_item"):
        choose_option(choices["service_item"], selection["service_item"], "服务项目")
        fields.append("deduct_amount")
        required_keys.extend(required_fields("close", "deduction_required"))
    return state


def close_deduction(session, ticket, current, args):
    service_item = getattr(args, "service_item", None)
    amount = getattr(args, "deduct_amount", None)
    if not service_item:
        if amount:
            raise KsmError("请先选择服务项目")
        # 关单预览和提交按本次选择的服务项目记录扣减。
        return {}
    item = choose_option(close_service_items(session, ticket["ticket_id"], current), service_item, "服务项目")
    amount = required(vars(args), "deduct_amount", "本次使用次数")
    try:
        quantity = Decimal(amount)
    except InvalidOperation as exc:
        raise KsmError("本次使用次数须为正数") from exc
    if not quantity.is_finite() or quantity <= 0:
        raise KsmError("本次使用次数须为正数")
    if quantity > Decimal(item["remaining"]):
        raise KsmError("本次使用次数不能大于剩余次数")
    return {**item, "amount": amount}


def close_ticket(session, args):
    ticket = find_ticket(session, args.view, args.number)
    if ticket.get("status") in CLOSED_STATES:
        return {"action": "close", "number": args.number, "status": ticket["status"], "submitted": False}
    form = process_form(session, ticket, args.view, args.apply and args.claim)
    current = form.by_id
    issue = close_form_issue(form)
    if issue:
        raise KsmError(issue)
    product_id = required(current, "productId", "产品 ID")
    module_id = required(current, "moduleId", "原料模块 ID")
    flow = required(current, "fType", "流转类型")
    branches = ("classification_required",) if close_classification_required(current.get("nodeCode")) else ()
    subtype, method, _ = close_classification(session, current, args.subtype, args.method)
    check_required("close", {**vars(args), "subtype": subtype.get("id"), "method": method.get("id")}, *branches)
    if len(args.opinion) > 2000:
        raise KsmError("处理说明不能超过 2000 个字符")
    reason = choose_option(json_options(session, "close-reason", {}), args.reason, "关单原因")
    functions = {"status": 1, "moduleId": module_id}
    point = choose_catalog(session, "function-point", functions, args.function_point)
    category = choose_option(problem_options(session, product_id), args.problem_type, "问题分类")
    details = problem_details(session, category["id"])
    if details:
        check_required("close", vars(args), "detail_required")
    classification = choose_option(details, args.problem_detail, "问题分类明细") if args.problem_detail else None
    payload = {key: value for key, value in form.fields if not key.startswith("serviceFee.")}
    delayed = close_delay_required(session, ticket, form)
    if "delayReasonIsDelay" in form.names_by_id:
        payload[form.names_by_id["delayReasonIsDelay"]] = "1" if delayed else "0"
    if delayed:
        delay_reason = (args.delay_reason or current.get("delayReason", "")).strip()
        check_required("close", {**vars(args), "delay_reason": delay_reason}, "delay_required")
        if len(delay_reason) > 2000:
            raise KsmError("延时说明不能超过 2000 个字符")
        payload[form.names_by_id["delayReason"]] = delay_reason
    payload["opercache.closeServiceType.id"] = ""
    payload["opercache.closeWorkDay"] = ""
    if needs_service(reason):
        services = service_types(session, product_id)
        service = chosen_or_single(services, args.service_type, "专业服务类型")
        check_required("close", {**vars(args), "service_type": service.get("id")}, "service_required")
        valid_work_days(args.work_days)
        payload["opercache.closeServiceType.id"] = service["id"]
        payload["opercache.closeWorkDay"] = args.work_days
    deduction = close_deduction(session, ticket, current, args)
    if deduction:
        payload.update({
            "serviceFee.serviceId": deduction["id"], "serviceFee.serviceName": deduction["name"],
            "serviceFee.customerType": deduction["source_type"], "serviceFee.custServiceType": deduction["customer_service_type"],
            "serviceFee.productSN": deduction["product_serial"], "serviceFee.remainAmount": deduction["remaining"],
            "serviceFee.unit": deduction["unit"], "serviceFee.nonceNumber": deduction["amount"],
        })
    payload.update({
        "opercache.feedbackType": flow, "opercache.isDeal": "2", "opercache.billType.id": subtype.get("id", ""),
        "opercache.dealMethod.id": method.get("id", ""), "opercache.closeReason.id": reason["id"],
        "opercache.functionPoint.id": point["id"], "opercache.feedBackType.id": (classification or category)["id"],
        "opercache.dealOpinion": args.opinion, "opercache.dealOpinionExt": args.opinion,
        "feedBack.problem": current.get("feedBackProblem", payload.get("feedBack.problem", "")),
    })
    next_action = close_route(session, ticket, current, subtype, method)
    if not is_true(next_action.get("isFinalStep")):
        raise KsmError("所选处理方式未解析为最终关单动作")
    action_id = next_action.get("actionId")
    payload["actionId"] = str(action_id) if type(action_id) is int else required(next_action, "actionId", "关单动作 ID")
    payload["feedBack.dealUser.id"] = ""
    payload["feedBack.isAuthService"] = "0"
    plan = {"action": "close", "number": args.number, "close_reason": reason["name"],
            "subtype": subtype.get("name", ""), "method": method.get("name", ""), "problem_type": category["name"],
            "problem_detail": (classification or {}).get("name", "")}
    if deduction:
        plan.update(service_item=deduction["name"], deduct_amount=deduction["amount"], service_unit=deduction["unit"])
    check = read_json_form(session, "/ccsp/opercache!checkSubmitFeedBack.action", "检查关单条件", payload)
    if not is_true(check.get("isBoolean")) or not is_true(check.get("isFinalStep")):
        raise KsmError("云客服未确认本次提交为最终关单环节")
    if not args.apply:
        return {**plan, "submitted": False}
    gate = read_json_form(session, "/ccsp/feedBack!checkDealStatus.action", "核对工单当前版本", {},
                          query={"feedbackId": ticket["ticket_id"], "lastUpdated": current["lastUpdated"]})
    if not is_true(gate.get("back")):
        raise KsmError("工单处理状态已改变，请刷新后核对")
    reply = read_json_form(session, CLOSE_SUBMIT, "关闭工单", payload, writing=True)
    if not is_true(reply.get("success")):
        raise KsmError("云客服未确认关单成功，请先查询工单当前状态")
    updated = show_ticket(session, "query", args.number)
    if updated["ticket_id"] != ticket["ticket_id"] or updated.get("status") not in CLOSED_STATES:
        raise KsmError("云客服已接收关单，查询结果尚未显示处理完成")
    return {**plan, "submitted": True, "status": updated["status"]}
