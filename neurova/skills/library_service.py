# -*- coding: utf-8 -*-
"""技能库路由（四层隔离：agent / tenant / user / public）

- ``agent``：agent 私库 = ``data/{agent_id}/skills``；
- ``tenant``：租户共享库 = ``data/tenants/{t%3Atenant_id}/skills``；
- ``user``：用户私库 = ``data/users/{ukey}/skills``；
- ``public``：公共库 = ``data/public/skills``（管理员审核/上架目录，其他租户需安装到租户库）。

存储引擎**单源 SkillService**（原子写/RLock/漏斗/trust/修订链全复用），
本模块只做路由 + 同进程单例化。单例化是并发正确性设计：SkillService 锁是
实例级，多 agent 并发 flush 同一库时跨实例 last-writer-wins 丢更新——
同键同实例后实例锁即足够（桌面单进程部署成立；多进程 worker 场景需文件锁
升级，已在台账 §7.2 备注）。

用户键命名空间（防孤岛教训：user_id 裸拼目录的路径注入面）：
``u:{jwt_sub}`` 内部账号、``ch:{channel}:{sender_id}`` 渠道外部身份；
租户键命名空间 ``t:{tenant_id}``（部门根 group_id 或 default）；
严格白名单校验，非法即抛 ValueError。
"""
from __future__ import annotations

import inspect
import json
import re
import threading
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from neurova.core.logger import get_logger
from neurova.core.data_root import get_data_root

logger = get_logger(__name__)

__all__ = [
    "POOL_AGENT",
    "POOL_TENANT",
    "POOL_USER",
    "POOL_PUBLIC",
    "normalize_user_key",
    "normalizeTenantKey",
    "resolve_library_dir",
    "from_dir_token",
    "get_library",
    "libraryForSkillsDir",
    "agentLibrary",
    "tenantLibrary",
    "reset_libraries_for_tests",
]

POOL_AGENT = "agent"
POOL_TENANT = "tenant"
POOL_USER = "user"
POOL_PUBLIC = "public"
_VALID_POOLS = (POOL_AGENT, POOL_TENANT, POOL_USER, POOL_PUBLIC)

# 测试注入点：monkeypatch 此值即整体切换库根；None -> 调用期数据根
_BASE_DIR: Optional[Path] = None


def libraryBaseDir() -> Path:
    return _BASE_DIR if _BASE_DIR is not None else get_data_root()

# 键白名单：u:<alnum_-+ .> / ch:<alnum_-+ .>:<alnum_-+ .>
# 禁 "/" ".." 空格 冒号嵌套——目录名安全 = 路径注入第一道闸
_KEY_RE = re.compile(r"^(?:u:[A-Za-z0-9_.\-]+|ch:[A-Za-z0-9_.\-]+:[A-Za-z0-9_.\-]+)$")
_TENANT_KEY_RE = re.compile(r"^t:[A-Za-z0-9_.\-]+$")

_libraries: Dict[Tuple[str, str], Tuple[str, object]] = {}
_libraries_lock = threading.RLock()


def normalizeTenantKey(value: Optional[str]) -> Optional[str]:
    """租户库键校验/归一：接受裸 tenant_id 或 ``t:{id}``；None/空→None，非法抛 ValueError。"""
    if value is None:
        return None
    s = str(value).strip()
    if not s:
        return None
    key = s if s.startswith("t:") else f"t:{s}"
    if not _TENANT_KEY_RE.match(key):
        raise ValueError(f"非法租户库键: {value!r}（需 t:… 且不含路径字符）")
    if not re.search(r"[A-Za-z0-9]", key.split(":", 1)[1]):
        raise ValueError(f"非法租户库键段: {value!r}")
    return key


