
"""安全模块集成测试

测试安全相关模块（数据脱敏、密码加密、事件总线）的集成。
"""

import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from neurova.core.event_bus import EventBus
from neurova.security.sensitive_info import sanitizeSensitive
from neurova.auth.password_hasher import PasswordHasher


class TestSecurityIntegration(unittest.TestCase):
    """安全模块集成测试"""

    def setUp(self):
        """设置测试环境"""
        self.event_bus = EventBus()
        self.password_hasher = PasswordHasher()

    def test_full_user_authentication_flow(self):
        """测试完整的用户认证流程"""
        plain_password = "test_password_123"

        hashed_password = self.password_hasher.hash_password(plain_password)

        self.assertTrue(self.password_hasher.verify_password(plain_password, hashed_password))

        self.assertFalse(self.password_hasher.verify_password("wrong_password", hashed_password))

    def test_sensitive_data_masking(self):
        """文本卫生统一走 sensitive_info 单源：逐值打码、键名保留。"""
        sensitive_data = {
            "name": "张三",
            "phone": "13812345678",
            "email": "zhangsan@example.com",
            "id_card": "110101199001011234"
        }
        masked = {k: sanitizeSensitive(str(v)) for k, v in sensitive_data.items()}

        self.assertNotEqual(masked, sensitive_data)
        self.assertTrue("*" in masked["phone"])
        self.assertTrue("*" in masked["id_card"])

    def test_security_events(self):
        """测试安全事件的触发：订阅者按订阅顺序收到自己那两发，载荷完整。

        现役总线（`neurova/core/event_bus.py:174 publish`）递的是 **`Event` 数据类**
        （`.name` / `.data` / `.source`），不是旧档假设的 dict；且 handler 抛异常会被总线
        `logger.error` 吞掉——所以这里按 `Event` 的字段取，别用 `.get()`（用了就是恒不命中，
        两格断言会被"异常被吞"凑成一条看着像红的假信号，归因全错）。
        """
        security_events = []

        def on_security_event(event):
            security_events.append({
                "type": event.data.get("type"),
                "user": event.data.get("user"),
            })

        self.event_bus.subscribe("security.login", on_security_event)
        self.event_bus.subscribe("security.access_denied", on_security_event)

        self.event_bus.publish("security.login", {"type": "login", "user": "user1", "success": True})

        self.event_bus.publish(
            "security.access_denied",
            {"type": "access_denied", "user": "user2", "resource": "admin_panel"})

        self.assertEqual(len(security_events), 2)
        self.assertEqual(security_events[0]["type"], "login")
        self.assertEqual(security_events[1]["type"], "access_denied")
        self.assertEqual([e["user"] for e in security_events], ["user1", "user2"])


if __name__ == "__main__":
    unittest.main()

