#!/usr/bin/env python3
"""创建 admin 用户。

四条口径（都是修过的，别再退回去）：
- **落点**走服务端同一解析：`UserModel()` → `callerPath("", "users.db")` → 当前数据根。
  原实现写死 `db_path="data/users.db"`（CWD 相对字面量），`NEUROVA_DATA_DIR` 对它完全不
  生效——设了数据根的部署跑完仍拿不到账号，而账号被写进了运行目录旁的 dev 库。
- **口令**只由 `NEUROVA_ADMIN_PASSWORD` 注入，强度沿用仓内
  `PasswordHasher.is_password_strong`；不内置默认口令，也不把口令写到 stdout。
  没有"tty 交互输入"这条分支：Windows 的 `getpass` 直接读控制台、不看
  `sys.stdin.isatty()`，实测无人值守（stdin 重定向到 NUL）时会把进程挂死在提示符上。
- **口令先校验再动库**：不出现"连库查到一半才要口令"的半途退出。
- **失败以非零退出**：安装脚本打印"失败"却回 0，会被 CI 读成通过。
"""

import os
import re
import sys
# 本档全程往终端念中文；cp936 控制台上不钉这一行，一句 print 就能把流程自己打断。
# 钉 stdout 是进程所有者的责任——被 import 的模块不各自钉（那会劫持导入方的流）。
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

# 添加项目路径
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from neurova.api.auth import hash_password
from neurova.auth.password_hasher import PasswordHasher
from neurova.auth.user_model import UserModel

PASSWORD_ENV_KEY = "NEUROVA_ADMIN_PASSWORD"
USERNAME_ENV_KEY = "NEUROVA_ADMIN_USERNAME"
ONLY_IF_EMPTY_ENV_KEY = "NEUROVA_ADMIN_ONLY_IF_EMPTY"

#: 用户名会进 JWT/日志/审计行：限定 3-32 位 [字母数字_.-]，首字符不限符号。
_USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{2,31}$")


def _resolveAdminUsername() -> str:
    username = (os.environ.get(USERNAME_ENV_KEY) or "").strip() or "admin"
    if not _USERNAME_PATTERN.match(username):
        raise SystemExit(
            f"用户名不合法（{USERNAME_ENV_KEY}={username!r}）："
            "3-32 位，仅字母/数字/下划线/点/连字符，且不得以符号开头。"
        )
    return username


def _resolveAdminPassword() -> str:
    password = (os.environ.get(PASSWORD_ENV_KEY) or "").strip()
    if not password:
        raise SystemExit(
            f"必须经环境变量 {PASSWORD_ENV_KEY} 注入 admin 口令。"
            "本脚本不再内置默认口令，也不把口令打印出来——内置值连同回显等于"
            "把管理员账号公开在仓库里。"
        )
    if not PasswordHasher().is_password_strong(password):
        raise SystemExit("admin 口令强度不足：需 ≥8 位且同时含大小写字母、数字与符号")
    return password


def create_admin_user() -> None:
    password = _resolveAdminPassword()
    username = _resolveAdminUsername()
    onlyIfEmpty = (os.environ.get(ONLY_IF_EMPTY_ENV_KEY) or "").strip().lower() in ("1", "true", "yes")

    user_model = UserModel()

    # 重装/升级场景：库里已有账号就跳过（安装钩子幂等），不覆盖、不新增管理员
    if onlyIfEmpty and user_model.count_users() > 0:
        print(f"库中已有 {user_model.count_users()} 个用户，跳过首账号创建"
              f"（{ONLY_IF_EMPTY_ENV_KEY}=1）")
        print(f"落点: {user_model.db_path}")
        return

    existing = user_model.get_user_by_username(username)
    if existing:
        print(f"{username} 用户已存在，ID: {existing.id}")
        print(f"用户名: {existing.username}")
        print(f"角色: {existing.role}")
        print(f"状态: {existing.status}")
        print(f"落点: {user_model.db_path}")
        return

    user = user_model.create_user(
        username=username,
        password_hash=hash_password(password),
        email="admin@neurova.local",
        role="admin",
        status="active",
    )

    print(f"{username} 用户创建成功!")
    print(f"用户ID: {user.id}")
    print(f"用户名: {user.username}")
    print(f"邮箱: {user.email}")
    print(f"角色: {user.role}")
    print(f"状态: {user.status}")
    print(f"落点: {user_model.db_path}")


if __name__ == "__main__":
    create_admin_user()
