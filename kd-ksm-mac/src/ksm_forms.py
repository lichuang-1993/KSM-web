"""读取云客服命令所用的表单默认值和下拉选项。"""

from html.parser import HTMLParser

from ksm_auth import KsmError


class KsmForm(HTMLParser):
    def __init__(self, form_id, body):
        super().__init__()
        self.form_id = form_id
        self.active = self.found = form_id is None
        self.action = None
        self.fields = []
        self.by_id = {}
        self.names_by_id = {}
        self.selects = {}
        self.select = None
        self.option = None
        self.textarea = None
        self.feed(body)
        self.close()
        if not self.found:
            raise KsmError("云客服未返回预期的工单表单，请核对当前账号和工单状态")

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "form" and self.form_id is not None and attrs.get("id") == self.form_id:
            self.found = self.active = True
            self.action = attrs.get("action")
        if not self.active:
            return
        if tag == "input":
            kind = attrs.get("type", "text").lower()
            if kind in ("button", "submit", "reset", "file", "image"):
                return
            if kind in ("checkbox", "radio") and "checked" not in attrs:
                return
            self._field(attrs, attrs.get("value") or ("on" if kind in ("checkbox", "radio") else ""))
        elif tag == "select":
            self.select = (attrs, [])
        elif tag == "option" and self.select is not None:
            self.option = (attrs, [])
        elif tag == "textarea":
            self.textarea = (attrs, [])

    def handle_endtag(self, tag):
        if tag == "form" and self.form_id is not None:
            self.active = False
        elif tag == "option" and self.option is not None and self.select is not None:
            self.select[1].append(self.option)
            self.option = None
        elif tag == "select" and self.select is not None:
            attrs, options = self.select
            usable = [
                (item_attrs, {"id": item_attrs.get("value", name), "name": name})
                for item_attrs, parts in options
                if "disabled" not in item_attrs
                for name in ["".join(parts).strip()]
            ]
            key = attrs.get("id") or attrs.get("name")
            self.selects[key] = [item for _, item in usable if item["id"]]
            selected = next((item for option, item in usable if "selected" in option), None)
            if selected is None and usable:
                selected = usable[0][1]
            if selected is not None:
                self._field(attrs, selected["id"])
            self.select = None
        elif tag == "textarea" and self.textarea is not None:
            attrs, text = self.textarea
            self._field(attrs, "".join(text))
            self.textarea = None

    def handle_data(self, data):
        if self.option is not None:
            self.option[1].append(data)
        elif self.textarea is not None:
            self.textarea[1].append(data)

    def _field(self, attrs, value):
        if attrs.get("id"):
            self.by_id[attrs["id"]] = value
        if attrs.get("name") and "disabled" not in attrs:
            self.fields.append((attrs["name"], value))
            if attrs.get("id"):
                self.names_by_id[attrs["id"]] = attrs["name"]