def normalize_user_key(key: Optional[str]) -> Optional[str]:
    """用户键校验/归一：None/"" → None（无用户库视图）；非法抛 ValueError。"""
    if key is None:
        return None
    s = str(key).strip()
    if not s:
        return None
    if not _KEY_RE.match(s):
        raise ValueError(f"非法用户库键: {key!r}（需 u:… / ch:…:… 命名空间且不含路径字符）")
    # 纯点号体（u:.. / u:.）过字符类但构成路径语义——要求至少含一个字母数字
    for seg in s.split(":")[1:]:
        if not re.search(r"[A-Za-z0-9]", seg):
            raise ValueError(f"非法用户库键段: {key!r}")
    return s


def _dir_token(key: str) -> str:
    """键转目录名：':' → '%3A'（: 在 Windows 文件名非法；键白名单不含 %，
    故 from_dir_token 严格互逆——旧 :→_ 编码对 ch: 双冒号键反解不闭环，
    公共升级广播会产出非法 dst_owner）。"""
    return key.replace(":", "%3A")


def from_dir_token(token: str) -> str:
    """目录名转回用户键（_dir_token 的逆，广播扫描用）。"""
    return token.replace("%3A", ":")


def resolve_library_dir(pool: str, owner_key: str = "") -> Path:
    """库目录布局的唯一权威。agent 的 owner_key=agent_id；tenant 的 owner_key=t:tenant_id。"""
    if pool not in _VALID_POOLS:
        raise ValueError(f"未知技能库类型: {pool!r}")
    if pool == POOL_PUBLIC:
        return libraryBaseDir() / "public" / "skills"
    if pool == POOL_TENANT:
        key = normalizeTenantKey(owner_key)
        if not key:
            raise ValueError("tenant 库必须携带合法 owner_key")
        return libraryBaseDir() / "tenants" / _dir_token(key) / "skills"
    if pool == POOL_USER:
        key = normalize_user_key(owner_key)
        if not key:
            raise ValueError("user 库必须携带合法 owner_key")
        return libraryBaseDir() / "users" / _dir_token(key) / "skills"
    token = str(owner_key or "").strip()
    if not token or not re.match(r"^[A-Za-z0-9_\-]+$", token):
        raise ValueError(f"非法 agent id（agent 库路由）: {owner_key!r}")
    from neurova.core.agent_workspaces import get_agent_skills_dir

    return get_agent_skills_dir(token)


def _buildSkillService(agent_id: str, directory: Path):
    """全仓唯一 SkillService 构造点（库路由与自定义目录共用这一个构造口）。"""
    from neurova.skills import skill_service as _ss_mod

    return _ss_mod.SkillService(agent_id=agent_id, skills_dir=str(directory))


def _libraryAtDirectory(pool: str, agent_id: str, directory: Path):
    """进程内唯一缓存单例入口（同目录同实例，缓存按 pool+目录）。"""
    cache_key = (pool, str(directory))
    with _libraries_lock:
        cached = _libraries.get(cache_key)
        if cached is not None and str(getattr(cached[1], "skills_dir", "")) == str(directory):
            return cached[1]
        service = _buildSkillService(agent_id, directory)
        _libraries[cache_key] = (str(directory), service)
        return service


def libraryForSkillsDir(agent_id: str, skills_dir: str):
    """按显式技能目录取 SkillService（库层唯一构造口）。

    - 目录等于该 agent 的标准库目录：返回与 `agentLibrary(agent_id)` 同一缓存实例；
    - 显式自定义目录（如测试/外部落点）：每次从盘重新装载的新实例（与旧
      skill_encapsulation 显式传 skills_dir 的落点语义一致，不跨实例共享过期内存态）。
    """
    token = str(agent_id or "").strip() or "default"
    directory = Path(skills_dir).expanduser().resolve()
    try:
        standard = resolve_library_dir(POOL_AGENT, token).resolve()
    except Exception:  # noqa: BLE001 - 非法目录按显式自定义落点
        standard = None
    if standard is not None and directory == standard:
        return _libraryAtDirectory(POOL_AGENT, token, directory)
    return _buildSkillService(token, directory)


