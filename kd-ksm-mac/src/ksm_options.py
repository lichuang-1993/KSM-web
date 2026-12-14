"""客户、产品、模块和处理选项的只读查询。"""

import json
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser

from ksm_auth import KsmError
from ksm_forms import KsmForm
from ksm_tickets import AUTO_TRANSFER_VIEW, CLOSED_STATES, find_ticket, read_ticket_detail


CREATE_PAGE = "/ccsp/feedBackSubmit!save.action"
ASSIGN_PAGE = "/ccsp/feedBack!assignUsers.action"
SELECT_PAGE = "/system/commonSelect.action"
PROBLEM_PAGE = "/ccsp/feedbacktype!selectFeedbacktype.action"
DEAL_PAGE = "/ccsp/feedBack!dealFeedBack.action"
DEAL_PERMISSION = "/ccsp/feedBack!toRequestByPermission.action"


@dataclass(frozen=True)
class Catalog:
    key: str
    visible: str
    labels: str
    returned: str
    search: str
    id_field: str = "id"
    name_field: str = "name"


CATALOGS = {
    "customer": Catalog(
        "selectCustomerNew", "number,name,identityCode,custType,callingType,serviceLevel,serviceType",
        "客户编码,公司名称,服务识别码,公司类别,客户行业,客户级别,服务属性",
        "id,number,name,callingType,serviceLevel,serviceType,source", "c.name,c.identityCode,c.number",
    ),
    "product": Catalog("selectPartnerDMPProduct", "name", "产品名称", "id,name", "p.name,p.code"),
    "transfer-product": Catalog("selectProductByClass", "name", "产品名称", "id,name", "p.name,p.code"),
    "version": Catalog("selectVersion", "number", "版本号", "id,number", "v.mainProductName||v.releaseNumber,code", name_field="number"),
    "module": Catalog(
        "selectVersionModule", "versionModuleName,moduleName,moduleSortName", "模块,原料模块名称,原料模块分组",
        "versionModuleId,versionModuleName,moduleId,moduleSortName", "versionModuleName,vm.module.moduleSort.name",
        "versionModuleId", "versionModuleName",
    ),
    "transfer-module": Catalog(
        "selectModule", "versionType,versionModuleName,remark", "模块类别,版本模块名称,版本模块描述",
        "id,versionModuleName,mid", "v.module.moduleSort.name,v.versionModuleName,v.id", name_field="versionModuleName",
    ),
    "serial": Catalog(
        "selectProductNo", "productNo,productName,productClass,serviceEndDate", "产品序列号,产品名称,产品大类,服务到期时间",
        "productNo,serviceEndDate,productName,productClass,productId,versionNumber,tempServiceEndDate,source",
        "up.productNo,up.productName", "productNo", "productName",
    ),
    "project": Catalog("selectProject", "number,managerName", "项目号,项目经理", "id,number", "p.number", name_field="number"),
    "database": Catalog("selectICRMDataBase", "databaseName,databaseVersion", "数据库,版本",
                        "id,databaseName,databaseVersion", "databaseName", name_field="databaseName"),
    "system": Catalog("selectSystem", "name", "名称", "name,value", "name", id_field="value"),
    "patch-code": Catalog("selectPatchVersionNum", "name,code", "补丁名称,补丁编号", "id,name,code", "p.name,p.code"),
    "patch-group": Catalog("selectpatchGroup", "name", "开发组名称", "id,name", "p.name,p.id"),
    "serial-module": Catalog("selectICRMModule", "moduleName", "模块名称", "moduleName,iModuleId",
                             "um.productMaterialName", "iModuleId", "moduleName"),
    "function-point": Catalog("selectFunction", "code,name", "功能点编码,功能点名称", "id,code,name", "code,name"),
}
CREATE_SELECTS = {"flow-type": "feedbackType", "handling-result": "handleResult", "priority": "troubleLevel"}
DEAL_SELECTS = {"deal-flow-type": "fType", "deal-priority": "troubleLevel_d",
                "deal-handling-result": "handleResult", "cloud-type": "cloudType"}
