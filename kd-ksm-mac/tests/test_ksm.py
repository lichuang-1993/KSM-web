import json
import sys
import unittest
from email.message import Message
from io import BytesIO, StringIO
from urllib.error import HTTPError
from urllib.request import Request
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import ksm_actions as actions
import ksm_auth as auth
from ksm_contract import FORM_RULES, check_required, close_classification_required, product_mode
from ksm_forms import KsmForm
from ksm_http_audit import TRACE_PREFIX, TracedOpener
import ksm_options as options
import ksm_tickets as tickets


NUMBER = "R00000000-0001"
TICKET = {"number": NUMBER, "ticket_id": "row-1", "module": "原模块", "subject": "工单测试", "status": "已提交"}


class AccessTests(unittest.TestCase):
    def test_upstream_audit_keeps_business_payload_and_masks_credentials(self):
        headers = Message()
        headers["Content-Type"] = "application/json"
        address = "https://ksm.kingdee.com/ccsp/module-change"
        reply = BytesIO(b'{"submitted":true,"token":"fixture-upstream-token","status":"updated"}')
        reply.headers = headers
        reply.geturl = lambda: address
        reply.getcode = lambda: 200
        opener = TracedOpener(Mock())
        opener.opener.open.return_value = reply
        request = Request(address + "?ticket=fixture-sso&versionId=version-1",
                          data=b"module=module-1&password=fixture-private-password")
        with patch("sys.stderr", new_callable=StringIO) as logs:
            with opener.open(request, timeout=2) as result:
                self.assertIn(b'"submitted":true', result.read())
        event = json.loads(logs.getvalue().removeprefix(TRACE_PREFIX))
        self.assertEqual((event["url"], event["method"]), (address, "POST"))
        self.assertEqual(event["parameters"]["query"]["versionId"], "version-1")
        self.assertEqual(event["parameters"]["form"]["module"], "module-1")
        self.assertTrue(event["response"]["body"]["submitted"])
        for value in ("fixture-sso", "fixture-private-password", "fixture-upstream-token"):
            self.assertNotIn(value, logs.getvalue())

    def test_upstream_http_failure_logs_status_and_masks_qr_address(self):
        address = "https://yunzhijia.com/image/erloginpic/fixture-private-qr"
        failed = HTTPError(address, 403, "Forbidden", None, None)
        opener = TracedOpener(Mock())
        opener.opener.open.side_effect = failed
        with patch("sys.stderr", new_callable=StringIO) as logs, self.assertRaises(HTTPError) as raised:
            opener.open(Request(address), timeout=2)
        self.assertIs(raised.exception, failed)
        self.assertNotIn("fixture-private-qr", logs.getvalue())
        event = json.loads(logs.getvalue().removeprefix(TRACE_PREFIX))
        self.assertEqual(event["response"]["http_status"], 403)

    def test_upstream_small_json_error_keeps_reason_and_masks_token(self):
        address = "https://ksm.kingdee.com/ccsp/module-change;jsessionid=fixture-session-id"
        headers = Message()
        raw = b'{"error":"bad field","token":"fixture-error-token"}'
        headers["Content-Type"] = "application/json"
        headers["Content-Length"] = str(len(raw))
        opener = TracedOpener(Mock())
        opener.opener.open.side_effect = HTTPError(address, 422, "Unprocessable Entity", headers, BytesIO(raw))
        with patch("sys.stderr", new_callable=StringIO) as logs, self.assertRaises(HTTPError):
            opener.open(Request(address), timeout=2)
        event = json.loads(logs.getvalue().removeprefix(TRACE_PREFIX))
        self.assertEqual(event["response"]["body"]["error"], "bad field")
        self.assertNotIn("fixture-session-id", logs.getvalue())
        self.assertNotIn("fixture-error-token", logs.getvalue())

    def test_profile_uses_person_id_and_name_when_other_keys_end_in_the_same_text(self):
        session = auth.KsmSession(open_qr=False)
        session.jar = [SimpleNamespace(domain=".yunzhijia.com")]
        profile = BytesIO("var info = {eid:'company', username:'login', id:'person', name:'测试员'}".encode())
        with patch.object(auth.cloud, "_request", return_value=profile):
            self.assertEqual(session.identity(), {"id": "person", "name": "测试员"})

    def test_no_scan_stops_without_opening_a_qr_for_an_expired_account(self):
        session = auth.KsmSession(open_qr=False)
        with patch.object(session, "_scan") as scan:
            with self.assertRaisesRegex(auth.KsmError, "会话未登录或已失效"):
                session.ensure_login(allow_scan=False)
        scan.assert_not_called()

    def test_uses_fresh_passport_url_and_rejects_unexpected_origin(self):
        url = ("https://passport.kingdee.com/passport/thirdpart/connect/yzj_login?appid=500031785"
               "&client_id=500031785&ticket=fixture%2Bticket&expire_time=2000000")
        reply = {"success": True, "errorCode": 0, "data": {"appid": "500031785", "url": url}}
        with patch.object(auth.time, "time", return_value=1000):
            self.assertEqual(auth.app_login_url(reply), url)
            reply["data"]["url"] = url.replace("passport.kingdee.com", "passport.kingdee.com.example.org")
            with self.assertRaises(auth.KsmError) as error:
                auth.app_login_url(reply)
            self.assertNotIn("fixture", str(error.exception))


