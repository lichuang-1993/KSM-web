"""保存云客服授权名单和默认操作账号。"""

import hashlib
import json
import re
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path


def valid_text(value, limit):
    return (isinstance(value, str) and 1 <= len(value) <= limit and value == value.strip()
            and all(char.isprintable() for char in value))


@dataclass(frozen=True)
class Account:
    id: str
    name: str
    legacy: bool

    @classmethod
    def from_identity(cls, identity, *, legacy):
        if not isinstance(identity, dict):
            return None
        user_id, name = identity.get("id"), identity.get("name")
        if not valid_text(user_id, 256) or not valid_text(name, 120):
            return None
        account_id = hashlib.sha256(user_id.encode("utf-8")).hexdigest()
        return cls(account_id, name, legacy)

    def public(self):
        return {"id": self.id, "name": self.name}


class Accounts:
    def __init__(self, state_dir):
        self.state_dir = state_dir
        self.path = state_dir / "accounts.json"
        self.items = {}
        self.default_id = None
        self.legacy_mode = True
        try:
            config = json.loads(self.path.read_text(encoding="utf-8"))
            rows = [Account(**row) for row in config["accounts"]]
            items = {row.id: row for row in rows}
            default_id = config["default_id"]
            if (len(items) != len(rows) or default_id is not None and default_id not in items
                    or any(not isinstance(row.id, str) or not re.fullmatch(r"[0-9a-f]{64}", row.id)
                           or not valid_text(row.name, 120) or type(row.legacy) is not bool for row in rows)
                    or sum(row.legacy for row in rows) > 1):
                raise ValueError
        except FileNotFoundError:
            return
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("云客服账号名单格式有误。") from exc
        self.items, self.default_id, self.legacy_mode = items, default_id, False

    def session_dir(self, account):
        return self.state_dir if account is None or account.legacy else self.state_dir / "accounts" / account.id

    def save(self, items, default_id):
        config = {"default_id": default_id, "accounts": [asdict(row) for row in items.values()]}
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.state_dir, delete=False) as scratch:
            candidate = Path(scratch.name)
            try:
                json.dump(config, scratch, ensure_ascii=False)
                scratch.write("\n")
                scratch.flush()
                candidate.replace(self.path)
            finally:
                candidate.unlink(missing_ok=True)
        self.items, self.default_id, self.legacy_mode = items, default_id, False