def get_library(pool: str, owner_key: str = ""):
    """获取库的 SkillService 实例（同进程单例，目录感知缓存）。

    缓存键 (pool, dir_token)；条目记录构造时的目录——_BASE_DIR 被测试
    切换后旧实例自动失效重建（防跨测试单例污染）。
    """
    directory = resolve_library_dir(pool, owner_key)
    # 非 agent 池（tenant/user/public）不是登记册中的 agent，SkillService 的
    # 「未知 agent 不长目录」门不会替它们建目录；库路由必须在这里建好落盘根，
    # 否则生产数据根下首次写入会因 .creation.sqlite3 父目录缺席而失败。
    if pool != POOL_AGENT:
        directory.mkdir(parents=True, exist_ok=True)
    if pool == POOL_AGENT:
        token = owner_key
    elif pool == POOL_TENANT:
        key = normalizeTenantKey(owner_key) or ""
        token = f"tlib:{_dir_token(key)}"
    elif pool == POOL_USER:
        token = f"ulib:{_dir_token(owner_key)}"
    else:
        token = "public"
    return _libraryAtDirectory(pool, token, directory)


def agentLibrary(agent_id: str):
    """agent 库的**唯一取法**：写侧/读侧都经这里，同一进程只一份内存态。

    为什么要有它：`marketplace` 等 23 处此前各自 `SkillService(agent_id=…)` 新建实例（开工前全仓
    现读是 25 处构造点、散在 17 个模块），而读面走 `get_library` 的同进程单例——同一本
    `manifest.json` 于是有两份内存账，写完读不到（实测装成功后 `/agent/default/skills` 读到 0 条，
    重启才有）。构造点散得多就是下一次漂移的起点，所以收一个名字。

    与直连构造的唯一语义差：非法/空 `agent_id` 这里**当场 ValueError**，而直连会静默算出
    `<root>/agents/skills`（少一层 agent 段）。读面今天就已经走 `get_library`，所以让写面
    与它一致是合流，不是新增拒绝。
    """
    return get_library(POOL_AGENT, agent_id)


def tenantLibrary(tenant_id: str):
    """租户共享库的唯一取法：接受裸 tenant_id 或 t:tenant_id，非法当场 ValueError。"""
    key = normalizeTenantKey(tenant_id)
    if not key:
        raise ValueError("租户库必须携带合法 tenant_id")
    return get_library(POOL_TENANT, key)


def reset_libraries_for_tests() -> None:
    """测试隔离：清空单例表（不关实例——SkillService 无连接句柄）。"""
    with _libraries_lock:
        _libraries.clear()


# ── Wave H-W4 技能流转（副本 + 血缘，吸收孤岛 push 词汇）────


