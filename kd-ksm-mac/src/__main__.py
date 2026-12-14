"""kd-ksm-mac 命令行入口。"""

import argparse
import json
import sys
from decimal import Decimal, InvalidOperation

from ksm_actions import (
    close_defaults, close_ticket, create_defaults, create_ticket, read_create_input, transfer_defaults, transfer_ticket,
)
from ksm_auth import KsmError, KsmSession
from ksm_contract import DEAL_FLOW_TYPES, FORM_RULES
from ksm_options import OPTION_KINDS, query_options
from ksm_tickets import AUTO_TRANSFER_VIEW, TRANSFER_VIEWS, VIEWS, WORK_VIEWS, list_tickets, show_ticket


VERSION = "0.4.1"


def positive_page(value):
    try:
        page = int(value)
    except ValueError:
        page = 0
    if page < 1:
        raise argparse.ArgumentTypeError("页码必须是正整数")
    return page


def ticket_number(value):
    number = value.strip()
    if not number:
        raise argparse.ArgumentTypeError("请输入工单编号")
    return number


def work_days(value):
    try:
        days = Decimal(value)
    except InvalidOperation as exc:
        raise argparse.ArgumentTypeError("工作量须为正数") from exc
    if not days.is_finite() or days <= 0:
        raise argparse.ArgumentTypeError("工作量须为正数")
    return value