JSON_OPTIONS = {
    "subtype": ("/ccsp/feedBack!listBillClass.action", "billClass"),
    "method": ("/ccsp/feedBack!listDealMethod.action", "dealMethodName"),
    "close-reason": ("/ccsp/closereason!listCloseReason.action", "name"),
    "close-service": ("/ccsp/closeservicetype!listCloseServiceType.action", "name"),
}
OPTION_KINDS = (*CATALOGS, *CREATE_SELECTS, *DEAL_SELECTS, *JSON_OPTIONS,
                "assignee", "transfer-assignee", "close-service-item", "problem-type", "problem-detail")


class CatalogParser(HTMLParser):
    def __init__(self, catalog, html):
        super().__init__()
        self.catalog = catalog
        self.items = []
        self.text = []
        self.found = False
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "table" and "tableNormal" in (attrs.get("class") or "").split():
            self.found = True
        if tag != "tr" or not self.found:
            return
        identifier = attrs.get(self.catalog.id_field.lower())
        name = attrs.get(self.catalog.name_field.lower())
        if identifier and name:
            item = {
                key: attrs[key.lower()] for key in self.catalog.returned.split(",")
                if key not in (self.catalog.id_field, self.catalog.name_field) and attrs.get(key.lower())
            }
            self.items.append({"id": identifier, "name": name, **item})

    def handle_data(self, data):
        self.text.append(data)

    def result(self, page):
        text = "".join(self.text)
        count = re.search(r"共\s*([0-9]+)\s*条", text)
        if not self.found and not count and "没有符合条件的记录" not in text:
            raise KsmError("无法识别云客服选项页面")
        total = int(count[1]) if count else None
        if not self.items and total not in (0, None):
            raise KsmError("云客服选项页有记录，但缺少可识别的选项标识")
        return {"page": page, "total": total, "items": self.items}


def create_form(session):
    return KsmForm("commit", session.get_page(CREATE_PAGE, "读取新建工单表单", {}))


def assign_form(session, ticket_id):
    return KsmForm("assignFeedbackForm", session.get_page(ASSIGN_PAGE, "读取指派选项", {"id": ticket_id}))


def deal_allowed(session, ticket_id):
    reply = read_json_form(session, DEAL_PERMISSION, "检查工单处理权限", {}, query={"feedBackId": ticket_id})
    if type(reply.get("dealingStatus")) is not bool:
        raise KsmError("处理权限回执格式异常")
    return reply["dealingStatus"]


def deal_form(session, ticket):
    identifier = ticket["ticket_id"]
    form = KsmForm("opercacheForm", session.get_page(DEAL_PAGE, "读取工单处理表单", {"feedBackId": identifier}))
    if form.by_id.get("fid") != identifier or not form.by_id.get("lastUpdated"):
        raise KsmError("处理表单的工单身份或版本校验失败")
    if form.by_id.get("number", ticket["number"]) != ticket["number"]:
        raise KsmError("处理表单的工单编号与列表不一致")
    return form


def deal_select_options(form, kind):
    options = form.selects.get(DEAL_SELECTS[kind], [])
    current = form.by_id
    flow = current.get("fType")
    node = current.get("nodeCode")
    excluded = set()
    if kind == "deal-flow-type":
        if (current.get("hasRedLightPerm") != "true" and node != "N026") or node not in ("N004", "N026", "N006", "N033", "N024"):
            excluded.add("6")
        allowed = current.get("nodeCanChangeType", "").split(",")
        if current.get("nodeCanChangeType"):
            options = [item for item in options if item["id"] in allowed]
    elif kind == "deal-handling-result":
        if flow != "2":
            excluded.add("0")
        if flow != "4":
            excluded.add("2")
    elif kind == "deal-priority":
        if flow == "6":
            options = [item for item in options if item["id"] in ("0", "-1")]
        else:
            excluded.update(("0", "-1"))
        if current.get("feedbackTroublelevel") == "1":
            excluded.add("5")
    return [item for item in options if item["id"] not in excluded]


