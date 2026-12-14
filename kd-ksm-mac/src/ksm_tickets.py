"""读取云客服工单的服务端 HTML 页面。"""

import re
from html.parser import HTMLParser

from ksm_auth import KsmError


FEEDBACK_STATUSES = {
    "unsubmitted": ("未提交", "0"),
    "submitted": ("已提交", "1"),
    "supplement": ("补充资料", "7"),
    "returned": ("已退回", "6"),
}
VIEWS = {
    "pending": ("我待处理的反馈", "/ccsp/feedBack!waitDeallist.action", {}),
    "available": ("我可处理的反馈", "/ccsp/feedBack!list.action", {}),
    "handled": ("我已处理的反馈", "/ccsp/feedBack!myDealList.action", {}),
    **{
        view: (f"我的反馈·{label}", "/ccsp/feedBackSubmit!submitList.action", {"status": status})
        for view, (label, status) in FEEDBACK_STATUSES.items()
    },
    "watched": ("我关注的反馈", "/ccsp/allFeedback!concernList.action", {}),
    "customers": ("我的客户反馈", "/ccsp/allFeedback!myCustomerFeedbackList.action", {}),
    "query": ("反馈查询", "/ccsp/allFeedback!allFeedbackList.action", {}),
}
WORK_VIEWS = tuple(view for view in VIEWS if view == "submitted" or view not in FEEDBACK_STATUSES)
AUTO_TRANSFER_VIEW = "auto"
TRANSFER_VIEWS = (*WORK_VIEWS, AUTO_TRANSFER_VIEW)
TRANSFER_LOOKUP_ORDER = ("available", *(view for view in WORK_VIEWS if view != "available"))
DETAIL_PATH = "/ccsp/feedBack!lookFeedBack.action"
CLOSED_STATES = {"处理完成", "处理关闭"}
LIST_COLUMNS = {
    "feedbackNo": "number",
    "number": "number",
    "title": "subject",
    "status": "status",
    "type": "type",
    "nodeName": "stage",
    "realName": "assignee",
    "customerName": "customer",
    "productName": "product",
    "versionNumber": "version",
    "moduleName": "module",
    "upProductName": "customer_product",
    "upVersionNumber": "customer_version",
    "productModule": "customer_module",
    "inputDate": "created_at",
    "finalReplyDate": "final_reply_at",
    "source": "source",
}
DETAIL_INPUTS = {
    "feedBackId": "ticket_id",
    "number": "number",
    "product": "product",
    "version": "version",
    "module": "module",
    "productNo": "product_serial",
}
DETAIL_LABELS = {
    "主题": "subject",
    "问题描述": "description",
    "状态": "status",
    "公司名称": "customer",
}
NEEDS_SEARCH = "进入时默认不显示数据，请通过条件检索。"
NO_RESULTS = "没有符合条件的记录。"


def cell_text(parts):
    return " ".join("".join(parts).split())


class TicketListParser(HTMLParser):
    def __init__(self, *, allow_missing_number=False):
        super().__init__()
        self.allow_missing_number = allow_missing_number
        self.section = None
        self.div_depth = 0
        self.section_depth = 0
        self.columns = []
        self.rows = []
        self.row = None
        self.cell = None
        self.footer = []
        self.notice = []
        self.max_page = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        classes = (attrs.get("class") or "").split()
        if tag == "div":
            self.div_depth += 1
            if self.section is None:
                if attrs.get("id") == "model_body":
                    self.section = "rows"
                elif "list-foot" in classes:
                    self.section = "footer"
                elif "nodata" in classes:
                    self.section = "notice"
                self.section_depth = self.div_depth
        if self.section == "rows":
            if tag == "col":
                self.columns.append(next((LIST_COLUMNS[c] for c in classes if c in LIST_COLUMNS), None))
            elif tag == "tr" and attrs.get("id"):
                self.row = (attrs["id"], [])
            elif tag == "td" and self.row is not None:
                self.cell = []
        elif self.section == "footer" and attrs.get("id") == "btnGo":
            value = attrs.get("maxrec") or ""
            if value.isascii() and value.isdecimal():
                self.max_page = int(value)

    def handle_endtag(self, tag):
        if tag == "td" and self.cell is not None and self.row is not None:
            self.row[1].append(cell_text(self.cell))
            self.cell = None
        elif tag == "tr" and self.row is not None:
            self.rows.append(self.row)
            self.row = None
        elif tag == "div":
            if self.div_depth == self.section_depth:
                self.section = None
            self.div_depth -= 1

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)
        elif self.section == "notice":
            self.notice.append(data)
        elif self.section == "footer":
            self.footer.append(data)

    def result(self, page):
        notice = cell_text(self.notice)
        if not self.columns and notice in (NEEDS_SEARCH, NO_RESULTS):
            return {"page": page, "total": 0, "total_pages": 0, "needs_search": notice == NEEDS_SEARCH, "items": []}
        number_columns = (0, 1) if self.allow_missing_number else (1,)
        if self.columns.count("number") not in number_columns or self.columns.count("subject") != 1:
            raise KsmError("无法识别工单列表，请检查账号权限或页面结构")
        items = []
        seen_ids = set()
        for ticket_id, cells in self.rows:
            if len(cells) != len(self.columns) or ticket_id in seen_ids:
                raise KsmError("云客服返回的工单列表结构异常")
            seen_ids.add(ticket_id)
            item = {key: value for key, value in zip(self.columns, cells) if key is not None}
            if not item.setdefault("number", "") and not self.allow_missing_number:
                raise KsmError("云客服列表返回了没有编号的工单")
            item["ticket_id"] = ticket_id
            items.append(item)
        match = re.search(r"共\s*([0-9]+)\s*条", "".join(self.footer))
        total = int(match[1]) if match else None
        total_pages = self.max_page
        if total_pages is None and total == len(items) and page == 1:
            total_pages = int(bool(items))
        return {"page": page, "total": total, "total_pages": total_pages, "needs_search": False, "items": items}


class TicketDetailParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.fields = {}
        self.cell = None
        self.label = None
        self.value = None
        self.heading = []
        self.heading_spans = []
        self.heading_span_depth = 0
        self.in_heading = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "h1" and "h2Title" in (attrs.get("class") or "").split() and not self.heading:
            self.in_heading = True
        if tag == "span" and self.in_heading:
            if not self.heading_span_depth:
                self.heading_spans.append([])
            self.heading_span_depth += 1
        if tag == "td":
            self.cell = []
            self.value = None
        elif tag == "input":
            value = (attrs.get("value") or "").strip()
            key = DETAIL_INPUTS.get(attrs.get("id"))
            if key:
                old = self.fields.setdefault(key, value)
                if key in ("number", "ticket_id") and old != value:
                    raise KsmError("工单查看页返回了冲突的编号")
            if self.cell is not None and self.label and attrs.get("type") == "text" and self.value is None:
                self.value = value
        elif tag in ("br", "div", "li", "p") and self.cell is not None:
            self.cell.append("\n")

    def handle_endtag(self, tag):
        if tag == "h1":
            self.in_heading = False
            self.heading_span_depth = 0
        elif tag == "span" and self.heading_span_depth:
            self.heading_span_depth -= 1
        if tag == "td" and self.cell is not None:
            if self.label:
                lines = "".join(self.cell).splitlines()
                text = "\n".join(line.strip() for line in lines if line.strip())
                self.fields.setdefault(self.label, text if self.value is None else self.value)
            self.label = DETAIL_LABELS.get(cell_text(self.cell).rstrip("：:"))
            self.cell = None
        elif tag == "tr":
            self.label = None

    def handle_data(self, data):
        if self.in_heading:
            self.heading.append(data)
        if self.heading_span_depth:
            self.heading_spans[-1].append(data)
        if self.cell is not None:
            self.cell.append(data)

    def result(self, summary):
        if any(self.fields.get(key) != summary[key] for key in ("number", "ticket_id")):
            raise KsmError("查看页的工单身份与列表不一致，未返回详情")
        if "subject" not in self.fields or "description" not in self.fields:
            raise KsmError("无法识别工单查看页的主题或问题描述")
        result = dict(summary)
        for key, value in self.fields.items():
            if key in ("product", "version", "module") and result.get(key):
                continue
            if value or key not in result:
                result[key] = value
        for span in self.heading_spans:
            assignee = re.fullmatch(r"处理人\s*[：:]\s*(.*)", cell_text(span))
            if assignee:
                result["assignee"] = assignee[1]
                break
        else:
            assignee = re.search(r"处理人\s*[：:]\s*(.*?)\s*(?:状态\s*[：:]|$)", cell_text(self.heading))
            if assignee and assignee[1] and not result.get("assignee"):
                result["assignee"] = assignee[1]
        return result


def list_tickets(session, view, page, number=None):
    label, path, defaults = VIEWS[view]
    params = {**defaults, "currentPage": page}
    if number is not None:
        params["quickSearch"] = number
    parser = TicketListParser(allow_missing_number=view == "unsubmitted")
    parser.feed(session.get_page(path, "读取工单列表", params))
    parser.close()
    return {"view": view, "view_label": label, **parser.result(page)}


def find_ticket(session, view, number):
    scopes = TRANSFER_LOOKUP_ORDER if view == AUTO_TRANSFER_VIEW else (view,)
    for scope in scopes:
        results = list_tickets(session, scope, 1, number)
        matches = [row for row in results["items"] if row["number"] == number]
        if len(matches) > 1:
            raise KsmError("当前视图返回多个同编号工单，无法确认要查看的记录")
        if matches:
            return matches[0]
    if view == AUTO_TRANSFER_VIEW:
        raise KsmError("操作账号的工单列表中未找到该编号，请核对工单编号和账号权限")
    raise KsmError("当前视图未找到这个工单编号，请核对编号或切换视图")


def read_ticket_detail(session, summary):
    parser = TicketDetailParser()
    parser.feed(session.get_page(DETAIL_PATH, "读取工单详情", {"feedBackId": summary["ticket_id"]}))
    parser.close()
    return parser.result(summary)


def show_ticket(session, view, number):
    detail = read_ticket_detail(session, find_ticket(session, view, number))
    detail.pop("product_serial", None)
    return detail
