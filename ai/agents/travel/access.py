"""只托管本人在该旅行授予的短期查票凭据，永不存储会员登录 JWT。"""

import base64
import hashlib
import json

from cryptography.fernet import Fernet, InvalidToken

from .common import epoch
from .mcp_clients import ToolError


class Vault:
    def __init__(self, secret):
        if len(secret.encode()) < 32:
            raise ValueError("agent.vault-secret 长度不足")
        self.cipher = Fernet(base64.urlsafe_b64encode(hashlib.sha256(secret.encode()).digest()))

    def seal(self, trip_id, subject, token, expiry):
        content = json.dumps([trip_id, subject, token]).encode()
        return {"until": epoch(expiry), "value": self.cipher.encrypt(content).decode()}

    def open(self, trip, mid, now):
        person = trip["members"][mid]
        if person["status"] != "ACTIVE":
            raise ToolError("AUTH")
        return self.unseal(trip["id"], person["subject"], person["grant"], now)

    def unseal(self, resource, subject, grant, now):
        if not grant or grant["until"] <= now:
            raise ToolError("AUTH")
        try:
            tid, owner, token = json.loads(self.cipher.decrypt(grant["value"].encode()))
        except InvalidToken:
            raise ToolError("AUTH") from None
        if tid != resource or subject != owner:
            raise ToolError("AUTH")
        return token