def read_json_form(session, path, phase, params, *, query=None, writing=False):
    body = session.post_form(path, phase, params, params=query, writing=writing)
    try:
        data = json.loads(body)
    except ValueError as exc:
        data = None
        if writing:
            raise KsmError(f"{phase}回执未确认，请先核对工单状态") from exc
    if not isinstance(data, dict):
        raise KsmError(f"{phase}返回格式异常")
    return data


def catalog_options(session, kind, filters, page=1, search=None):
    catalog = CATALOGS[kind]
    params = {
        "type": "single", "hqlKey": catalog.key, "visibleFields": catalog.visible,
        "visibleFieldsText": catalog.labels, "returnFields": catalog.returned, "searchFields": catalog.search,
    }
    if filters:
        params["paramValues"] = json.dumps(filters, ensure_ascii=False, separators=(",", ":"))
    if kind == "customer":
        # 客户选择器沿用网页的服务人员或实施人员范围。
        params["filterHql"] = (
            " (instr(',' || c.servicePeople||',',','|| :currentUserId || ',')!=0 "
            "or instr(',' || c.implementPeople||',',','|| :currentUserId || ',')!=0) "
        )
        params["groupAlias"] = "g"
        params["visibleFieldsWidth"] = "18%,25%,14%,12%,13%,13%,13%"
    if page > 1:
        params["currentPage"] = page
    if search:
        params["searchText"] = search
    body = session.get_page(SELECT_PAGE, "查询云客服选项", params)
    return CatalogParser(catalog, body).result(page)


def catalog_pages(session, kind, filters, search=None):
    result = catalog_options(session, kind, filters, search=search)
    total = result["total"]
    page = 1
    page_size = count = len(result["items"])
    yield result
    while total is not None and count < total:
        page += 1
        more = catalog_options(session, kind, filters, page, search)
        if not more["items"] or more["total"] != total or len(more["items"]) > page_size:
            raise KsmError("选项目录在翻页时发生变化，请重新查询")
        count += len(more["items"])
        yield more


def all_catalog_options(session, kind, filters, search=None):
    items = {}
    for page in catalog_pages(session, kind, filters, search):
        for option in page["items"]:
            prior = items.setdefault(option["id"], option)
            if prior != option:
                raise KsmError("选项目录返回了内容不同的重复标识，请重新查询")
    return {"page": 1, "total": len(items), "items": list(items.values())}


def choose_option(items, value, label):
    matches = [item for item in items if value in (item["id"], item["name"])]
    if len(matches) != 1:
        raise KsmError(f"{label}未找到唯一有效选项，请查询后使用选项 ID")
    return matches[0]


def method_options(session, subtype_id, handling_result, node_code=None):
    items = json_options(session, "method", {"billClass": subtype_id})
    excluded = set()
    if handling_result == "2":
        excluded.add("服务派单")
    if node_code == "N004":
        excluded.add("待确认")
    return [item for item in items if item["name"] not in excluded]


def choose_catalog(session, kind, filters, value):
    # 名称走网页搜索。复制自 options 的标识可能无法用网页文本搜索匹配。
    matches = all_catalog_options(session, kind, filters, search=value)["items"]
    exact = [item for item in matches if value in (item["id"], item["name"])]
    if not exact and re.fullmatch(r"[A-Za-z0-9_-]{12,}", value):
        for page in catalog_pages(session, kind, filters):
            exact = [item for item in page["items"] if item["id"] == value]
            if exact:
                if any(item != exact[0] for item in exact):
                    raise KsmError("选项目录返回了内容不同的重复标识，请重新查询")
                return exact[0]
    return choose_option(exact, value, kind)


