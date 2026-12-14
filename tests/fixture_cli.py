"""用于网页测试的本地 CLI 夹具。"""

import argparse
import base64
import json
import os
import sys
import tempfile
import time
from pathlib import Path


TICKET = {"number": "R00000000-0081", "ticket_id": "ticket-81", "subject": "开票接口响应超时", "product": "金蝶发票云",
          "version": "金蝶发票云 V5.0", "module": "开票服务", "type": "应用支持", "status": "已提交",
          "stage": "受理", "customer": "内部客户", "created_at": "2026-01-01 10:15", "assignee": "测试处理人"}
SECOND = {**TICKET, "number": "R00000000-0080", "ticket_id": "ticket-80", "subject": "发票查验结果查询", "module": "发票查验",
          "status": "处理完成", "created_at": "2026-01-01 09:20"}
DRAFT = {**TICKET, "number": "", "ticket_id": "draft-1", "subject": "未编号的反馈草稿", "status": "未提交", "assignee": ""}
RETURNED = {**TICKET, "status": "已退回"}
CATALOGS = {
    "product": [{"id": "prod-1", "name": "金蝶发票云"}],
    "transfer-product": [{"id": "prod-1", "name": "金蝶发票云"}, {"id": "prod-2", "name": "金蝶云·星瀚"}],
    "customer": [{"id": "cust-1", "name": "内部客户"}],
    "version": [{"id": "ver-1", "name": "金蝶发票云 V5.0"}],
    "module": [{"id": "v-mod-1", "name": "开票服务", "moduleId": "mod-1"}],
    "flow-type": [{"id": "4", "name": "应用支持"}, {"id": "8", "name": "技术支持"}],
    "handling-result": [{"id": "1", "name": "处理"}, {"id": "2", "name": "处理完成"}],
    "subtype": [{"id": "type-1", "name": "服务咨询"}],
    "method": [{"id": "method-1", "name": "指导解决"}],
    "transfer-module": [{"id": "v-mod-2", "name": "发票查验", "mid": "mod-2"}],
    "transfer-assignee": [{"id": "assignee-1", "name": "测试处理人"}, {"id": "assignee-2", "name": "第二候选"}],
    "close-reason": [{"id": "reason-1", "name": "未给方案-其他", "needs_service_type": 0}],
    "close-service-item": [{"id": "item-1", "name": "远程服务", "remaining": "2", "unit": "人天"}],
    "function-point": [{"id": "f-1", "name": "其他"}],
    "problem-type": [{"id": "p-1", "name": "信息咨询"}],
    "problem-detail": [{"id": "p-2", "name": "信息咨询"}],
}
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/F84AAAAASUVORK5CYII=")