def main(argv=None):
    parser = argparse.ArgumentParser(prog="kd-ksm", description="金蝶云客服客户工单 CLI")
    parser.add_argument("-V", "--version", action="version", version=VERSION)
    parser.add_argument("--no-open", action="store_true", help="扫码时只显示二维码文件路径")
    parser.add_argument("--no-scan", action="store_true", help="会话失效时返回错误，已有云之家会话仍可换票")
    commands = parser.add_subparsers(dest="command", required=True)
    for command, description in (("login", "扫码登录并核对云客服工单工作台"),
                                 ("status", "即时检查云客服工单工作台会话")):
        commands.add_parser(command, help=description).add_argument(
            "--json", action="store_true", help="返回当前云之家会话的账号标识与姓名")
    commands.add_parser("logout", help="清除本机云客服 CLI 会话缓存")
    commands.add_parser("form-contract", help="输出工单表单的必填项和联动规则")
    defaults_cmd = commands.add_parser("create-defaults", help="读取新建工单的客户、序列号和默认项")
    defaults_cmd.add_argument("--customer")
    defaults_cmd.add_argument("--serial")
    defaults_cmd.add_argument("--flow-type")
    defaults_cmd.add_argument("--handling-result")
    defaults_cmd.add_argument("--subtype")
    defaults_cmd.add_argument("--close-reason")
    defaults_cmd.add_argument("--product-id")
    defaults_cmd.add_argument("--module-id", help="序列号模块 ID")
    transfer_defaults_cmd = commands.add_parser("transfer-defaults", help="读取转派原单的产品和版本")
    transfer_defaults_cmd.add_argument("number", type=ticket_number)
    transfer_defaults_cmd.add_argument("--view", choices=TRANSFER_VIEWS, default="available")
    transfer_defaults_cmd.add_argument("--product-id")
    transfer_defaults_cmd.add_argument("--version-id")
    transfer_defaults_cmd.add_argument("--module")
    close_defaults_cmd = commands.add_parser("close-defaults", help="读取工单当前关单环节和流转类型")
    close_defaults_cmd.add_argument("number", type=ticket_number)
    close_defaults_cmd.add_argument("--view", choices=WORK_VIEWS, default="pending")
    close_defaults_cmd.add_argument("--options", action="store_true", help="根据当前选择查询下一组字段和候选")
    close_defaults_cmd.add_argument("--subtype")
    close_defaults_cmd.add_argument("--method")
    close_defaults_cmd.add_argument("--reason")
    close_defaults_cmd.add_argument("--problem-type")
    close_defaults_cmd.add_argument("--problem-detail")
    close_defaults_cmd.add_argument("--service-item")

    list_cmd = commands.add_parser("list", help="读取工单列表，输出 JSON")
    list_cmd.add_argument("--view", choices=VIEWS, default="pending", help="工单视图，默认为 pending")
    list_cmd.add_argument("--page", type=positive_page, default=1, help="页码，从 1 开始")
    list_cmd.add_argument("--number", type=ticket_number, metavar="工单编号", help="按反馈编号查询")

    show_cmd = commands.add_parser("show", help="按完整工单编号读取详情，输出 JSON")
    show_cmd.add_argument("number", type=ticket_number, metavar="工单编号")
    show_cmd.add_argument("--view", choices=VIEWS, default="query", help="查找工单的视图，默认为 query")

    options_cmd = commands.add_parser("options", help="查询可选客户、产品、版本、模块或处理选项")
    options_cmd.add_argument("kind", choices=OPTION_KINDS, metavar="选项类型")
    options_cmd.add_argument("--search", metavar="关键词")
    pagination = options_cmd.add_mutually_exclusive_group()
    pagination.add_argument("--page", type=positive_page, default=1)
    pagination.add_argument("--all", action="store_true", help="读取当前条件的全部选项")
    options_cmd.add_argument("--customer-id")
    options_cmd.add_argument("--serial")
    options_cmd.add_argument("--product-id")
    options_cmd.add_argument("--version-id")
    options_cmd.add_argument("--module-id")
    options_cmd.add_argument("--customer-product-id")
    options_cmd.add_argument("--flow-type", choices=("0", *DEAL_FLOW_TYPES), default="4")
    options_cmd.add_argument("--handling-result", choices=("0", "1", "2"), default="1")
    options_cmd.add_argument("--subtype-id")
    options_cmd.add_argument("--node-code", help="按办理节点过滤处理方式，可从 close-defaults 取得")
    options_cmd.add_argument("--problem-type-id")
    options_cmd.add_argument("--number", type=ticket_number, metavar="工单编号")
    options_cmd.add_argument("--view", choices=(*VIEWS, AUTO_TRANSFER_VIEW), default="available")
    options_cmd.epilog = "选项类型：" + "、".join(OPTION_KINDS)

    create_cmd = commands.add_parser("create", help="新建并提交工单，默认预览")
    create_cmd.add_argument("--input", required=True, metavar="JSON文件", help="用 - 从标准输入读取")
    create_cmd.add_argument("--apply", action="store_true", help="提交本次预览对应的操作")

    transfer_cmd = commands.add_parser("transfer", help="选择目标产品、版本和模块并指派，默认预览")
    transfer_cmd.add_argument("number", type=ticket_number, metavar="工单编号")
    transfer_cmd.add_argument("--view", choices=TRANSFER_VIEWS, default="available")
    transfer_cmd.add_argument("--product-id", required=True)
    transfer_cmd.add_argument("--version-id", required=True)
    transfer_cmd.add_argument("--module", required=True, help="目标模块名称或版本模块 ID")
    transfer_cmd.add_argument("--assignee", help="目标模块处理人名称或 ID，默认选第一位候选")
    transfer_cmd.add_argument("--reason", required=True, type=ticket_number, help="变更说明")
    transfer_cmd.add_argument("--claim", action="store_true", help="提交时领取可处理视图中的目标工单")
    transfer_cmd.add_argument("--apply", action="store_true", help="提交本次预览对应的操作")

    close_cmd = commands.add_parser("close", help="提交处理完成，默认预览和预检")
    close_cmd.add_argument("number", type=ticket_number, metavar="工单编号")
    close_cmd.add_argument("--view", choices=WORK_VIEWS, default="pending")
    close_cmd.add_argument("--subtype", help="当前环节的细分类型名称或 ID")
    close_cmd.add_argument("--method", help="当前环节的处理方式名称或 ID")
    close_cmd.add_argument("--reason", required=True, help="关单原因名称或 ID")
    close_cmd.add_argument("--function-point", required=True, help="功能点名称或 ID")
    close_cmd.add_argument("--problem-type", required=True, help="问题分类名称或 ID")
    close_cmd.add_argument("--problem-detail", help="问题分类明细名称或 ID")
    close_cmd.add_argument("--service-type", help="专业服务类型名称或 ID")
    close_cmd.add_argument("--work-days", type=work_days)
    close_cmd.add_argument("--service-item", help="从 close-service-item 取得的服务项目名称或 ID")
    close_cmd.add_argument("--deduct-amount", help="选择服务项目后填写本次使用次数")
    close_cmd.add_argument("--opinion", required=True, type=ticket_number, help="处理说明")
    close_cmd.add_argument("--delay-reason", help="超过处理时限时填写延时说明")
    close_cmd.add_argument("--claim", action="store_true", help="提交时领取可处理视图中的目标工单")
    close_cmd.add_argument("--apply", action="store_true", help="提交本次预览对应的操作")
    args = parser.parse_args(argv)

    if args.command == "options" and args.view == AUTO_TRANSFER_VIEW and args.kind != "transfer-product":
        parser.error("自动查找工单适用于转派目标产品查询")
    if args.command == "transfer" and args.view == AUTO_TRANSFER_VIEW and args.claim:
        parser.error("领取工单适用于我可处理的反馈")

    if args.command == "form-contract":
        print(json.dumps(FORM_RULES, ensure_ascii=False, indent=2))
        return 0

    try:
        if args.command == "create":
            values = read_create_input(args.input)
        session = KsmSession(open_qr=not args.no_open)
        with session.locked():
            if args.command == "logout":
                session.logout()
                print("已清除本机云客服 CLI 登录缓存。")
                return 0
            session.load()
            if args.command == "status":
                if not session.is_valid():
                    raise KsmError("云客服会话未登录或已失效，请运行 login")
            else:
                session.ensure_login(allow_scan=not args.no_scan)

            if args.command in ("login", "status"):
                identity = session.identity() if args.json else None
                session.save()
                if args.json:
                    print(json.dumps({"account": identity}, ensure_ascii=False))
                else:
                    print("云客服工单工作台会话有效。")
                return 0
            if args.command == "list":
                result = list_tickets(session, args.view, args.page, args.number)
            elif args.command == "options":
                result = query_options(session, args)
            elif args.command == "create-defaults":
                result = create_defaults(session, vars(args))
            elif args.command == "transfer-defaults":
                selection = vars(args) if args.product_id or args.version_id or args.module else None
                result = transfer_defaults(session, args.view, args.number, selection)
            elif args.command == "close-defaults":
                has_selection = any((args.subtype, args.method, args.reason, args.problem_type, args.problem_detail, args.service_item))
                result = close_defaults(session, args.view, args.number, vars(args) if args.options or has_selection else None)
            elif args.command == "create":
                result = create_ticket(session, values, args.apply)
            elif args.command == "transfer":
                result = transfer_ticket(session, args)
            elif args.command == "close":
                result = close_ticket(session, args)
            else:
                result = show_ticket(session, args.view, args.number)
            session.save()
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except KsmError as exc:
        print(f"{exc}。", file=sys.stderr)
    except OSError:
        print("无法访问本机云客服会话目录。", file=sys.stderr)
    except KeyboardInterrupt:
        print("操作已取消。", file=sys.stderr)
        return 130
    return 1


if __name__ == "__main__":
    sys.exit(main())