def transfer_users(session, ticket_id, product_id, version_id, module_id):
    data = read_json_form(session, "/ccsp/feedBack!getStepUser.action", "读取目标模块处理人", {
        "feedBackId": ticket_id, "productId": product_id, "versionId": version_id, "moduleId": module_id,
    })
    users = data.get("ulist")
    if not isinstance(users, list):
        raise KsmError("云客服未返回目标模块处理人列表")
    default = data.get("sponer")
    if isinstance(default, dict) and default.get("id"):
        users = [default, *users]
    options = {}
    for user in users:
        if not isinstance(user, dict) or not user.get("id") or not isinstance(user.get("realName"), str):
            raise KsmError("目标模块处理人列表缺少姓名或标识")
        key = str(user["id"])
        name = f'{user["realName"]}({user["name"]})' if user.get("name") else user["realName"]
        options.setdefault(key, {"id": key, "name": name, "real_name": user["realName"]})
    return list(options.values())


def problem_options(session, product_id):
    form = KsmForm(None, session.get_page(PROBLEM_PAGE, "读取问题分类", {"pid": product_id, "fbtypdid": ""}))
    if "feedbackType" not in form.selects:
        raise KsmError("云客服未返回预期的问题分类页面")
    return form.selects["feedbackType"]


def problem_details(session, category):
    body = session.get_page("/ccsp/feedbacktype!selectFeedbackTypeDetails.action", "读取问题分类明细", {"pid": category})
    try:
        data = json.loads(body)
    except ValueError as exc:
        raise KsmError("问题分类明细返回格式异常") from exc
    return parse_option_list(data, "name")


def close_service_items(session, ticket_id, current):
    if current.get("fType") not in ("0", "1", "4", "5", "7", "9"):
        return []
    data = read_json_form(session, "/ccsp/serviceFee!feedBackServiceFee.action", "查询关单服务项目", {
        "feedbackId": ticket_id, "custServiceType": "40" if current.get("nodeCode") == "N021" else "60",
    })
    items = data.get("list")
    if "list" in data and items is None:
        return []
    if not isinstance(items, list):
        raise KsmError("云客服未返回可识别的服务项目")
    options = []
    for item in items:
        if (not isinstance(item, dict) or not item.get("serviceFeeId")
                or not isinstance(item.get("serviceName"), str) or not item["serviceName"]):
            raise KsmError("云客服服务项目缺少名称或标识")
        try:
            remaining = Decimal(str(item.get("remainAmount")))
        except InvalidOperation as exc:
            raise KsmError("云客服服务项目的剩余次数有误") from exc
        if not remaining.is_finite() or remaining < 0:
            raise KsmError("云客服服务项目的剩余次数有误")
        options.append({
            "id": str(item["serviceFeeId"]), "name": item["serviceName"],
            "remaining": str(remaining), "unit": "人天" if str(item.get("unit")) == "2" else item.get("unit", ""),
            "begin_date": item.get("beginDate") or "", "end_date": item.get("endDate") or "",
            "source_type": item.get("sourceType", ""), "customer_service_type": item.get("custServiceType", ""),
            "product_serial": item.get("productSn", ""),
        })
    return sorted(options, key=lambda item: (not item["end_date"], str(item["end_date"]), Decimal(item["remaining"])))


def public_service_items(items):
    return [{key: value for key, value in item.items() if key not in ("product_serial", "customer_service_type")} for item in items]


def json_options(session, kind, params):
    path, label = JSON_OPTIONS[kind]
    data = read_json_form(session, path, "查询云客服选项", params)
    return parse_option_list(data, label)


def parse_option_list(data, label):
    rows = data.get("list") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise KsmError("云客服未返回预期的选项列表")
    result = []
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get(label), str) or not row.get("id"):
            raise KsmError("云客服选项缺少名称或标识")
        item = {"id": str(row["id"]), "name": row[label]}
        if "needServiceType" in row:
            item["needs_service_type"] = row["needServiceType"]
        result.append(item)
    return result


def require_option(value, flag):
    if value is None or not value.strip():
        raise KsmError(f"此选项查询需要 {flag}")
    return value.strip()


def transfer_product_filters(detail):
    if "product_serial" not in detail:
        raise KsmError("云客服详情缺少产品序列号字段，无法查询目标产品")
    return {"status": 1, "productNo": detail["product_serial"]}