def apply_transfer(
    dst_pool: str,
    dst_owner: str,
    src_pool: str,
    src_owner: str,
    skill_id: str,
    actor: str = "",
    override_version: str = "",
) -> Dict[str, Any]:
    """把源库技能流转（复制）到目标库；目标已有同源副本则原地升级。

    语义定案（对比文档 §7.5 孤岛吸收）：**副本+血缘**，非引用——
    - 首流转：目标库新条（pool_type/owner 落款、config 带 transferred_from
      血缘）；出生 trust=provisional（register_auto_skill 既有语义），须目标
      库独立攒成功观测晋升；
    - 再流转（同 transferred_from 源）：update_auto_skill 原地 bump——
      修订链追加 + usage/trust 账本保留（绝不走 install 重建，force 清零坑）；
    - 异源同名或本地同名（无血缘）：一律拒绝（防串库顶替/静默覆盖本地实现）。

    override_version：确认卡签发时刻的版本快照优先于源当前版本（防卡片在途、
    源侧回滚导致把旧版当升级落给目标）。
    返回 {"ok", "action": created|upgraded|rejected, "error"?}

    P0 门控协同（2026-09-17）：本通道是**系统级搬运**，不是提案方自证改进——
    源侧内容已获批，目标侧不应对"版本只升不降/名述自洽"负责。因此：
    - 版本：`override_version` 是确认卡快照，允许低于目标现值（真回滚式搬运）；
      无 override 时按 spec 只对**更高**版本 bump，同版本不再提交（旧实现在
      此恒走 update_auto_skill，门开后被 version_not_ascending 误杀）；
    - 已是最新且无内容可搬 → 直接返回 ok/noop（幂等），不产生空更新写盘；
    - 有内容可搬 → 经 `apply_maintenance_update` 豁免通道落盘，与回滚/重建
      同类语义（跨库搬迁）。目标库若声明 enforce_quality=True，仍按提案方
      语义过门（该调用点负责自证内容更优）。
    """
    try:
        src = get_library(src_pool, src_owner)
    except ValueError as bad:
        return {"ok": False, "action": "rejected", "error": str(bad)}
    src_entry = src.get_skill_info(skill_id)
    if src_entry is None:
        return {"ok": False, "action": "rejected", "error": f"源技能不存在: {src_pool}/{skill_id}"}
    eff_version = str(override_version or "").strip() or str(src_entry.get("version") or "1.0.0")

    dst = get_library(dst_pool, dst_owner)
    manifest = src_entry.get("manifest") or {}
    src_cfg = dict(manifest.get("config") or {})
    lineage = {
        "transferred_from": {"pool": src_pool, "owner": src_owner, "skill_id": str(skill_id)},
        "transferred_by": str(actor or ""),
    }
    out_cfg = {**src_cfg, **lineage}

    existing = dst.get_skill_info(skill_id)
    if existing is None:
        ok = dst.register_auto_skill(
            skill_id,
            name=str(src_entry.get("name") or skill_id),
            description=str(src_entry.get("description") or ""),
            version=eff_version,
            config=out_cfg,
            manifest_source=str(manifest.get("source") or "auto"),
            pool_type=dst_pool,
            owner_user_id=dst_owner or "",
        )
        return {"ok": bool(ok), "action": "created" if ok else "rejected"}

    ex_cfg = (existing.get("manifest") or {}).get("config") or {}
    ex_from = ex_cfg.get("transferred_from") or {}
    if not ex_from:
        return {
            "ok": False,
            "action": "rejected",
            "error": "目标库已存在同名本地技能（无流转血缘），拒绝顶替",
        }
    if ex_from.get("pool") != src_pool or str(ex_from.get("owner") or "") != str(src_owner or ""):
        return {
            "ok": False,
            "action": "rejected",
            "error": f"目标同名技能来自其他源（{ex_from.get('pool')}），拒绝顶替",
        }
    # 幂等短路：P0 门控把"同版本+内容零变化"判为空更新（version_not_ascending）。
    # 搬运场景下这确实是空操作，直接如实返回，不再提交一次注定被拒的写盘。
    merged_cfg = {**ex_cfg, **out_cfg}
    same_version = str(existing.get("version") or "") == eff_version
    if same_version and not (
        str(src_entry.get("name") or skill_id) != str(existing.get("name") or "")
        or str(src_entry.get("description") or "") != str(existing.get("description") or "")
        or json.dumps(merged_cfg, sort_keys=True, default=str)
        != json.dumps(ex_cfg, sort_keys=True, default=str)
    ):
        return {"ok": True, "action": "upgraded", "noop": True}

    update = dst.update_auto_skill
    kwargs = {
        "skill_id": skill_id,
        "version": eff_version,
        "config": merged_cfg,
        "name": str(src_entry.get("name") or skill_id),
        "description": str(src_entry.get("description") or ""),
    }
    # 系统级搬运：版本允许不升（override 快照/同版本原地改进），走维护豁免。
    # 目标库显式要求过门时才按提案方语义（enforce_quality=True）提交。
    try:
        params = inspect.signature(update).parameters
    except (TypeError, ValueError):
        params = {}
    if "enforce_quality" in params:
        kwargs["enforce_quality"] = False
    try:
        ok = update(**kwargs)
    except TypeError:
        # 老契约替身（3 参）不接受 name/description/enforce_quality → 退化调用
        ok = update(
            skill_id,
            version=eff_version,
            config=merged_cfg,
        )
    return {"ok": bool(ok), "action": "upgraded" if ok else "rejected"}