def main():
    args = sys.argv[1:]
    if args[:1] == ["--no-open"]:
        args.pop(0)
    no_scan = args[:1] == ["--no-scan"]
    if no_scan:
        args.pop(0)
    mode = args.pop(0)
    if mode == "--version":
        print("0.4.1")
        return 0
    if mode == "form-contract":
        print(json.dumps({
            "create": {"required": ["customer", "serial", "flow_type", "contact", "mobile", "email", "title", "description"],
                       "dmp_required": ["product", "version", "module"], "serial_required": ["serial_module"],
                       "completion_required": ["opinion"], "service_required": ["service_type", "work_days"]},
            "transfer": {"required": ["number", "product", "version", "module", "assignee", "reason"]},
            "close": {"required": ["number", "reason", "function_point", "problem_type", "opinion"],
                      "classification_required": ["subtype", "method"], "classification_optional_nodes": ["N023", "N026"],
                      "detail_required": ["problem_detail"], "service_required": ["service_type", "work_days"],
                      "delay_required": ["delay_reason"], "flow_types": {"4": "应用支持", "5": "环境与运维支持", "8": "技术支持"}},
        }))
        return 0
    state = Path(os.environ["KD_KSM_STATE_DIR"])
    marker = state / "fixture-active"
    cookies = state / "session.cookies"
    if mode == "login" and not no_scan:
        profile_file = state.parent / "fixture-scan-profile.json"
        profile = (json.loads(profile_file.read_text(encoding="utf-8")) if profile_file.exists()
                   else {"id": "fixture-scan-user", "name": "扫码用户"})
        with tempfile.TemporaryDirectory(prefix="qr-", dir=state) as directory:
            qr = Path(directory) / "qr_login.png"
            qr.write_bytes(PNG)
            print(f"二维码位于 {qr}", file=sys.stderr, flush=True)
            time.sleep(1.1)
            cookies.write_text(json.dumps(profile), encoding="utf-8")
    if mode == "logout":
        marker.unlink(missing_ok=True)
        cookies.unlink(missing_ok=True)
        print("已退出。")
        return 0
    if not (marker.exists() or cookies.exists()):
        print("云客服会话未登录或已失效，请运行 login。", file=sys.stderr)
        return 1
    if mode in ("login", "status"):
        if "--json" in args:
            profile = json.loads(cookies.read_text(encoding="utf-8")) if cookies.exists() else None
            print(json.dumps({"account": profile}, ensure_ascii=False))
        else:
            print("云客服工单工作台会话有效。")
        return 0

    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("target", nargs="?")
    parser.add_argument("--view", default="pending")
    parser.add_argument("--page", type=int, default=1)
    parser.add_argument("--number")
    parser.add_argument("--search", default="")
    parser.add_argument("--flow-type")
    parser.add_argument("--handling-result")
    parser.add_argument("--product-id")
    parser.add_argument("--version-id")
    parser.add_argument("--module")
    parser.add_argument("--assignee")
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--subtype")
    parser.add_argument("--service-item")
    parser.add_argument("--deduct-amount")
    parser.add_argument("--options", action="store_true")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--claim", action="store_true")
    parsed, _ = parser.parse_known_args(args)
    transfer_number = parsed.number if mode == "options" and parsed.target == "transfer-product" else (
        parsed.target if mode in ("transfer", "transfer-defaults") else None
    )
    if mode == "transfer" and os.environ.get("KD_KSM_HTTP_TRACE") == "1":
        event = {
            "url": "https://ksm.example.com/ccsp/module-change",
            "method": "POST",
            "parameters": {"number": transfer_number, "Cookie": "fixture-pipe-cookie"},
            "response": {"http_status": 200, "body": {"accepted": True, "accessToken": "fixture-pipe-secret"}},
            "duration_ms": 12,
        }
        print("KSM_HTTP_TRACE " + json.dumps(event), file=sys.stderr)
    if transfer_number == "R00000000-0568":
        if parsed.view not in ("auto", "handled"):
            print("当前视图未找到这个工单编号，请核对编号或切换视图。", file=sys.stderr)
            return 1
        if (state / "fixture-transferred-ticket-closed").exists() and (parsed.view == "auto" or mode == "transfer"):
            print("工单已关闭，无法变更模块。", file=sys.stderr)
            return 1
    if mode == "list":
        scope = {"unsubmitted": (DRAFT,), "supplement": (), "returned": (RETURNED,)}
        rows = [row for row in scope.get(parsed.view, (TICKET, SECOND)) if not parsed.number or parsed.number in row["number"]]
        result = {"view": parsed.view, "page": parsed.page, "items": rows, "total": len(rows), "total_pages": 1}
    elif mode == "show":
        row = SECOND if parsed.target == SECOND["number"] else TICKET
        if parsed.view == "returned":
            row = RETURNED
        result = {**row, "description": "验收夹具记录。\n工单详情支持多行。"}
    elif mode == "create-defaults":
        result = {"mode": "dmp", "customer": CATALOGS["customer"][0], "serial": {"id": "serial-1", "name": "默认序列号"},
                  "contacts": {"contact": True, "mobile": True, "email": True}, "prefilled": {}}
        required = ["customer", "serial", "product", "version", "module", "flow_type", "contact", "mobile", "email", "title", "description"]
        visible = [*required, "project", "priority", "phone", "overseas_mobile", "system"]
        if parsed.flow_type == "4":
            visible.extend(("handling_result", "subtype", "method"))
            if parsed.handling_result == "2":
                visible.extend(("close_reason", "opinion"))
                required.append("opinion")
        result.update(visible_fields=visible, required_fields=required,
                      defaults={"method": CATALOGS["method"][0]} if parsed.subtype else {})
    elif mode == "transfer-defaults":
        result = {"number": parsed.target, "product": CATALOGS["product"][0], "version": CATALOGS["version"][0]}
        if parsed.product_id or parsed.version_id or parsed.module:
            if parsed.target == SECOND["number"]:
                print(json.dumps({"number": parsed.target}))
                return 0
            target = {}
            for name, selected, catalog in (("product", parsed.product_id, "transfer-product"),
                                             ("version", parsed.version_id, "version"),
                                             ("module", parsed.module, "transfer-module")):
                if selected:
                    match = next((item for item in CATALOGS[catalog] if selected in (item["id"], item["name"])), None)
                    if not match:
                        print(f"未找到目标{catalog}目录选项。", file=sys.stderr)
                        return 1
                    target[name] = match
            assignees = CATALOGS["transfer-assignee"] if parsed.module and not (state / "fixture-no-assignee").exists() else []
            result.update(target=target, default_assignee=assignees[0] if assignees else None, options={"assignee": assignees})
    elif mode == "close-defaults":
        result = {"can_close": parsed.target == TICKET["number"], "flow_type": "4", "node_code": "N024",
                  "delay_required": True, "delay_prefilled": False,
                  "product": CATALOGS["product"][0], "version": CATALOGS["version"][0], "module": CATALOGS["module"][0]}
        if parsed.options:
            required = ["number", "subtype", "method", "delay_reason"]
            visible = [*required, "product", "version", "module", "flow_type"]
            if parsed.subtype:
                closing = ["reason", "function_point", "problem_type", "opinion"]
                visible.extend([*closing, "service_item"])
                required.extend(closing)
                if parsed.service_item:
                    visible.append("deduct_amount")
                    required.append("deduct_amount")
            result.update(visible_fields=visible, required_fields=required, final_step=True if parsed.subtype else None,
                          defaults={"method": CATALOGS["method"][0]} if parsed.subtype else {})
    elif mode == "options":
        rows = [row for row in CATALOGS.get(parsed.target, []) if parsed.search in row["name"] or parsed.search in row["id"]]
        result = {"page": 1 if parsed.all else parsed.page, "total": len(rows), "kind": parsed.target, "items": rows}
    else:
        result = {"action": mode, "submitted": parsed.apply, "number": parsed.target or TICKET["number"]}
        if mode == "create":
            data = json.load(sys.stdin)
            result.update({"subject": data["title"], "customer": "内部客户", "product": "金蝶发票云", "module": "开票服务"})
        if mode == "transfer":
            if parsed.claim and parsed.apply:
                (state / "fixture-claimed").touch()
            if (state / "fixture-no-assignee").exists():
                print("目标模块没有可指派的处理人。", file=sys.stderr)
                return 1
            target_id = parsed.assignee or CATALOGS["transfer-assignee"][0]["id"]
            selected = next((item for item in CATALOGS["transfer-assignee"] if target_id in (item["id"], item["name"])), None)
            if selected is None:
                print("请选择有效的目标模块处理人。", file=sys.stderr)
                return 1
            result.update(assignee=selected["name"], assignee_id=selected["id"])
        if mode == "close" and parsed.service_item == "item-1":
            result.update(service_item=CATALOGS["close-service-item"][0]["name"], deduct_amount=parsed.deduct_amount)
        if parsed.apply:
            with (state / "fixture-applies").open("a", encoding="utf-8") as log:
                log.write(mode + "\n")
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