def query_options(session, args):
    kind = args.kind
    if kind in CATALOGS:
        params = {}
        if kind in ("customer", "product", "version", "module", "transfer-module", "database", "function-point", "patch-group"):
            params["status"] = 1
        if kind in ("product", "serial", "project"):
            customer_id = args.customer_id or create_form(session).by_id.get("customerId")
            params["customerId"] = require_option(customer_id, "--customer-id")
        if kind == "transfer-product":
            ticket = find_ticket(session, args.view, require_option(args.number, "--number"))
            detail = read_ticket_detail(session, ticket)
            if args.view == AUTO_TRANSFER_VIEW and detail.get("status") in CLOSED_STATES:
                raise KsmError("工单已关闭，无法变更模块")
            params = transfer_product_filters(detail)
        if kind == "version":
            params["productId"] = require_option(args.product_id, "--product-id")
        if kind in ("module", "transfer-module"):
            params["versionId"] = require_option(args.version_id, "--version-id")
        if kind in ("database", "serial-module"):
            params["productNo"] = require_option(args.serial, "--serial")
        if kind == "function-point":
            params["moduleId"] = require_option(args.module_id, "--module-id")
        if args.all:
            return {"kind": kind, **all_catalog_options(session, kind, params, args.search)}
        return {"kind": kind, **catalog_options(session, kind, params, args.page, args.search)}

    if kind == "close-service-item":
        ticket = find_ticket(session, args.view, require_option(args.number, "--number"))
        if ticket.get("status") in CLOSED_STATES:
            options = []
        else:
            if not deal_allowed(session, ticket["ticket_id"]):
                raise KsmError("当前账号没有权限读取该工单的服务项目")
            options = public_service_items(close_service_items(session, ticket["ticket_id"], deal_form(session, ticket).by_id))
    elif kind in CREATE_SELECTS:
        options = create_form(session).selects.get(CREATE_SELECTS[kind], [])
        if kind == "handling-result":
            options = [item for item in options if item["id"] in ("1", "2")]
    elif kind == "problem-type":
        options = problem_options(session, require_option(args.product_id, "--product-id"))
    elif kind == "problem-detail":
        options = problem_details(session, require_option(args.problem_type_id, "--problem-type-id"))
    elif kind == "method":
        options = method_options(session, require_option(args.subtype_id, "--subtype-id"), args.handling_result, args.node_code)
    elif kind in ("assignee", "transfer-assignee", *DEAL_SELECTS):
        number = require_option(args.number, "--number")
        ticket = find_ticket(session, args.view, number)
        ticket_id = ticket["ticket_id"]
        if kind == "transfer-assignee":
            options = []
            if ticket.get("status") not in CLOSED_STATES:
                options = transfer_users(session, ticket_id,
                                         require_option(args.product_id, "--product-id"),
                                         require_option(args.version_id, "--version-id"),
                                         require_option(args.module_id, "--module-id"))
        elif kind == "assignee":
            options = assign_form(session, ticket_id).selects.get("dealUserId", [])
        else:
            if not deal_allowed(session, ticket_id):
                raise KsmError("当前账号没有权限读取该工单的处理表单")
            options = deal_select_options(deal_form(session, ticket), kind)
    else:
        params = {}
        if kind == "subtype":
            params = {"type": args.flow_type, "isDeal": args.handling_result}
        if kind == "close-service":
            if not (args.product_id or args.module_id):
                raise KsmError("请提供产品 ID，或序列号模块 ID 和客户产品 ID")
            params = {
                "productid": args.product_id or "",
                "iModuleId": args.module_id or "",
                "upProductId": args.customer_product_id or "",
            }
        options = json_options(session, kind, params)
    if args.search:
        term = args.search.casefold()
        options = [option for option in options if term in option["name"].casefold() or term in option["id"].casefold()]
    if args.all:
        return {"kind": kind, "page": 1, "total": len(options), "items": options}
    start = (args.page - 1) * 20
    return {"kind": kind, "page": args.page, "total": len(options), "items": options[start:start + 20]}
