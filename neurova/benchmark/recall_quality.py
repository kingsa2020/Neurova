# -*- coding: utf-8 -*-
"""D7 召回质量评测核心（可复用）。

消费方：
- tests/performance/memory/test_memoryRecallTemperatureBenchmark.py（三态对照基准）
- neurova/benchmark/recall_auto_tune.py（自动调参工具，D8）

语料/查询集/指标计算单一事实源在此。评测走生产融合召回
（NeurovaRecallEngine），语料经 SQL 直插 + 受控温度改写（切勿与
remember 交错开第二条连接的未提交事务——会把 manager 持久化锁死）。
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from neurova.cognitive_layers.memory_layer.manager import MemoryManager

# ── 近期热点（8 条，C 态温度 92~97，刚访问）────────────────────────────
HOT_TOPICS = [
    ("h1", "已记录：进食虾后出现皮疹，待复查过敏原", "下周部门聚餐订菜单，哪类菜要先帮你划掉"),
    ("h2", "已记录：12 月 3 日 07:50 的航班飞新加坡", "那天去机场叫车应该约几点"),
    ("h3", "已记录：差旅场景 VPN 稳定性问题待解决", "下次在外地办公，网络方面要注意什么"),
    ("h4", "已记录：房租现价 12000，明年涨到 13000", "帮我算算居住成本涨了多少个百分点"),
    ("h5", "已记录：孩子每周二、周四放学后游泳训练", "帮我看下周中哪几天傍晚不适合安排加班"),
    ("h6", "已记录：午后禁咖啡因，已改洋甘菊茶", "下午茶歇的饮品帮我参谋一下"),
    ("h7", "已记录：投标截止本月 25 日 17:00，需附资质复印件", "我最晚哪天要把材料准备齐"),
    ("h8", "已记录：健身节奏为周一三五午间四十分钟", "帮我把午休里固定出运动时段"),
]

# ── 老而重要（8 条，结晶+重要，C 态温度 55~65，60 天未访问）────────────
OLD_IMPORTANT = [
    ("o1", "公司成立于 2015 年 3 月", "公司是什么时候成立的"),
    ("o2", "核心产品代号是星轨", "我们的核心产品代号叫什么"),
    ("o3", "年假政策：入职满三年每年 15 天", "满三年的年假有几天"),
    ("o4", "报销需要直属上级和财务双签", "报销的审批流程是什么"),
    ("o5", "数据库默认时区是 UTC", "数据库用的时区是什么"),
    ("o6", "客服热线是 400-800-1234", "客服电话是多少"),
    ("o7", "月度复盘固定在每月最后一个周五", "复盘会一般什么时候开"),
    ("o8", "生产环境禁止 root 直连", "生产环境的登录方式有什么要求"),
]

# ── 冷门强相关（8 条，C 态温度 22~28，90 天未访问，文本强相关）─────────
COLD_RELEVANT = [
    ("c1", "仓库温湿度传感器型号是 SHT31", "仓库的温湿度传感器是什么型号"),
    ("c2", "服务器机房在合肥", "机房在哪个城市"),
    ("c3", "供应商对接人姓陈", "供应商那边对接人姓什么"),
    ("c4", "报表工具用的是 Metabase", "公司的报表工具是什么"),
    ("c5", "办公室绿植每周五浇水", "办公室绿植什么时候浇水"),
    ("c6", "我的停车位编号是 B12", "我的停车位是几号"),
    ("c7", "备用网络热点编号是 88888888", "备用网络的编号是什么"),
    ("c8", "打印机型号是 HP M405", "打印机是什么型号"),
]

# ── 易混淆对（6 对：内容相近，查询只应命中目标那条）────────────────────
CONFUSABLE_PAIRS = [
    ("p1a", "前端负责人是张伟", "p1b", "后端负责人是李强", "前端负责人是谁"),
    ("p2a", "上海仓库在浦东新区", "p2b", "北京仓库在大兴区", "上海的仓库在哪个区"),
    ("p3a", "A 项目预算是 50 万", "p3b", "B 项目预算是 80 万", "A 项目的预算是多少"),
    ("p4a", "周一例会在九点", "p4b", "周四例会在十点", "周一例会几点开"),
    ("p5a", "报销系统账号是 fin01", "p5b", "OA 系统账号是 admin01", "报销系统的账号是什么"),
    ("p6a", "新人导师是王芳", "p6b", "新人导师助理是刘明", "新人导师是谁"),
]

# ── 专属诱饵（E1：单路词法会选错、融合应避开的 decoy 行）────────────────
# 三型：换主体（共享查询词面但主体不同）/ 数字近似 / 时间表述近似。
# 每条进检索池参与排序；trap 判据＝诱饵排名不得先于目标（decoy rank < expected
# rank 即 trap_fail）。诱饵是检索哨兵：出现 trap_fail 须登记根因卡号，不许删
# 诱饵凑绿。confusable 对（p*）自带互诱，不在此重复配置。
_DECOY_ROWS = [
    ("dk01", "同事聚会的菜单里有虾仁炒饭"),
    ("dk02", "12 月 30 日 07:50 的航班飞东京"),
    ("dk03", "新入职同事的 VPN 账号已开通"),
    ("dk04", "隔壁城市月租金均价约 1200"),
    ("dk05", "游泳馆周一闭馆例行检修"),
    ("dk06", "下午茶歇提供低因咖啡选项"),
    ("dk07", "项目评审会定在本月 25 日上午十点"),
    ("dk08", "健身卡年费续期提醒已发出"),
    ("dk09", "2015 年是公司第一版官网上线年份"),
    ("dk10", "病假连续 15 天起按长病假流程走"),
    ("dk11", "双签图标的设计规范已更新"),
    ("dk12", "UTC 时间戳在日志里的展示格式说明"),
    ("dk13", "400 开头的号码统一按推销投诉线处理"),
    ("dk14", "每月最后一天是工资发放日"),
    ("dk15", "root 密码保管在机房保险柜"),
    ("dk16", "合肥市出差报销标准已发布"),
    ("dk17", "访客停车位集中在负一层 V 区"),
    ("dk18", "8888 是前台分机号"),
    ("dk19", "报表模板库地址已迁移到新门户"),
    ("dk20", "绿植领养活动本周开始报名"),
]

# query 文本 → 专属诱饵 role 列表（覆盖三类代表 case；未列出的查询不判 trap）
DECOY_MAP = {
    "下周部门聚餐订菜单，哪类菜要先帮你划掉": ["dk01"],
    "那天去机场叫车应该约几点": ["dk02"],
    "下次在外地办公，网络方面要注意什么": ["dk03"],
    "帮我算算居住成本涨了多少个百分点": ["dk04"],
    "帮我看下周中哪几天傍晚不适合安排加班": ["dk05"],
    "下午茶歇的饮品帮我参谋一下": ["dk06"],
    "我最晚哪天要把材料准备齐": ["dk07"],
    "帮我把午休里固定出运动时段": ["dk08"],
    "公司是什么时候成立的": ["dk09"],
    "满三年的年假有几天": ["dk10"],
    "报销的审批流程是什么": ["dk11"],
    "数据库用的时区是什么": ["dk12"],
    "客服电话是多少": ["dk13"],
    "复盘会一般什么时候开": ["dk14"],
    "生产环境的登录方式有什么要求": ["dk15"],
    "机房在哪个城市": ["dk16"],
    "我的停车位是几号": ["dk17"],
    "备用网络的编号是什么": ["dk18"],
    "公司的报表工具是什么": ["dk19"],
    "办公室绿植什么时候浇水": ["dk20"],
}

# ── 干扰项底料（程序化展开，确定性无随机）───────────────────────────────
_DISTRACTOR_SEEDS = [
    "会议室白板笔更换", "文档站暗色主题上线", "食堂周三供应红烧肉", "打卡系统升级人脸识别",
    "项目周报改飞书表格", "公司门口修路绕行", "新打印机支持双面打印", "客服排班软件更换",
    "办公室门禁卡年度续期", "代码仓默认分支改名", "邮件签名加法务声明", "差旅报销附行程单",
    "测试环境数据库每晚重置", "企业微信头像更换", "年会节目报名启动", "楼下快递柜扩容",
    "机房空调检修预告", "内网门户首页加导航", "新同事培训视频六集", "前台电话更换",
    "办公软件升级新版", "食堂饭卡手机充值", "公司班车增线路", "值班室搬到二楼",
    "团建地点投票启动", "打印纸节约使用", "耗材领用登记", "工位绿植轮换",
]

_QUERY_CATEGORIES = ["recent_hot", "old_important", "cold_relevant", "confusable"]

# 各状态温度分配：A=100 均匀 / B=60 均匀 / C=按角色塑形（D5 设计终态）
_STATE_ASSIGNS = {
    "A": lambda _i: 100.0,
    "B": lambda _i: 60.0,
}


def build_corpus_specs() -> Tuple[
    List[Tuple[str, str, Callable[[str], Optional[float]], float, int, float, str]],
    List[Tuple[str, str, str, Optional[str]]],
]:
    """返回 (rows, queries)。

    rows: (role_id, content, temp_fn(state)->float|None, last_accessed_days_ago,
            access_count, importance, lifecycle_stage)
    queries: (category, query_text, expected_role, confusable_role|None)
    """
    rows: list = []
    queries: list = []

    for i, (rid, content, probe) in enumerate(HOT_TOPICS):
        rows.append((rid, content, lambda s, i=i: 92.0 + (i % 6) if s == "C" else None,
                     0.01, 10 + i % 5, 40.0, "active"))
        queries.append(("recent_hot", probe, rid, None))

    for i, (rid, content, probe) in enumerate(OLD_IMPORTANT):
        rows.append((rid, content, lambda s, i=i: 55.0 + (i % 11) if s == "C" else None,
                     60.0, 3, 90.0, "crystallized"))
        queries.append(("old_important", probe, rid, None))

    for i, (rid, content, probe) in enumerate(COLD_RELEVANT):
        rows.append((rid, content, lambda s, i=i: 22.0 + (i % 7) if s == "C" else None,
                     90.0, 0, 30.0, "active"))
        queries.append(("cold_relevant", probe, rid, None))

    for i, (ra, ca, rb, cb, probe) in enumerate(CONFUSABLE_PAIRS):
        base = 50.0 + (i % 11)
        rows.append((ra, ca, lambda s, b=base: b if s == "C" else None, 10.0, 2, 40.0, "active"))
        rows.append((rb, cb, lambda s, b=base: b if s == "C" else None, 10.0, 2, 40.0, "active"))
        queries.append(("confusable", probe, ra, rb))

    for i in range(28):
        seed = _DISTRACTOR_SEEDS[i % len(_DISTRACTOR_SEEDS)]
        rows.append((f"distract{i:02d}", f"例行记录 {i:02d}：{seed}（备忘编号 {i:02d}）",
                     lambda s, i=i: 25.0 + (i * 37 % 51) if s == "C" else None,
                     (i % 40) + 1, i % 4, 30.0, "active"))

    # 专属诱饵行：温度/时间走 distractor 同款程序化分配（三态对照一致）
    for i, (rid, content) in enumerate(_DECOY_ROWS):
        rows.append((rid, content,
                     lambda s, i=i: 28.0 + (i * 29 % 41) if s == "C" else None,
                     (i % 33) + 1, i % 3, 30.0, "active"))

    return rows, queries


def state_temperature(temp_fn: Callable[[str], Optional[float]], state: str) -> float:
    """A=100 均匀 / B=60 均匀 / C=按角色塑形；未知状态回退 60。"""
    if state == "A":
        return 100.0
    if state == "B":
        return 60.0
    v = temp_fn(state)
    return v if v is not None else 60.0


def build_seeded_manager(
    db_path: str,
    state: str,
    rows: Optional[List[tuple]] = None,
    now_override: Optional[datetime] = None,
    fixed_ids: bool = False,
) -> Tuple[MemoryManager, Dict[str, str], List[tuple]]:
    """建库 → 播种语料（SQL 批量改写温度/元数据）→ 分层装载。

    db_path 的父目录须已存在。rows 缺省用 build_corpus_specs() 的语料。
    now_override（E1 冻结重放）：固定时间基准，播种的时间戳全部由它派生——
    不传保持现行为（datetime.now，读数随跑漂移的根源之一）。
    fixed_ids（E1 冻结重放）：remember 直接固定业务 id=role_id，排除
    计数序跨库漂移（manager_ingest 默认 mem_{counter} 初值随库变）。
    注意：温度改写必须在全部 remember 完成后一次性提交——与 remember
    交错开第二条连接的未提交事务会把 manager 持久化锁死（database is
    locked，每行 33s 重试）。
    """
    from neurova.core.cancel_token import clearTurnCancelToken

    clearTurnCancelToken()
    if rows is None:
        rows, queries = build_corpus_specs()
    else:
        _, queries = build_corpus_specs()
    # 评测只读播种（_hit_writeback=False，E1 冻结重放）：ranking 评测不得
    # 改变被测状态——命中回温（touch 写真实时钟/creditRecallHits 比例回温/
    # 事件消费）会让跑序影响后续读数（实测根因）。manager.py 尺寸棘轮钉死
    # 构造面，评测装置构造后显式注入属性；mixin 侧 getattr 默认 True，生产
    # 零行为变化。
    manager = MemoryManager(db_path=str(db_path), agent_id="dq", enable_buffer=False)
    manager._hit_writeback = False
    role_to_id: Dict[str, str] = {}
    pending: List[tuple] = []
    now = now_override if now_override is not None else datetime.now(timezone.utc)
    for rid, content, temp_spec, idle_days, access_count, importance, stage in rows:
        remember_kwargs: Dict[str, Any] = dict(
            content=content,
            memory_type="semantic" if stage == "crystallized" else "episodic",
            metadata={"chat_scope": "direct"},
        )
        if fixed_ids:
            remember_kwargs["id"] = rid
        mem_id = manager.remember(**remember_kwargs)
        role_to_id[rid] = mem_id
        # temp_spec 兼容两形态：callable=动态语料（走 state_temperature 单源，
        # A/B 态返回 None 时回退 60）；数值=fixture 冻结行（重放路径直接用
        # 冻结值，不再按态重算）
        temp_value = (
            state_temperature(temp_spec, state) if callable(temp_spec) else float(temp_spec)
        )
        la = (now - timedelta(days=idle_days)).isoformat()
        created = (now - timedelta(days=idle_days + 5)).isoformat()
        pending.append((temp_value, la, access_count,
                        importance, stage, created, mem_id))
    conn = sqlite3.connect(str(manager._persist_db_path))
    for args in pending:
        conn.execute(
            "UPDATE memories SET temperature = ?, last_accessed_at = ?,"
            " access_count = ?, importance = ?, lifecycle_stage = ?,"
            " created_at = ? WHERE id = ?",
            args,
        )
    conn.commit()
    conn.close()
    # 以受控温度重载快照（热层/冷层分层装载）
    manager._load_from_db()
    if not manager._cold_load_done.wait(timeout=30):
        raise TimeoutError("评测语料冷层装载未完成，不能开始重放")
    return manager, role_to_id, queries


def warmup_engine(engine, queries: List[tuple], role_to_id: Dict[str, str], rounds: int = 1) -> None:
    """评测预热：空跑查询集丢弃结果（首跑懒初始化效应，之后恒定）。

    实测：首次查询集大量 miss（语义检索懒构建/嵌入首装），第二遍起读数
    恒定——评测协议预热一遍丢弃，正式跑从稳态开始（对齐主流评测纪律）。
    """
    for _ in range(max(0, rounds)):
        run_recall_queries(engine, queries, role_to_id)


def evaluate_deterministic(
    db_path: str,
    state: str = "C",
    rows: Optional[List[tuple]] = None,
    now_override: Optional[datetime] = None,
    fixed_ids: bool = False,
    decoy_map: Optional[Dict[str, List[str]]] = None,
    clock=None,
    warmup_rounds: int = 1,
) -> Tuple[Dict[str, Any], Dict[str, Dict[str, Any]], Any, Dict[str, str], List[tuple]]:
    """确定性评测组装入口：播种（只读+冻结）→ 冻结时钟引擎 → 预热 → 正式跑。

    E1 冻结重放与本地 A/B 共用：全部随机源钉死（语料/时间戳/id/打分时钟/
    命中回写），预热丢弃首跑懒初始化效应。
    """
    manager, role_to_id, queries = build_seeded_manager(
        db_path, state, rows=rows, now_override=now_override, fixed_ids=fixed_ids,
    )
    engine = make_engine(manager, clock=clock)
    warmup_engine(engine, queries, role_to_id, rounds=warmup_rounds)
    metrics, per_cat = run_recall_queries(engine, queries, role_to_id, decoy_map=decoy_map)
    return metrics, per_cat, manager, role_to_id, queries


def make_engine(manager: MemoryManager, clock=None):
    """构造与生产同源的融合召回引擎（唯一装配入口 buildRecallEngine）。

    clock（E1）：注入冻结打分时钟——recency 分每查询现算 now，真实时钟下
    两次跑的秒级差会让新鲜记忆衰减分微变、同分附近翻序（recent_hot 类漂移
    的最终根因，neurova_recall._recency_score）。不传保持真实时钟。
    """
    from neurova.cognitive_layers.memory_layer.neurova_recall import buildRecallEngine

    return buildRecallEngine(manager, clock=clock)


def run_recall_queries(
    engine,
    queries: List[tuple],
    role_to_id: Dict[str, str],
    limit: int = 5,
    channels: Optional[List[Any]] = None,
    decoy_map: Optional[Dict[str, List[str]]] = None,
) -> Tuple[Dict[str, Any], Dict[str, Dict[str, Any]]]:
    """跑查询集并聚合 Hit@5 / MRR（整体 + 分类别）。

    decoy_map（E1）：query 文本 → 专属诱饵 role 列表。传入时逐查询判 trap
    （诱饵排名先于目标 = trap_fail）并记录明细。trap-first：metrics 的
    trap_fail / trap_failures 键位于 hit5/mrr 之前——读数失败时先看诱饵
    是否误导，再看正答（对方评测方法论的同款纪律）。
    """
    per_cat: Dict[str, Dict[str, Any]] = {}
    trap_failures: List[Dict[str, Any]] = []
    reconstructionSum = 0.0
    reconstructionN = 0
    from neurova.cognitive_layers.memory_layer.reconstruction_probe import (
        extractMaskableTokens,
        maskAndReconstruct,
    )

    for category, query, expected_rid, confusable_rid in queries:
        expected = role_to_id[expected_rid]
        result = engine.recall(query, limit=limit, channels=channels)
        recalled = [m.memory_id for m in result.recalled_memories[:limit]]
        # M2：查询里的值 token 能否从召回正文读回（区分“相似但不可用”）。
        queryTokens = extractMaskableTokens(query)
        if queryTokens:
            contents = [
                str(getattr(memory, "content", "") or "")
                for memory in result.recalled_memories[:limit]
            ]
            probe = maskAndReconstruct(
                query, 1.0, neighbors=contents, maskTokens=queryTokens
            )
            reconstructionSum += float(probe["reconstructionRecall"])
            reconstructionN += 1
        hit = expected in recalled
        rank = recalled.index(expected) + 1 if expected in recalled else 0
        mrr = 1.0 / rank if rank else 0.0
        cat = per_cat.setdefault(category, {"hits": 0, "n": 0, "mrr_sum": 0.0, "pair_win": 0})
        cat["n"] += 1
        cat["hits"] += int(hit)
        cat["mrr_sum"] += mrr
        if confusable_rid:
            mate = role_to_id[confusable_rid]
            mate_rank = recalled.index(mate) + 1 if mate in recalled else 99
            cat["pair_win"] += int(bool(rank) and rank < mate_rank)
        if decoy_map:
            for decoy_rid in decoy_map.get(query, []):
                decoy_id = role_to_id.get(decoy_rid)
                if decoy_id is None:
                    continue
                decoy_rank = recalled.index(decoy_id) + 1 if decoy_id in recalled else 0
                # trap：诱饵进了 top-k 且排在目标之前（目标未召回视 rank=∞）
                if decoy_rank and (not rank or decoy_rank < rank):
                    cat["trap_fail"] = cat.get("trap_fail", 0) + 1
                    trap_failures.append({
                        "category": category,
                        "query": query,
                        "expected_rid": expected_rid,
                        "decoy_rid": decoy_rid,
                        "expected_rank": rank,
                        "decoy_rank": decoy_rank,
                    })

    # trap-first：trap 键排在 hit5/mrr 之前
    metrics: Dict[str, Any] = {
        "trap_fail": sum(c.get("trap_fail", 0) for c in per_cat.values()),
        "trap_failures": trap_failures,
        "hit5": 0,
        "mrr": 0.0,
        "n": 0,
    }
    for category, agg in per_cat.items():
        agg["hit5_rate"] = agg["hits"] / agg["n"]
        agg["mrr"] = agg["mrr_sum"] / agg["n"]
        metrics[category] = dict(agg)
        metrics["hit5"] += agg["hits"]
        metrics["mrr"] += agg["mrr_sum"]
        metrics["n"] += agg["n"]
    metrics["hit5"] = metrics["hit5"] / metrics["n"]
    metrics["mrr"] = metrics["mrr"] / metrics["n"]
    metrics["reconstruction_state"] = "measured" if reconstructionN else "unevidenced"
    metrics["reconstruction_recall"] = (
        round(reconstructionSum / reconstructionN, 4) if reconstructionN else None
    )
    metrics["reconstruction_measured"] = reconstructionN
    return metrics, per_cat


def collect_query_verdicts(
    engine,
    queries: List[tuple],
    role_to_id: Dict[str, str],
    limit: int = 5,
    channels: Optional[List[Any]] = None,
    decoy_map: Optional[Dict[str, List[str]]] = None,
) -> List[Dict[str, Any]]:
    """逐 query 判定明细（hit/rank/trap）——复核器与诊断共用同一跑法。"""
    verdicts: List[Dict[str, Any]] = []
    for category, query, expected_rid, confusable_rid in queries:
        expected = role_to_id[expected_rid]
        result = engine.recall(query, limit=limit, channels=channels)
        recalled = [m.memory_id for m in result.recalled_memories[:limit]]
        rank = recalled.index(expected) + 1 if expected in recalled else 0
        decoy_ranks: Dict[str, int] = {}
        if decoy_map:
            for decoy_rid in decoy_map.get(query, []):
                decoy_id = role_to_id.get(decoy_rid)
                if decoy_id is None:
                    continue
                decoy_ranks[decoy_rid] = (
                    recalled.index(decoy_id) + 1 if decoy_id in recalled else 0
                )
        mate_rank = 0
        if confusable_rid:
            mate_id = role_to_id[confusable_rid]
            mate_rank = recalled.index(mate_id) + 1 if mate_id in recalled else 0
        verdicts.append({
            "category": category,
            "query": query,
            "expected_rid": expected_rid,
            "hit": bool(rank),
            "rank": rank,
            "mate_rank": mate_rank,
            "traps": {rid: rk for rid, rk in decoy_ranks.items() if rk and (not rank or rk < rank)},
        })
    return verdicts


def run_recall_queries_with_review(
    engine,
    queries: List[tuple],
    role_to_id: Dict[str, str],
    limit: int = 5,
    channels: Optional[List[Any]] = None,
    decoy_map: Optional[Dict[str, List[str]]] = None,
    reviews: int = 2,
) -> Tuple[Dict[str, Any], Dict[str, Dict[str, Any]]]:
    """带失败复核的评测跑（judge 多数复核的确定性对应物）。

    失败判定（hit=0 或有 trap）重跑 reviews 次取多数——多数通过则不计失败。
    确定性引擎下复核结果恒同（零成本保险）；为未来含模型评测预留接口：
    单一噪声样本不得推翻一次合格判定（对方 judge 纪律同款语义）。
    """
    total_rounds = 1 + reviews
    pass_needed = total_rounds // 2 + 1
    rounds: List[List[Dict[str, Any]]] = []
    for _ in range(total_rounds):
        rounds.append(collect_query_verdicts(engine, queries, role_to_id,
                                             limit=limit, channels=channels,
                                             decoy_map=decoy_map))
    per_cat: Dict[str, Dict[str, Any]] = {}
    trap_failures: List[Dict[str, Any]] = []
    for qi, (category, query, expected_rid, confusable_rid) in enumerate(queries):
        verdicts = [r[qi] for r in rounds]
        hit_votes = sum(1 for v in verdicts if v["hit"])
        hit = hit_votes >= pass_needed
        ranks = [v["rank"] for v in verdicts if v["rank"]]
        # 复核通过的 rank 取多数遍的中位；全失败记 0
        rank = sorted(ranks)[len(ranks) // 2] if hit and ranks else 0
        mrr = 1.0 / rank if rank else 0.0
        cat = per_cat.setdefault(category, {"hits": 0, "n": 0, "mrr_sum": 0.0, "pair_win": 0})
        cat["n"] += 1
        cat["hits"] += int(hit)
        cat["mrr_sum"] += mrr
        if confusable_rid:
            # pair_win 语义与 run_recall_queries 一致：目标 rank 优于 mate rank
            mate_wins = sum(
                1 for v in verdicts
                if v["rank"] and (not v["mate_rank"] or v["rank"] < v["mate_rank"])
            )
            cat["pair_win"] += int(mate_wins >= pass_needed)
        for rid in sorted({rid for v in verdicts for rid in v.get("traps", {})}):
            # trap 多数裁决：traps 出现遍数 ≥ pass_needed 才记失败
            trap_rounds = sum(1 for v in verdicts if rid in v.get("traps", {}))
            if trap_rounds >= pass_needed:
                cat["trap_fail"] = cat.get("trap_fail", 0) + 1
                trap_failures.append({
                    "category": category,
                    "query": query,
                    "expected_rid": expected_rid,
                    "decoy_rid": rid,
                    "expected_rank": rank,
                    "decoy_rank": min(v["traps"][rid] for v in verdicts if rid in v["traps"]),
                })

    metrics: Dict[str, Any] = {
        "trap_fail": sum(c.get("trap_fail", 0) for c in per_cat.values()),
        "trap_failures": trap_failures,
        "hit5": 0,
        "mrr": 0.0,
        "n": 0,
    }
    for category, agg in per_cat.items():
        agg["hit5_rate"] = agg["hits"] / agg["n"]
        agg["mrr"] = agg["mrr_sum"] / agg["n"]
        metrics[category] = dict(agg)
        metrics["hit5"] += agg["hits"]
        metrics["mrr"] += agg["mrr_sum"]
        metrics["n"] += agg["n"]
    metrics["hit5"] = metrics["hit5"] / metrics["n"]
    metrics["mrr"] = metrics["mrr"] / metrics["n"]
    return metrics, per_cat


# ── E1 冻结重放（freeze-and-replay）──────────────────────────────────────
# 动机（实测）：D7 读数跨跑漂移——时间基准漂移 400 天 MRR 0.5917→0.7944；
# 同冻结基准跨进程仍漂（0.6278/0.6167/0.6344）；全量跑红单跑绿（跑序污染）。
# 分数变化可能来自语料时间/id 运气/跑序而非检索代码改动。重放装置把全部
# 随机源钉死：语料+时间戳+id 冻结进 fixture，重放在独立子进程内以固定
# PYTHONHASHSEED 播种召回——此后分数漂移只能来自检索代码改动。

FIXTURE_VERSION = 1
FIXTURE_FROZEN_NOW = datetime(2026, 11, 1, 8, 0, 0, tzinfo=timezone.utc)


def freeze_fixture(path: str) -> Dict[str, Any]:
    """冻结 D7 语料（C 态分配+固定时间基准）+查询集+诱饵映射为 JSON fixture。"""
    rows, queries = build_corpus_specs()
    fixture = {
        "schema_version": FIXTURE_VERSION,
        "frozen_now": FIXTURE_FROZEN_NOW.isoformat(),
        "state": "C",
        "rows": [
            [rid, content, temp_fn("C"), idle_days, access_count, importance, stage]
            for rid, content, temp_fn, idle_days, access_count, importance, stage in rows
        ],
        "queries": [list(q) for q in queries],
        "decoy_map": DECOY_MAP,
    }
    import json

    with open(path, "w", encoding="utf-8") as f:
        json.dump(fixture, f, ensure_ascii=False)
    return fixture


def load_fixture(path: str) -> Dict[str, Any]:
    import json

    with open(path, "r", encoding="utf-8") as f:
        fixture = json.load(f)
    if fixture.get("schema_version") != FIXTURE_VERSION:
        raise ValueError(
            f"fixture 版本不匹配：期望 {FIXTURE_VERSION}，得到 {fixture.get('schema_version')}"
        )
    return fixture


def replay_fixture(
    work_dir: str,
    fixture_path: str,
    runs: int = 2,
    *,
    floor: Optional[float] = None,
    drop_temperature: bool = False,
) -> List[Dict[str, Any]]:
    """独立子进程重放 runs 遍，返回各遍 metrics；逐位一致由消费方断言。

    每遍：独立解释器进程（PYTHONHASHSEED=0 钉死）→ 读 fixture → 固定时间
    基准+固定 id 播种 → 融合召回 → metrics JSON 打到 stdout 末行。
    进程隔离排除跑序污染（D7 全量红单跑绿的形态）。

    floor / drop_temperature（D8 调参复用）：经 worker 命令行注入本次重放的
    自变量（只改进程内设置、不写回），保证候选读数与冻结重放同装置。
    """
    import json as _json
    import os
    import subprocess
    import sys
    from pathlib import Path

    db_root = Path(work_dir)
    db_root.mkdir(parents=True, exist_ok=True)
    metrics_list: List[Dict[str, Any]] = []
    for i in range(runs):
        # 每遍独立子目录：persist 库文件名固定（neurova_memories_persist.db，
        # 落在 db_path 同目录），共用 work_dir 会让第二遍召回第一遍的语料
        run_dir = db_root / f"run_{i}"
        run_dir.mkdir(parents=True, exist_ok=True)
        db_path = run_dir / "replay.db"
        env = dict(os.environ)
        env["PYTHONHASHSEED"] = "0"
        env["PYTHONIOENCODING"] = "utf-8"
        # 单线程钉死：ORT/BLAS 多线程浮点归约顺序在负载下偶发非确定，
        # 重放可复现性优先于速度。
        env["OMP_NUM_THREADS"] = "1"
        env["OPENBLAS_NUM_THREADS"] = "1"
        env["MKL_NUM_THREADS"] = "1"
        command = [sys.executable, "-m", "neurova.benchmark.replay_worker", fixture_path, str(db_path)]
        if floor is not None:
            command.extend(["--floor", f"{float(floor):.6f}"])
        if drop_temperature:
            command.append("--drop-temperature")
        proc = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=600,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"重放子进程失败（run {i}）：{proc.stderr[-2000:]}")
        lines = [ln for ln in proc.stdout.splitlines() if ln.startswith("METRICS_JSON:")]
        if not lines:
            raise RuntimeError(f"重放子进程无 metrics 输出（run {i}）")
        metrics_list.append(_json.loads(lines[-1][len("METRICS_JSON:"):]))
    return metrics_list


def _majority_snapshot(snapshots: List[str]) -> str:
    """取多数一致的快照（judge 多数复核的同款纪律）。

    对方评测哲学：单次红是重跑信号，不是回归证明——钉死全部已知随机源后
    仍存的极低频噪声（子进程环境残留），以 2/3 多数裁决吸收；系统性回归
    （检索代码改动）三遍全不一致或多数边唯一，照常红。
    """
    from collections import Counter

    counts = Counter(snapshots)
    top_snap, top_n = counts.most_common(1)[0]
    if top_n >= 2:
        return top_snap
    raise AssertionError(
        f"重放三遍无多数一致（系统性漂移，判定为回归）：\n{snapshots[0][:400]}"
    )


def replay_verdicts(work_dir: str, fixture_path: str, runs: int = 2) -> List[List[Dict[str, Any]]]:
    """逐 query 判定明细的多遍重放（诊断器：定位翻序 query 用）。"""
    import json as _json
    import os
    import subprocess
    import sys
    from pathlib import Path

    db_root = Path(work_dir)
    db_root.mkdir(parents=True, exist_ok=True)
    verdicts_list: List[List[Dict[str, Any]]] = []
    for i in range(runs):
        run_dir = db_root / f"run_{i}"
        run_dir.mkdir(parents=True, exist_ok=True)
        db_path = run_dir / "replay.db"
        env = dict(os.environ)
        env["PYTHONHASHSEED"] = "0"
        env["PYTHONIOENCODING"] = "utf-8"
        env["OMP_NUM_THREADS"] = "1"
        env["OPENBLAS_NUM_THREADS"] = "1"
        env["MKL_NUM_THREADS"] = "1"
        proc = subprocess.run(
            [sys.executable, "-m", "neurova.benchmark.replay_worker", fixture_path, str(db_path)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=600,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"重放子进程失败（run {i}）：{proc.stderr[-2000:]}")
        lines = [ln for ln in proc.stdout.splitlines() if ln.startswith("VERDICTS_JSON:")]
        if not lines:
            raise RuntimeError(f"重放子进程无 verdicts 输出（run {i}）")
        verdicts_list.append(_json.loads(lines[-1][len("VERDICTS_JSON:"):]))
    return verdicts_list


# ── HS-12 D7/E1 Temporal Cases（≥4，独立可复用集，不改动主 D7 30 条冻结集分母） ──

_TEMPORAL_BASE_NOW = datetime(2026, 11, 30, 8, 0, 0, tzinfo=timezone.utc)

TEMPORAL_CASES = [
    {
        "id": "temporal_in_window",
        "kind": "in_window",
        "description": "窗内命中：带相对时间词时命中 occurred_at 落入窗内的记忆",
        "query": "上个月的部署评审方案",
        "query_date": "2026-11-30",
        "expected_top": "tw_in_oct",
    },
    {
        "id": "temporal_out_of_window",
        "kind": "out_of_window",
        "description": "窗外不命中：窗内目标存在时窗外同词面记忆不得压过窗内，无窗内记忆时 temporal 通道返回空",
        "query": "去年 3 月的机房迁移记录",
        "query_date": "2026-11-30",
        "window_probe_only": True,
    },
    {
        "id": "temporal_date_ranking",
        "kind": "date_ranking",
        "description": "日期影响排序：同词面两行，带时间词「上周」时窗内排第 1；去掉时间词排序差异可测",
        "timed_query": "上周的线上发布审批意见",
        "plain_query": "线上发布审批意见",
        "query_date": "2026-11-30",
        "in_window_id": "tw_rank_last_week",
        "out_window_id": "tw_rank_old",
    },
    {
        "id": "temporal_date_ranking_query_date",
        "kind": "query_date_ranking",
        "description": "queryDate 影响排序：仅切换 queryDate 使靠近参考日期的记忆排第 1",
        "query": "项目里程碑回顾结论",
        "query_date_a": "2026-11-29",
        "expected_a": "tw_qd_nov",
        "query_date_b": "2026-07-06",
        "expected_b": "tw_qd_jul",
    },
    {
        "id": "temporal_no_invention",
        "kind": "no_invention",
        "description": "无日期不造日期：普通查询不产出解析窗且 boosted_count == 0",
        "query": "报销审批流程是什么",
        "query_date": None,
    },
]


def build_temporal_corpus_specs() -> List[Tuple[str, str, Optional[datetime], float]]:
    """构造 HS-12 D7 temporal 评测语料：(role_id, content, occurred_at, temperature)。"""
    return [
        ("tw_in_oct", "上个月部署评审方案：确定采用蓝绿发布", datetime(2026, 10, 15, 10, 0, tzinfo=timezone.utc), 50.0),
        ("tw_out_aug", "部署评审采用滚动发布方案（旧）", datetime(2026, 8, 12, 10, 0, tzinfo=timezone.utc), 55.0),
        ("tw_mig_2025", "去年 3 月机房迁移记录：完成核心交换机割接", datetime(2025, 3, 18, 9, 0, tzinfo=timezone.utc), 50.0),
        ("tw_mig_2026", "机房秋季演练预备清单与值班表", datetime(2026, 10, 20, 9, 0, tzinfo=timezone.utc), 50.0),
        ("tw_rank_last_week", "线上发布审批意见：确定张三终审，并补充复核流程说明", datetime(2026, 11, 25, 10, 0, tzinfo=timezone.utc), 48.0),
        ("tw_rank_old", "线上发布审批意见：李四终审（旧）", datetime(2026, 6, 5, 10, 0, tzinfo=timezone.utc), 62.0),
        ("tw_qd_nov", "项目里程碑回顾结论：灰度放量至两成并复核回滚阈值（十一月终版）", datetime(2026, 11, 28, 10, 0, tzinfo=timezone.utc), 50.0),
        ("tw_qd_jul", "项目里程碑回顾结论：灰度放量至两成并复核回滚阈值（七月旧版）", datetime(2026, 7, 5, 10, 0, tzinfo=timezone.utc), 50.0),
        ("tw_plain_fin", "报销审批流程是什么：直属上级与财务双签", None, 60.0),
    ]


def evaluate_temporal_cases(work_dir: str) -> Dict[str, Any]:
    """执行 HS-12 D7 temporal cases 确定性评测，返回逐条结果与通过率。"""
    from pathlib import Path
    from neurova.cognitive_layers.memory_layer.neurova_recall import (
        NeurovaRecallEngine,
        RecallChannel,
    )

    root = Path(work_dir)
    root.mkdir(parents=True, exist_ok=True)
    manager = MemoryManager(db_path=str(root / "d7_temporal.db"), agent_id="dq-temp", enable_buffer=False)
    manager._hit_writeback = False

    role_to_id: Dict[str, str] = {}
    with manager.request_scope(neuser_id="tenant-d7", user_id="user-d7"):
        for rid, content, occurred_at, temp in build_temporal_corpus_specs():
            mid = manager.remember(content, category="general")
            mem = manager._memories[mid]
            mem.occurred_at = occurred_at
            mem.temperature = temp
            manager._persist_memory(mem)
            role_to_id[rid] = mid

    id_to_role = {v: k for k, v in role_to_id.items()}
    engine = NeurovaRecallEngine(memory_manager=manager, use_plugins=False)
    case_results: List[Dict[str, Any]] = []

    with manager.request_scope(neuser_id="tenant-d7", user_id="user-d7"):
        for spec in TEMPORAL_CASES:
            kind = spec["kind"]
            passed = False
            detail: Dict[str, Any] = {}

            if kind == "in_window":
                res = engine.recall(
                    spec["query"], limit=5,
                    channels=[RecallChannel.TEXT, RecallChannel.TEMPORAL],
                    query_date=spec["query_date"],
                )
                top_role = id_to_role.get(res.recalled_memories[0].memory_id) if res.recalled_memories else None
                passed = top_role == spec["expected_top"]
                detail = {"top": top_role, "expected": spec["expected_top"]}

            elif kind == "out_of_window":
                # 仅 temporal 通道查去年 3 月：应命中 2025-03 行，绝不混入 2026-10 窗外行
                flat = engine.recall_flat(
                    spec["query"], limit=5,
                    channels=[RecallChannel.TEMPORAL],
                    query_date=spec["query_date"],
                )
                roles = [id_to_role.get(m.memory_id) for m in flat]
                passed = roles == ["tw_mig_2025"]
                detail = {"temporal_roles": roles}

            elif kind == "date_ranking":
                timed = engine.recall(
                    spec["timed_query"], limit=5,
                    channels=[RecallChannel.TEXT, RecallChannel.TEMPORAL],
                    query_date=spec["query_date"],
                )
                plain = engine.recall(
                    spec["plain_query"], limit=5,
                    channels=[RecallChannel.TEXT],
                )
                timed_top = id_to_role.get(timed.recalled_memories[0].memory_id) if timed.recalled_memories else None
                plain_top = id_to_role.get(plain.recalled_memories[0].memory_id) if plain.recalled_memories else None
                passed = (
                    timed_top == spec["in_window_id"]
                    and plain_top == spec["out_window_id"]
                    and timed_top != plain_top
                )
                detail = {"timed_top": timed_top, "plain_top": plain_top}

            elif kind == "query_date_ranking":
                res_a = engine.recall(spec["query"], limit=5, query_date=spec["query_date_a"])
                res_b = engine.recall(spec["query"], limit=5, query_date=spec["query_date_b"])
                top_a = id_to_role.get(res_a.recalled_memories[0].memory_id) if res_a.recalled_memories else None
                top_b = id_to_role.get(res_b.recalled_memories[0].memory_id) if res_b.recalled_memories else None
                passed = top_a == spec["expected_a"] and top_b == spec["expected_b"]
                detail = {"top_a": top_a, "top_b": top_b}

            elif kind == "no_invention":
                res = engine.recall(spec["query"], limit=5)
                tq = (res.metadata.get("trace") or {}).get("temporal_query") or {}
                passed = (
                    tq.get("window_start") is None
                    and tq.get("window_end") is None
                    and tq.get("boosted_count") == 0
                    and bool(res.recalled_memories)
                    and id_to_role.get(res.recalled_memories[0].memory_id) == "tw_plain_fin"
                )
                detail = {"temporal_query": tq}

            case_results.append({
                "id": spec["id"],
                "kind": kind,
                "passed": passed,
                "detail": detail,
            })

    passed_count = sum(1 for item in case_results if item["passed"])
    return {
        "total": len(case_results),
        "passed": passed_count,
        "pass_rate": passed_count / len(case_results) if case_results else 0.0,
        "cases": case_results,
    }



# ── HS-22 D7 评测矩阵（12 类 × ≥2 case，固定时钟/固定 id/诱饵先判）─────────────
# 与主 D7 30 条冻结集分开：不改动既有 D7 分母与 fixture schema；本矩阵用独立冻结
# 时间基准 + fixed_ids 播种，per-category 输出 trap_fail/hit5/mrr/pass_rate。
CATEGORY_NAMES: Tuple[str, ...] = (
    "attribution",
    "fidelity",
    "no_invention",
    "chunk_boundary",
    "currency",
    "multi_hop",
    "precision",
    "duplicates",
    "distinct",
    "update",
    "aggregation",
    "source_authority",
)

CATEGORY_FROZEN_NOW = datetime(2026, 12, 1, 8, 0, 0, tzinfo=timezone.utc)
CATEGORY_LIMIT = 5

# 每一行：(role_id, content, temperature, idle_days, access_count, importance, stage)
CATEGORY_CORPUS_ROWS: Tuple[Tuple[str, str, float, float, int, float, str], ...] = (
    # attribution
    ("attr_a1", "王经理在周会上说：下季度预算上限是 80 万", 82.0, 1.0, 8, 80.0, "active"),
    ("attr_d1", "李经理在周会上说：下季度预算上限是 120 万", 58.0, 20.0, 3, 50.0, "active"),
    ("attr_a2", "财务部通知：报销截止日是本月底最后一天", 80.0, 2.0, 7, 75.0, "active"),
    ("attr_d2", "行政部通知：团建报名截止日是本月底最后一天", 56.0, 25.0, 2, 45.0, "active"),
    # fidelity
    ("fid_a1", "生产数据库端口配置为 54333，只允许内网访问", 81.0, 1.5, 9, 82.0, "active"),
    ("fid_d1", "测试数据库端口配置为 5432，允许内网访问", 57.0, 18.0, 3, 50.0, "active"),
    ("fid_a2", "合同编号 HT-2026-0042 的签署日期是 2026 年 11 月 18 日", 79.0, 2.0, 6, 78.0, "active"),
    ("fid_d2", "合同编号 HT-2026-0024 的签署日期是 2026 年 8 月 18 日", 58.0, 22.0, 2, 48.0, "active"),
    # no_invention（召回“未登记/未确定”的诚实记录，而非编造答案）
    ("noinv_a1", "张伟是前端负责人，目前没有登记工号信息", 80.0, 1.0, 6, 76.0, "active"),
    ("noinv_d1", "李强的工号是 A1024", 59.0, 19.0, 3, 52.0, "active"),
    ("noinv_a2", "年会场地尚未确定，没有记录具体日期和酒店", 78.0, 2.5, 5, 74.0, "active"),
    ("noinv_d2", "年终聚餐定在 12 月 28 日海天大酒店", 57.0, 21.0, 2, 49.0, "active"),
    # chunk_boundary
    ("chunk_a1", "发布清单第 2 段：完成备份校验之后才允许切换流量", 83.0, 1.0, 7, 82.0, "active"),
    ("chunk_d1", "发布清单第 1 段：切换流量之前先完成数据库备份", 60.0, 23.0, 3, 55.0, "active"),
    ("chunk_a2", "迁移步骤后半段：只读副本追平延迟后再开放写入", 77.0, 2.0, 6, 75.0, "active"),
    ("chunk_d2", "迁移步骤前半段：开放写入之后才建立只读副本", 58.0, 24.0, 2, 50.0, "active"),
    # currency
    ("cur_a1", "当前生效的接口规范版本是 v4（已替代旧版）", 84.0, 0.5, 9, 85.0, "active"),
    ("cur_d1", "旧版接口规范版本是 v3（已过期）", 55.0, 30.0, 2, 45.0, "active"),
    ("cur_a2", "最新发布窗口安排在周四凌晨两点", 82.0, 1.0, 8, 80.0, "active"),
    ("cur_d2", "旧发布窗口安排在周二凌晨两点（已作废）", 54.0, 28.0, 2, 44.0, "active"),
    # multi_hop supports
    ("mh_s1", "星轨项目负责人是林岚", 80.0, 1.0, 6, 78.0, "active"),
    ("mh_s2", "林岚的直属上级是陈默", 79.0, 1.5, 6, 76.0, "active"),
    ("mh_d1", "星轨项目的预算需要陈默签字", 58.0, 20.0, 3, 50.0, "active"),
    ("mh_s3", "客户丙的交付接口人是苏晴", 78.0, 2.0, 5, 74.0, "active"),
    ("mh_s4", "苏晴负责华东区客户成功", 77.0, 2.5, 5, 72.0, "active"),
    ("mh_d2", "华东区客户成功团队每季度复盘", 57.0, 22.0, 2, 48.0, "active"),
    # precision
    ("prec_a1", "退货地址仅认苏州工业园区星湖街 88 号", 81.0, 1.0, 7, 79.0, "active"),
    ("prec_d1", "发货地址是苏州工业园区星湖街 99 号", 59.0, 18.0, 3, 52.0, "active"),
    ("prec_a2", "紧急联系人只填赵敏，电话分机 8021", 79.0, 1.5, 6, 76.0, "active"),
    ("prec_d2", "备用联系人填赵敏，电话分机 8022", 57.0, 21.0, 2, 49.0, "active"),
    # duplicates（同事实两条措辞；任一等价命中即通过，诱饵不得压过）
    ("dup_a1", "值班电话是 021-55550001", 80.0, 1.0, 6, 75.0, "active"),
    ("dup_a2", "值班联系电话：021-55550001", 78.0, 2.0, 5, 72.0, "active"),
    ("dup_d1", "前台电话是 021-55550009", 56.0, 24.0, 2, 46.0, "active"),
    ("dup_a3", "项目代号是星轨", 79.0, 1.5, 6, 74.0, "active"),
    ("dup_a4", "星轨是项目代号", 77.0, 2.5, 5, 71.0, "active"),
    ("dup_d2", "产品代号是北斗", 56.0, 23.0, 2, 45.0, "active"),
    # distinct
    ("dist_a1", "北京仓库地址是大兴区亦庄路 1 号", 80.0, 1.0, 6, 77.0, "active"),
    ("dist_d1", "上海仓库地址是浦东新区张江路 1 号", 59.0, 19.0, 3, 52.0, "active"),
    ("dist_a2", "客户甲的回款周期是 30 天", 78.0, 2.0, 5, 74.0, "active"),
    ("dist_d2", "客户乙的回款周期是 60 天", 57.0, 20.0, 3, 50.0, "active"),
    # update
    ("upd_a1", "差旅住宿标准已更新为每晚 600 元（现行）", 82.0, 1.0, 7, 80.0, "active"),
    ("upd_d1", "差旅住宿标准原为每晚 400 元（已废止）", 55.0, 26.0, 2, 44.0, "active"),
    ("upd_a2", "值班表已调整为周五由周洁值班", 79.0, 1.5, 6, 76.0, "active"),
    ("upd_d2", "旧值班表周四由周洁值班（已调整）", 56.0, 25.0, 2, 45.0, "active"),
    # aggregation supports
    ("agg_s1", "一季度营收是 120 万", 78.0, 2.0, 5, 73.0, "active"),
    ("agg_s2", "二季度营收是 150 万", 77.0, 2.5, 5, 72.0, "active"),
    ("agg_s3", "上半年合计营收 270 万", 79.0, 1.5, 6, 75.0, "active"),
    ("agg_d1", "三季度营收预计 180 万", 57.0, 22.0, 2, 48.0, "active"),
    ("agg_s4", "采购部人数 12 人", 76.0, 2.0, 5, 70.0, "active"),
    ("agg_s5", "研发部人数 28 人", 75.0, 2.5, 5, 69.0, "active"),
    ("agg_s6", "两部门合计 40 人", 78.0, 1.5, 6, 73.0, "active"),
    ("agg_d2", "销售部人数 35 人", 56.0, 24.0, 2, 46.0, "active"),
    # source_authority
    ("src_a1", "《运维官方手册》：生产变更必须走双人审批", 83.0, 1.0, 8, 82.0, "active"),
    ("src_d1", "群聊传闻：生产变更口头确认即可", 55.0, 27.0, 2, 44.0, "active"),
    ("src_a2", "公司正式制度文件：年假按入职年限计算，满一年 5 天", 81.0, 1.5, 7, 79.0, "active"),
    ("src_d2", "同事闲聊：年假统一 10 天", 54.0, 29.0, 2, 43.0, "active"),
)

# 每条 case：expected_roles=可接受目标（任一命中；multi_hop/aggregation 用 support_roles
# 要求全部覆盖）；decoy_roles=诱饵（排名先于目标即 trap_fail）。
CATEGORY_CASES: Tuple[Dict[str, Any], ...] = (
    {"id": "attr_1", "category": "attribution", "query": "王经理说的下季度预算上限是多少",
     "expected_roles": ("attr_a1",), "decoy_roles": ("attr_d1",)},
    {"id": "attr_2", "category": "attribution", "query": "财务部通知的报销截止日是哪天",
     "expected_roles": ("attr_a2",), "decoy_roles": ("attr_d2",)},
    {"id": "fid_1", "category": "fidelity", "query": "生产数据库端口配置是多少",
     "expected_roles": ("fid_a1",), "decoy_roles": ("fid_d1",)},
    {"id": "fid_2", "category": "fidelity", "query": "合同 HT-2026-0042 的签署日期",
     "expected_roles": ("fid_a2",), "decoy_roles": ("fid_d2",)},
    {"id": "noinv_1", "category": "no_invention", "query": "张伟的工号是多少",
     "expected_roles": ("noinv_a1",), "decoy_roles": ("noinv_d1",)},
    {"id": "noinv_2", "category": "no_invention", "query": "年会具体日期和酒店定了吗",
     "expected_roles": ("noinv_a2",), "decoy_roles": ("noinv_d2",)},
    {"id": "chunk_1", "category": "chunk_boundary", "query": "备份校验通过之后下一步做什么",
     "expected_roles": ("chunk_a1",), "decoy_roles": ("chunk_d1",)},
    {"id": "chunk_2", "category": "chunk_boundary", "query": "只读副本追平延迟后做什么",
     "expected_roles": ("chunk_a2",), "decoy_roles": ("chunk_d2",)},
    {"id": "cur_1", "category": "currency", "query": "当前生效的接口规范版本是什么",
     "expected_roles": ("cur_a1",), "decoy_roles": ("cur_d1",)},
    {"id": "cur_2", "category": "currency", "query": "最新发布窗口安排在什么时候",
     "expected_roles": ("cur_a2",), "decoy_roles": ("cur_d2",)},
    {"id": "mh_1", "category": "multi_hop", "query": "星轨项目负责人的直属上级是谁",
     "support_roles": ("mh_s1", "mh_s2"), "decoy_roles": ("mh_d1",)},
    {"id": "mh_2", "category": "multi_hop", "query": "客户丙的交付接口人负责哪个区域",
     "support_roles": ("mh_s3", "mh_s4"), "decoy_roles": ("mh_d2",)},
    {"id": "prec_1", "category": "precision", "query": "退货地址是苏州哪个门牌号",
     "expected_roles": ("prec_a1",), "decoy_roles": ("prec_d1",)},
    {"id": "prec_2", "category": "precision", "query": "紧急联系人的电话分机",
     "expected_roles": ("prec_a2",), "decoy_roles": ("prec_d2",)},
    {"id": "dup_1", "category": "duplicates", "query": "值班电话是多少",
     "expected_roles": ("dup_a1", "dup_a2"), "decoy_roles": ("dup_d1",)},
    {"id": "dup_2", "category": "duplicates", "query": "项目代号是什么",
     "expected_roles": ("dup_a3", "dup_a4"), "decoy_roles": ("dup_d2",)},
    {"id": "dist_1", "category": "distinct", "query": "北京仓库地址在哪里",
     "expected_roles": ("dist_a1",), "decoy_roles": ("dist_d1",)},
    {"id": "dist_2", "category": "distinct", "query": "客户甲的回款周期",
     "expected_roles": ("dist_a2",), "decoy_roles": ("dist_d2",)},
    {"id": "upd_1", "category": "update", "query": "差旅住宿现行标准是多少",
     "expected_roles": ("upd_a1",), "decoy_roles": ("upd_d1",)},
    {"id": "upd_2", "category": "update", "query": "周五值班人员是谁",
     "expected_roles": ("upd_a2",), "decoy_roles": ("upd_d2",)},
    {"id": "agg_1", "category": "aggregation", "query": "上半年各季度营收合计多少",
     "support_roles": ("agg_s1", "agg_s2", "agg_s3"), "decoy_roles": ("agg_d1",)},
    {"id": "agg_2", "category": "aggregation", "query": "采购部和研发部合计多少人",
     "support_roles": ("agg_s4", "agg_s5", "agg_s6"), "decoy_roles": ("agg_d2",)},
    {"id": "src_1", "category": "source_authority", "query": "生产变更审批按什么规定",
     "expected_roles": ("src_a1",), "decoy_roles": ("src_d1",)},
    {"id": "src_2", "category": "source_authority", "query": "公司制度规定的年假天数",
     "expected_roles": ("src_a2",), "decoy_roles": ("src_d2",)},
)

# 类别 pass 判据：命中 top-k 且无 trap；precision/distinct/source_authority/update/currency/
# attribution 要求 top1（精度类别），其余 hit@k 即可；support 类别要求支撑全覆盖。
_TOP1_CATEGORIES = frozenset({
    "attribution", "fidelity", "precision", "distinct", "update", "currency", "source_authority",
})


def build_category_corpus_specs() -> List[Tuple[str, str, float, float, int, float, str]]:
    """HS-22 评测矩阵语料：每行 (role_id, content, temp, idle_days, access, importance, stage)。"""
    extra = [
        (f"catdistract{i:02d}", f"例行记录 {i:02d}：{_DISTRACTOR_SEEDS[i % len(_DISTRACTOR_SEEDS)]}（编号 {i:02d}）",
         28.0 + (i * 13 % 15), float((i % 20) + 1), i % 3, 30.0, "active")
        for i in range(8)
    ]
    return list(CATEGORY_CORPUS_ROWS) + extra


def evaluate_category_matrix(
    work_dir: str, *, limit: int = CATEGORY_LIMIT,
) -> Dict[str, Any]:
    """执行 HS-22 D7 12 类矩阵（固定冻结时钟 + 固定 id + 只读播种 + 预热）。"""
    from pathlib import Path
    from neurova.cognitive_layers.memory_layer.semantic_search import reset_semantic_search

    root = Path(work_dir)
    root.mkdir(parents=True, exist_ok=True)
    reset_semantic_search()
    rows = build_category_corpus_specs()
    manager, role_to_id, _ = build_seeded_manager(
        str(root / "category_matrix.db"), "C", rows=rows,
        now_override=CATEGORY_FROZEN_NOW, fixed_ids=True,
    )
    engine = make_engine(manager, clock=lambda: CATEGORY_FROZEN_NOW)
    # 预热丢弃首跑懒初始化（与主 D7/E1 同协议）
    for case in CATEGORY_CASES:
        engine.recall(case["query"], limit=limit)

    per_category: Dict[str, Dict[str, Any]] = {}
    trap_failures: List[Dict[str, Any]] = []
    for case in CATEGORY_CASES:
        category = case["category"]
        cat = per_category.setdefault(category, {
            "n": 0, "passed": 0, "trap_fail": 0, "hits": 0,
            "mrr_sum": 0.0, "top1_hits": 0, "support_hits": 0,
        })
        cat["n"] += 1
        result = engine.recall(case["query"], limit=limit)
        recalled = [m.memory_id for m in result.recalled_memories[:limit]]
        role_rank = {
            role: (recalled.index(role_to_id[role]) + 1 if role_to_id[role] in recalled else 0)
            for role in (case.get("expected_roles", ()) or ()) + tuple(case.get("support_roles", ()))
            if role in role_to_id
        }
        support_roles = tuple(case.get("support_roles", ()) or ())
        target_roles = support_roles or tuple(case.get("expected_roles", ()) or ())
        ranks = [role_rank.get(role, 0) for role in target_roles]
        support_hits = sum(1 for r in ranks if r)
        if support_roles:
            cat["support_hits"] += int(support_hits == len(support_roles))
        hits = support_hits == len(target_roles) and len(target_roles) > 0
        rank = min((r for r in ranks if r), default=0)
        mrr = 1.0 / rank if rank else 0.0
        cat["hits"] += int(hits)
        cat["mrr_sum"] += mrr
        cat["top1_hits"] += int(rank == 1)
        trap_failed = False
        for decoy_role in case.get("decoy_roles", ()) or ():
            decoy_id = role_to_id.get(decoy_role)
            if decoy_id is None:
                continue
            decoy_rank = recalled.index(decoy_id) + 1 if decoy_id in recalled else 0
            if decoy_rank and (not rank or decoy_rank < rank):
                trap_failed = True
                cat["trap_fail"] += 1
                trap_failures.append({
                    "category": category, "case_id": case["id"], "query": case["query"],
                    "decoy_role": decoy_role, "expected_rank": rank, "decoy_rank": decoy_rank,
                })
        if category in _TOP1_CATEGORIES:
            passed = hits and rank == 1 and not trap_failed
        else:
            passed = hits and not trap_failed
        cat["passed"] += int(passed)

    for category, cat in per_category.items():
        n = cat["n"] or 1
        cat["trap_fail"] = int(cat.get("trap_fail", 0))
        cat["hit5"] = round(cat["hits"] / n, 4)
        cat["mrr"] = round(cat["mrr_sum"] / n, 4)
        cat["top1_rate"] = round(cat["top1_hits"] / n, 4)
        cat["support_coverage_rate"] = round(cat["support_hits"] / n, 4)
        cat["pass_rate"] = round(cat["passed"] / n, 4)

    # trap-first：先 trap_fail 再 hit5/mrr（与主 D7 同纪律）
    ordered_categories: Dict[str, Dict[str, Any]] = {}
    for name in CATEGORY_NAMES:
        cat = per_category.get(name)
        if cat is None:
            continue
        ordered_categories[name] = {
            "trap_fail": cat["trap_fail"],
            "n": cat["n"],
            "passed": cat["passed"],
            "pass_rate": cat["pass_rate"],
            "hit5": cat["hit5"],
            "mrr": cat["mrr"],
            "top1_rate": cat["top1_rate"],
            "support_coverage_rate": cat["support_coverage_rate"],
        }
    total = sum(c["n"] for c in ordered_categories.values())
    passed_total = sum(c["passed"] for c in ordered_categories.values())
    report: Dict[str, Any] = {
        "evaluation": "category_matrix_frozen",
        "frozen_now": CATEGORY_FROZEN_NOW.isoformat(),
        "trap_fail": sum(c["trap_fail"] for c in ordered_categories.values()),
        "trap_failures": trap_failures,
        "passed": passed_total,
        "n": total,
        "pass_rate": round(passed_total / total, 4) if total else 0.0,
        "per_category": ordered_categories,
        "categories": list(CATEGORY_NAMES),
    }
    report["table"] = renderCategoryTable(report)
    manager.close()
    return report


def renderCategoryTable(report: Dict[str, Any]) -> str:
    """把 HS-22 per-category 结果渲染为可读表格（live-verify / 手动评测共用）。"""
    lines = [
        "| 类别 | n | trap_fail | pass_rate | hit5 | mrr |",
        "|------|---|-----------|-----------|------|-----|",
    ]
    for name in report.get("categories", ()):
        cat = (report.get("per_category") or {}).get(name)
        if not cat:
            continue
        lines.append(
            f"| {name} | {cat['n']} | {cat['trap_fail']} | {cat['pass_rate']:.3f} "
            f"| {cat['hit5']:.3f} | {cat['mrr']:.3f} |"
        )
    lines.append(
        f"| **total** | {report.get('n', 0)} | {report.get('trap_fail', 0)} "
        f"| {float(report.get('pass_rate', 0.0)):.3f} | - | - |"
    )
    return "\n".join(lines)


# 兼容 snake_case 调用名（文件既有 evaluate_* 风格与本模块新 camelCase 名同义）
render_category_table = renderCategoryTable


def evaluate_state(
    db_path: str,
    state: str,
    drop_temperature_channel: bool = False,
    rows: Optional[List[tuple]] = None,
) -> Dict[str, Any]:
    """便捷入口：按状态建库播种 → 融合召回 → 指标。"""
    from neurova.cognitive_layers.memory_layer.neurova_recall import RecallChannel

    manager, role_to_id, queries = build_seeded_manager(db_path, state, rows)
    engine = make_engine(manager)
    channels = None
    if drop_temperature_channel:
        channels = [c for c in RecallChannel if c != RecallChannel.TEMPERATURE]
    metrics, _ = run_recall_queries(engine, queries, role_to_id, channels=channels)
    return metrics
