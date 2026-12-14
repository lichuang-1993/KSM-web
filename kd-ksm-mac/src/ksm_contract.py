"""与云客服表单联动一致的工单字段约定。"""

from ksm_auth import KsmError


DMP_CUSTOMERS = ("内部客户", "临时客户", "金蝶国际软件集团有限公司")
DMP_SERIALS = ("1000000002", "1000000003")
DEAL_FLOW_TYPES = {
    "1": "数据处理支持", "2": "产品需求分析", "3": "产品程序错误分析",
    "4": "应用支持", "5": "环境与运维支持", "6": "紧急故障（红灯）",
    "7": "定制开发支持", "8": "技术支持", "9": "产品性能分析",
}

FORM_RULES = {
    "create": {
        "required": ["customer", "serial", "flow_type", "contact", "mobile", "email", "title", "description"],
        "dmp_required": ["product", "version", "module"],
        "serial_required": ["serial_module"],
        "completion_required": ["opinion"],
        "service_required": ["service_type", "work_days"],
        "dmp_customers": DMP_CUSTOMERS,
        "dmp_serials": DMP_SERIALS,
        "dependencies": {
            "customer": ["serial", "project", "contact", "mobile", "email", "phone", "product"],
            "serial": ["product", "version", "module", "serial_module", "database"],
            "product": ["version"], "version": ["module"],
            "flow_type": ["handling_result"], "handling_result": ["subtype", "opinion", "close_reason"],
            "subtype": ["method"], "close_reason": ["service_type", "work_days"],
        },
    },
    "transfer": {
        "required": ["number", "product", "version", "module", "assignee", "reason"],
        "dependencies": {
            "number": ["product", "version"], "product": ["version"], "version": ["module"], "module": ["assignee"],
        },
    },
    "close": {
        "required": ["number", "reason", "function_point", "problem_type", "opinion"],
        "classification_required": ["subtype", "method"],
        "classification_optional_nodes": ["N023", "N026"],
        "detail_required": ["problem_detail"],
        "delay_required": ["delay_reason"],
        "service_required": ["service_type", "work_days"],
        "deduction_required": ["deduct_amount"],
        "flow_types": DEAL_FLOW_TYPES,
        "dependencies": {
            "number": ["product", "version", "module", "flow_type", "delay_reason", "subtype"],
            "subtype": ["method"], "method": ["reason", "function_point", "problem_type", "opinion", "service_item"],
            "problem_type": ["problem_detail", "opinion"], "problem_detail": ["opinion"],
            "reason": ["service_type", "work_days", "opinion"], "service_item": ["deduct_amount"],
        },
    },
}


LABELS = {
    "customer": "客户", "serial": "产品序列号", "product": "产品", "version": "版本", "module": "模块",
    "serial_module": "序列号模块", "flow_type": "流转类型", "contact": "联系人", "mobile": "联系手机",
    "email": "联系邮件", "title": "主题", "description": "问题描述", "opinion": "处理说明",
    "service_type": "专业服务类型", "work_days": "工作量", "problem_detail": "问题分类明细",
    "number": "工单编号", "reason": "原因", "function_point": "功能点", "problem_type": "问题分类",
    "subtype": "细分类型", "method": "处理方式", "delay_reason": "延时说明", "assignee": "处理人",
    "deduct_amount": "本次使用次数",
}


def product_mode(customer, serial):
    serial = serial or {}
    if (customer.get("name") in DMP_CUSTOMERS or customer.get("source") == "group"
            or serial.get("source") == "group" or serial.get("id") in DMP_SERIALS):
        return "dmp"
    return "serial"


def check_required(action, values, *branches):
    for key in required_fields(action, "required", *branches):
        if not values.get(key):
            raise KsmError(f"缺少{LABELS.get(key, key)}")


def required_fields(action, *groups):
    return [key for group in groups for key in FORM_RULES[action][group]]


def close_classification_required(node_code):
    return node_code not in FORM_RULES["close"]["classification_optional_nodes"]