class LookupTests(unittest.TestCase):
    def test_auto_transfer_lookup_finds_exact_number_in_handled_scope(self):
        session = Mock()
        partial = {**TICKET, "number": NUMBER + "0"}
        with patch.object(tickets, "list_tickets", side_effect=[
            {"items": [partial]}, {"items": []}, {"items": [TICKET]},
        ]) as lists:
            self.assertEqual(tickets.find_ticket(session, tickets.AUTO_TRANSFER_VIEW, NUMBER), TICKET)
            self.assertEqual([call.args[1:] for call in lists.call_args_list],
                             [(view, 1, NUMBER) for view in ("available", "pending", "handled")])
        session.post_form.assert_not_called()

    def test_auto_lookup_stops_on_ambiguous_ticket_or_scope_error(self):
        session = Mock()
        duplicate = {**TICKET, "ticket_id": "row-2"}
        with patch.object(tickets, "list_tickets", return_value={"items": [TICKET, duplicate]}) as lists:
            with self.assertRaisesRegex(auth.KsmError, "多个同编号"):
                tickets.find_ticket(session, tickets.AUTO_TRANSFER_VIEW, NUMBER)
            lists.assert_called_once_with(session, "available", 1, NUMBER)
        with patch.object(tickets, "list_tickets", side_effect=auth.KsmError("读取工单列表失败")) as lists:
            with self.assertRaisesRegex(auth.KsmError, "读取工单列表失败"):
                tickets.find_ticket(session, tickets.AUTO_TRANSFER_VIEW, NUMBER)
            lists.assert_called_once_with(session, "available", 1, NUMBER)

    def test_auto_transfer_product_checks_closed_ticket_before_listing_options(self):
        session = Mock()
        args = SimpleNamespace(kind="transfer-product", view=tickets.AUTO_TRANSFER_VIEW, number=NUMBER)
        with (
            patch.object(options, "find_ticket", return_value=TICKET),
            patch.object(options, "read_ticket_detail", return_value={**TICKET, "status": "处理关闭"}),
            patch.object(options, "catalog_options") as catalog,
        ):
            with self.assertRaisesRegex(auth.KsmError, "工单已关闭"):
                options.query_options(session, args)
            catalog.assert_not_called()

    def test_my_feedback_status_queries_keep_owner_scope_and_allow_unnumbered_drafts(self):
        session = Mock()
        empty = '<div class="nodata">没有符合条件的记录。</div>'
        for view, status in (("unsubmitted", "0"), ("submitted", "1"), ("supplement", "7"), ("returned", "6")):
            with self.subTest(view=view):
                session.get_page.return_value = empty
                result = tickets.list_tickets(session, view, 3, NUMBER)
                self.assertEqual(result["items"], [])
                self.assertEqual(session.get_page.call_args.args[0], "/ccsp/feedBackSubmit!submitList.action")
                self.assertEqual(session.get_page.call_args.args[2], {"status": status, "currentPage": 3, "quickSearch": NUMBER})
        session.get_page.return_value = ('<div id="model_body"><table><col class="title">'
                                         '<tr id="draft-1"><td>草稿主题</td></tr></table></div>')
        draft, = tickets.list_tickets(session, "unsubmitted", 1)["items"]
        self.assertEqual(draft, {"number": "", "ticket_id": "draft-1", "subject": "草稿主题"})
        with self.assertRaisesRegex(auth.KsmError, "无法识别工单列表"):
            tickets.list_tickets(session, "pending", 1)
        session.post_form.assert_not_called()

    def test_lists_server_columns_and_reads_only_matching_detail(self):
        body = f'''<div id="model_body"><table><col class="hide"><col class="title"><col class="feedbackNo">
        <tr id="row-1"><td></td><td>工单测试</td><td>{NUMBER}</td></tr></table></div>
        <div class="list-foot"><li>共<span>1</span>条</li></div>'''
        detail = f'''<input id="feedBackId" value="row-1"><input id="number" value="{NUMBER}">
        <input id="productNo" value="private-serial">
        <h1 class="h2Title">单号：{NUMBER}<p><span>责任人：他人</span><span>处理人：<span>测试员</span></span>
        <span>受理节点时限（工作时长）：16.0小时 剩余：16小时0分</span><span>状态：已提交</span></p></h1>
        <tr><td>主题</td><td><input type="text" value="工单测试"></td></tr>
        <tr><td>问题描述</td><td><p>第一行</p><p>第二行</p></td></tr>'''
        session = Mock()
        session.get_page.side_effect = [body, detail, body, detail.replace("row-1", "other")]
        result = tickets.show_ticket(session, "query", NUMBER)
        self.assertNotIn("product_serial", result)
        self.assertEqual(result["description"], "第一行\n第二行")
        self.assertEqual(result["assignee"], "测试员")
        self.assertEqual(session.get_page.call_args.args, (tickets.DETAIL_PATH, "读取工单详情", {"feedBackId": "row-1"}))
        with self.assertRaisesRegex(auth.KsmError, "不一致"):
            tickets.show_ticket(session, "query", NUMBER)
        session.post_form.assert_not_called()

    def test_all_keeps_version_module_ids_and_reads_last_page(self):
        def html(identifier, label):
            return (f'<table class="tableNormal"><tr id="{identifier}" mid="raw-{identifier}" '
                    f'versionModuleName="{label}"><td>{label}</td></tr></table>共<span>2</span>条')

        session = Mock()
        session.get_page.side_effect = [html("vm-a", "模块甲"), html("vm-b", "模块乙")]
        data = options.all_catalog_options(session, "transfer-module", {"status": 1, "versionId": "v-1"})
        self.assertEqual(data["items"][1], {"id": "vm-b", "name": "模块乙", "mid": "raw-vm-b"})
        self.assertEqual(session.get_page.call_args.args[2]["currentPage"], 2)

    def test_picked_catalog_id_tolerates_identical_legacy_rows(self):
        legacy_id = "a" * 32
        one = {"id": legacy_id, "name": "已有版本"}
        duplicate_page = {"page": 1, "total": 2, "items": [one, dict(one)]}
        no_search_match = {"page": 1, "total": 0, "items": []}
        with patch.object(options, "catalog_options", side_effect=[no_search_match, duplicate_page]):
            self.assertEqual(options.choose_catalog(Mock(), "version", {}, legacy_id), one)
        with patch.object(options, "catalog_options", return_value=duplicate_page):
            self.assertEqual(options.all_catalog_options(Mock(), "version", {}), {"page": 1, "total": 1, "items": [one]})

    def test_target_assignees_use_raw_module_and_return_only_choice_fields(self):
        session = Mock()
        user = {"id": "user-1", "realName": "测试员", "name": "test", "tel": "private", "email": "private"}
        session.post_form.return_value = json.dumps({"ulist": [user], "sponer": user}, ensure_ascii=False)
        rows = options.transfer_users(session, "row-1", "p-1", "v-1", "raw-1")
        self.assertEqual(rows, [{"id": "user-1", "name": "测试员(test)", "real_name": "测试员"}])
        self.assertEqual(session.post_form.call_args.args[2]["moduleId"], "raw-1")


class ActionTests(unittest.TestCase):
    def test_create_defaults_exposes_only_selected_branch_requirements(self):
        form = SimpleNamespace(
            by_id={"customerId": "customer-1", "customerName": "内部客户", "selectProductNo": "serial-1"},
            fields=[],
            selects={"feedbackType": [{"id": "4", "name": "应用支持"}, {"id": "8", "name": "技术支持"}],
                     "handleResult": [{"id": "2", "name": "处理完成"}]},
        )
        choices = {
            "subtype": [{"id": "s", "name": "其他"}],
            "close-reason": [{"id": "r", "name": "专业服务", "needs_service_type": "1"}],
            "close-service": [{"id": "svc", "name": "现场支持"}],
        }
        with (
            patch.object(actions, "create_form", return_value=form),
            patch.object(actions, "json_options", side_effect=lambda _, kind, __: choices[kind]),
            patch.object(actions, "method_options", return_value=[{"id": "m", "name": "指导解决"}]),
        ):
            ordinary = actions.create_defaults(Mock(), {"flow_type": "8"})
            self.assertNotIn("handling_result", ordinary["visible_fields"])
            complete = actions.create_defaults(Mock(), {"flow_type": "4", "handling_result": "2"})
            self.assertIn("opinion", complete["required_fields"])
            self.assertNotIn("work_days", complete["visible_fields"])
            self.assertEqual(complete["defaults"]["method"]["id"], "m")
            service = actions.create_defaults(Mock(), {"flow_type": "4", "handling_result": "2",
                                                        "close_reason": "r", "product_id": "p-1"})
            self.assertIn("work_days", service["required_fields"])
            self.assertEqual(service["defaults"]["service_type"]["id"], "svc")

    def test_create_accepts_preallocated_id_and_optional_method(self):
        form = SimpleNamespace(
            by_id={"customerName": "内部客户", "customerId": "customer-1", "selectProductNo": "serial-1",
                   "uName": "测试员", "uMobile": "12345678901", "uEmail": "test@example.invalid"},
            fields=[("feedback.id", "preallocated-1"), ("feedback.number", ""), ("feedback.title", ""),
                    ("feedback.linkMan", ""), ("feedback.mobile", ""), ("feedback.email", "")],
            selects={"feedbackType": [{"id": "4", "name": "应用支持"}], "troubleLevel": [{"id": "5", "name": "一般"}]},
        )
        catalog = {"product": {"id": "p-1", "name": "产品"}, "version": {"id": "v-1", "name": "版本"},
                   "module": {"id": "vm-1", "name": "模块", "moduleId": "m-1"}}
        base_values = {"product": "产品", "version": "版本", "module": "模块", "flow_type": "应用支持",
                       "title": "工单测试", "description": "本地模拟"}
        for subtype, choice, method_id in ((None, None, ""), ("其它", None, ""), ("其它", "", ""), ("其它", "待确认", "d-1")):
            with self.subTest(subtype=subtype, method=choice):
                values = dict(base_values)
                if subtype:
                    values["subtype"] = subtype
                if choice is not None:
                    values["method"] = choice
                option_lists = [[{"id": "s-1", "name": "其它"}]] if subtype else []
                if method_id:
                    option_lists.append([{"id": method_id, "name": "待确认"}])
                session = Mock()
                with (
                    patch.object(actions, "create_form", return_value=form),
                    patch.object(actions, "choose_catalog", side_effect=lambda _, key, *__: catalog[key]),
                    patch.object(actions, "json_options", side_effect=option_lists) as option_query,
                    patch.object(options, "json_options", option_query),
                    patch.object(actions, "find_ticket", return_value=TICKET),
                ):
                    session.post_form.return_value = json.dumps({"msg": f"编号为{NUMBER}的反馈提交成功！"})
                    result = actions.create_ticket(session, values, True)
                self.assertTrue(result["submitted"])
                self.assertEqual(option_query.call_count, len(option_lists))
                session.post_form.assert_called_once()
                path, _, payload = session.post_form.call_args.args
                self.assertEqual(path, "/ccsp/feedBackSubmit!addSubmit.action")
                self.assertEqual(payload["feedback.id"], "preallocated-1")
                self.assertEqual(payload["feedback.module.id"], "m-1")
                self.assertEqual(payload["feedback.linkMan"], "测试员")
                self.assertEqual(payload["feedback.dealResult.dealMethod.id"], method_id)
                self.assertEqual(payload["feedback.dealResult.isDeal"], "1" if subtype else "")

    def test_normal_customer_requires_serial_module_and_not_dmp_fields(self):
        form = SimpleNamespace(
            by_id={"customerName": "内部客户", "customerId": "default"}, fields=[("feedback.title", "")],
            selects={"feedbackType": [{"id": "8", "name": "技术支持"}], "troubleLevel": [{"id": "5", "name": "一般"}]},
        )
        customer = {"id": "external", "name": "外部客户"}
        serial = {"id": "1234", "name": "序列号产品"}
        values = {"contact": "演示联系人", "mobile": "12345678901", "email": "test@example.invalid", "flow_type": "8",
                  "title": "工单测试", "description": "本地模拟"}
        session = Mock()
        with (
            patch.object(actions, "create_form", return_value=form),
            patch.object(actions, "create_customer_serial", return_value=(customer, serial)),
            patch.object(actions, "read_json_form", return_value={"isCheck": True, "isReached": False}),
            patch.object(actions, "choose_catalog", return_value={"id": "legacy", "name": "序列号模块"}) as catalog,
        ):
            with self.assertRaisesRegex(auth.KsmError, "序列号模块"):
                actions.create_ticket(session, values, False)
            result = actions.create_ticket(session, {**values, "serial_module": "legacy"}, False)
            self.assertEqual(result["module"], "序列号模块")
            catalog.assert_called_once_with(session, "serial-module", {"productNo": "1234"}, "legacy")

    def test_required_fields_follow_context_not_visible_asterisks(self):
        create_fields = dict.fromkeys(FORM_RULES["create"]["required"], "value")
        create_fields.update(dict.fromkeys(FORM_RULES["create"]["dmp_required"], "value"))
        check_required("create", create_fields, "dmp_required")
        with self.assertRaisesRegex(auth.KsmError, "处理说明"):
            check_required("create", create_fields, "completion_required")
        self.assertEqual(product_mode({"name": "普通客户"}, {"id": "1000000002"}), "dmp")
        self.assertEqual(product_mode({"name": "普通客户"}, {"id": "其他序列号", "source": "group"}), "dmp")
        self.assertTrue(close_classification_required("N004"))
        self.assertFalse(close_classification_required("N023"))
        close_fields = dict.fromkeys(FORM_RULES["close"]["required"], "value")
        with self.assertRaisesRegex(auth.KsmError, "问题分类明细"):
            check_required("close", close_fields, "detail_required")
        with self.assertRaisesRegex(auth.KsmError, "专业服务类型"):
            check_required("close", close_fields, "service_required")

    def test_close_delay_requirements_follow_server_remaining_time(self):
        session = Mock()
        form = SimpleNamespace(names_by_id={"delayReason": "opercache.delayReason"},
                               by_id={"feedbackStatus": "2", "fType": "4", "nodeCode": "N024"})
        with patch.object(actions, "read_json_form", return_value={"feedbackMoreTime": -1}) as timing:
            self.assertTrue(actions.close_delay_required(session, TICKET, form))
            self.assertEqual(timing.call_args.args[3]["feedbackType"], "4")
            form.by_id.update(nodeCode="N004", nodeMoreTime="-2")
            self.assertFalse(actions.close_delay_required(session, TICKET, form))
            form.by_id["feedbackStatus"] = "1"
            self.assertFalse(actions.close_delay_required(session, TICKET, form))
            self.assertEqual(timing.call_count, 2)

    def test_transfer_checks_target_catalog_and_posts_native_fields(self):
        session = Mock()
        args = SimpleNamespace(view="available", number=NUMBER, product_id="p-1", version_id="v-1",
                               module="目标模块", assignee="测试员", reason="模拟变更", apply=True, claim=False)
        current = {"productId": "old-product", "versionId": "old-version", "lastUpdated": "v42", "productNo": "serial"}
        controls = "".join(f'<input name="{name}" value="">' for name in
                           ("newProduct", "newVersion", "newModule", "productId", "versionId", "moduleId", "mid", "changeReason"))
        session.get_page.return_value = ('<form id="moduleChangeForm" action="/ccsp/feedBack!moduleChange.action">'
                                         '<input name="id" value="row-1"><input name="lastUpdated" value="v42">'
                                         '<input name="oldProduct" value="原产品">' + controls +
                                         '<select id="dealUserId" name="dealUserId"><option value=""></option></select></form>')
        catalog = {"transfer-product": {"id": "p-1", "name": "目标产品"},
                   "version": {"id": "v-1", "name": "目标版本"},
                   "transfer-module": {"id": "vm-1", "name": "目标模块", "mid": "raw-1"}}
        candidates = [{"id": "default", "name": "第一候选", "real_name": "第一候选"},
                      {"id": "user-1", "name": "测试员(test)", "real_name": "测试员"}]
        with (
            patch.object(actions, "find_ticket", return_value=TICKET),
            patch.object(actions, "read_ticket_detail", return_value={**TICKET, "product_serial": "serial"}),
            patch.object(actions, "choose_catalog", side_effect=lambda _, kind, params, value: catalog[kind]) as choose,
            patch.object(actions, "transfer_users", return_value=candidates) as users,
            patch.object(actions, "deal_allowed", return_value=True),
            patch.object(actions, "deal_form", return_value=SimpleNamespace(by_id=current)),
            patch.object(actions, "show_ticket", return_value={**TICKET, "product": "目标产品", "version": "目标版本",
                                                                "module": "目标模块", "assignee": "测试员"}) as updated,
        ):
            session.post_form.return_value = '{"isFeedBack":true}'
            preview = actions.transfer_ticket(session, SimpleNamespace(**{**vars(args), "apply": False, "assignee": None}))
            self.assertEqual(preview["assignee_id"], "default")
            self.assertFalse(preview["submitted"])
            session.post_form.assert_called_once()
            self.assertFalse(session.post_form.call_args.kwargs["writing"])
            session.post_form.reset_mock()
            session.post_form.side_effect = ['{"isFeedBack":true}', '<div>操作成功！</div>']
            updated.return_value["assignee"] = "第一候选"
            applied = actions.transfer_ticket(session, SimpleNamespace(**{**vars(args), "assignee": None}))
            self.assertTrue(applied["submitted"])
            self.assertEqual(session.post_form.call_args.args[2]["dealUserId"], "default")
            updated.return_value["assignee"] = "测试员"
            session.post_form.reset_mock()
            session.post_form.side_effect = ['{"isFeedBack":true}', '<div>操作成功！</div>']
            self.assertTrue(actions.transfer_ticket(session, args)["submitted"])
        self.assertEqual([call.args[2] for call in choose.call_args_list[:3]], [
            {"status": 1, "productNo": "serial"}, {"status": 1, "productId": "p-1"},
            {"status": 1, "versionId": "v-1"},
        ])
        users.assert_called_with(session, "row-1", "p-1", "v-1", "raw-1")
        source_query = session.get_page.call_args.args[2]
        self.assertEqual((source_query["productId"], source_query["versionId"]), ("old-product", "old-version"))
        self.assertEqual(session.post_form.call_count, 2)
        path, _, payload = session.post_form.call_args.args
        self.assertEqual(path, actions.MODULE_SUBMIT)
        self.assertEqual(payload["lastUpdated"], "v42")
        self.assertEqual(payload["oldProduct"], "原产品")
        self.assertEqual((payload["newProduct"], payload["productId"]), ("目标产品", "p-1"))
        self.assertEqual((payload["newVersion"], payload["versionId"]), ("目标版本", "v-1"))
        self.assertEqual((payload["moduleId"], payload["mid"]), ("vm-1", "raw-1"))
        self.assertEqual(payload["dealUserId"], "user-1")

    def test_close_only_writes_when_server_confirms_final_step(self):
        args = SimpleNamespace(view="pending", number=NUMBER, subtype="其他", method="指导解决", function_point="其他",
                               problem_type="信息咨询", problem_detail="信息咨询", reason="未给方案-其他", opinion="验证关闭",
                               apply=True, claim=False)
        form = KsmForm("opercacheForm", f"""
            <form id="opercacheForm" action="{actions.CLOSE_SUBMIT}?">
              <input id="productId" value="p-1"><input id="versionId" value="v-1">
              <input id="moduleId" value="m-1"><input id="fType" value="4">
              <input id="lastUpdated" name="lastUpdated" value="v42">
              <input name="feedBack.id" value="row-1">
              <select id="handleResult" name="opercache.isDeal"><option value="2">处理完成</option></select>
            </form>
        """)
        choices = {"subtype": [{"id": "s", "name": "其他"}], "method": [{"id": "d", "name": "指导解决"}],
                   "close-reason": [{"id": "r", "name": "未给方案-其他"}]}
        session = Mock()
        with (
            patch.object(actions, "find_ticket", return_value=TICKET),
            patch.object(actions, "process_form", return_value=form),
            patch.object(actions, "deal_allowed", return_value=True),
            patch.object(actions, "deal_form", return_value=form),
            patch.object(actions, "choose_catalog", return_value={"id": "fun", "name": "其他"}),
            patch.object(actions, "json_options", side_effect=lambda _, key, __: choices[key]),
            patch.object(options, "json_options", side_effect=lambda _, key, __: choices[key]),
            patch.object(actions, "problem_options", return_value=[{"id": "pt", "name": "信息咨询"}]),
            patch.object(actions, "problem_details", return_value=[{"id": "pd", "name": "信息咨询"}]),
            patch.object(actions, "show_ticket", return_value={**TICKET, "status": "处理完成"}),
        ):
            defaults = actions.close_defaults(session, args.view, args.number)
            self.assertTrue(defaults["can_close"])
            self.assertIsNone(defaults["unavailable_reason"])
            route = '{"actionId":"close-action","isFinalStep":"true"}'
            missing_detail = SimpleNamespace(**{**vars(args), "problem_detail": ""})
            with self.assertRaisesRegex(auth.KsmError, "问题分类明细"):
                actions.close_ticket(session, missing_detail)
            session.post_form.assert_not_called()
            session.post_form.side_effect = [route, '{"isBoolean":"true","isFinalStep":"false"}']
            with self.assertRaisesRegex(auth.KsmError, "最终关单环节"):
                actions.close_ticket(session, args)
            self.assertEqual(session.post_form.call_count, 2)
            session.post_form.reset_mock()
            numeric_route = '{"actionId":11,"isFinalStep":true}'
            session.post_form.side_effect = [numeric_route, '{"isBoolean":"true","isFinalStep":"true"}']
            preview = SimpleNamespace(**{**vars(args), "apply": False})
            self.assertFalse(actions.close_ticket(session, preview)["submitted"])
            self.assertEqual(session.post_form.call_count, 2)
            self.assertTrue(all(not call.kwargs.get("writing") for call in session.post_form.call_args_list))
            self.assertEqual(session.post_form.call_args.args[2]["actionId"], "11")
            session.post_form.reset_mock()
            session.post_form.side_effect = [route, '{"isBoolean":"true","isFinalStep":"true"}',
                                             '{"back":true}', '{"success":"true"}']
            self.assertEqual(actions.close_ticket(session, args)["status"], "处理完成")
        self.assertEqual(session.post_form.call_count, 4)
        self.assertEqual(session.post_form.call_args.args[0], actions.CLOSE_SUBMIT)
        self.assertEqual(session.post_form.call_args.args[2]["opercache.feedBackType.id"], "pd")
        self.assertEqual(session.post_form.call_args.args[2]["actionId"], "close-action")

    def test_unknown_close_endpoint_and_missing_complete_option_remain_distinct(self):
        session = Mock()
        form = SimpleNamespace(action="/ccsp/opercache!submitNode.action?", by_id={"fType": "4"},
                               selects={"handleResult": [{"id": "2"}]})
        with (
            patch.object(actions, "find_ticket", return_value=TICKET),
            patch.object(actions, "deal_allowed", return_value=True),
            patch.object(actions, "deal_form", return_value=form),
        ):
            result = actions.close_defaults(session, "pending", NUMBER)
            self.assertFalse(result["can_close"])
            self.assertIn("关单入口有变", result["unavailable_reason"])
            form.action = actions.CLOSE_SUBMIT
            form.selects["handleResult"] = [{"id": "1"}]
            result = actions.close_defaults(session, "pending", NUMBER)
            self.assertFalse(result["can_close"])
            self.assertIn("没有处理完成选项", result["unavailable_reason"])
        session.post_form.assert_not_called()

    def test_final_close_choices_trigger_detail_service_and_deduction(self):
        form = SimpleNamespace(by_id={"fType": "4", "nodeCode": "N004", "productId": "p", "moduleId": "m"})
        classification = ({"id": "s", "name": "其他"}, {"id": "method", "name": "指导解决"}, {})
        selection = {"subtype": "s", "reason": "r", "problem_type": "pt", "service_item": "si"}
        service_items = [{"id": "si", "name": "服务项目", "remaining": "3", "product_serial": "private"}]
        with (
            patch.object(actions, "close_classification", return_value=classification),
            patch.object(actions, "close_route", return_value={"isFinalStep": False}) as route,
            patch.object(actions, "json_options", return_value=[{"id": "r", "name": "专业服务", "needs_service_type": True}]) as reasons,
            patch.object(actions, "all_catalog_options", return_value={"items": [{"id": "point", "name": "其他"}]}),
            patch.object(actions, "problem_options", return_value=[{"id": "pt", "name": "信息咨询"}]),
            patch.object(actions, "problem_details", return_value=[{"id": "pd", "name": "信息咨询"}]),
            patch.object(actions, "service_types", return_value=[{"id": "st", "name": "现场支持"}]),
            patch.object(actions, "close_opinion_template", return_value="处理结果："),
            patch.object(actions, "close_service_items", return_value=service_items),
        ):
            first = actions.close_options(Mock(), TICKET, form, {"delay_required": False}, selection)
            self.assertFalse(first["final_step"])
            self.assertNotIn("reason", first["visible_fields"])
            reasons.assert_not_called()
            route.return_value = {"isFinalStep": True}
            final = actions.close_options(Mock(), TICKET, form, {"delay_required": True}, selection)
            self.assertTrue(final["final_step"])
            self.assertTrue({"reason", "problem_detail", "work_days", "deduct_amount", "delay_reason"} <= set(final["required_fields"]))
            self.assertNotIn("product_serial", final["options"]["service_item"][0])
            with self.assertRaisesRegex(auth.KsmError, "不能大于"):
                actions.close_deduction(Mock(), TICKET, form.by_id, SimpleNamespace(service_item="si", deduct_amount="4"))
            deduction = actions.close_deduction(Mock(), TICKET, form.by_id, SimpleNamespace(service_item="si", deduct_amount="1"))
            self.assertEqual(deduction["amount"], "1")


if __name__ == "__main__":
    unittest.main()
