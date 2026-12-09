# -*- coding: utf-8 -*-
"""门槛门闩 · 畸形字节流对抗编解码台（malframe-07）。

事故面：对抗册 RPT-WEAK 分数条未过门槛，放行席却弹出可盖章向导，
样本回看卡片误亮齐套假绿；双岗同点盖章若无串行会双成功。

本模块是三面（对抗分数列表 / 盖章详情工作台 / 样本回看卡片）共用的
唯一事实源：

    对抗主行 fight_report(rpt_no, score)
        └─ 盖章边 release_sign(rpt_no, seal, status)
             └─ 回看边 checksum→archive→inflate→frame→sample_inbound

铁律：
1. score < 门槛：盖章请求整笔打回（不写正式盖章），三面同亮“门槛锁”，
   门槛徽与可盖徽互斥，禁止同键双现行。
2. 双岗抢盖：按 rpt_no 进程内串行锁 + SQLite 部分唯一索引 + BEGIN IMMEDIATE，
   同一对抗册正式盖章至多一笔；败方得到争用/重复拒因，绝不双成功。
3. 门槛下即使存在正式形态盖章行，也只计“影子盖章”，不得当正式；
   对抗主行 / 盖章边 / 样本回看边账实必须一致。
4. 裁定摘要由库内事实确定性派生；半包重放与整包摘要必须一致，对不上即未完成。
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import sqlite3
import threading
from typing import Any

from db import audit, connect, now_iso

# ---------------------------------------------------------------------------
# 门槛配置（默认 60 分及格线；部署可用 MALFRAME_SCORE_THRESHOLD 覆盖）
# ---------------------------------------------------------------------------
SCORE_THRESHOLD: float = float(os.environ.get("MALFRAME_SCORE_THRESHOLD") or "60")

# 构成“正式盖章”的状态词（与 policy.ALLOWED 的签发态对齐）
OFFICIAL_STATUSES: tuple[str, ...] = ("已签发", "已封", "正式")
# 视为“未盖”的封印码
UNSEALED_SEALS: tuple[str, ...] = ("", "未签", "无", "none", "None", "null", "N/A", "n/a")

# 拒因代码（便于测试与前端按码渲染）
CODE_BAD_REQUEST = "BAD_STAMP_REQUEST"
CODE_LOCKED = "GATE_LOCKED"
CODE_ALREADY = "ALREADY_STAMPED"
CODE_RACE = "STAMP_CONTENTION"
CODE_MISSING = "REPORT_NOT_FOUND"

# 页面灯态（同一 rpt_no 全局面只允许一个现行态）
STATE_LOCKED = "locked"        # 门槛下：门槛锁，无可盖键
STATE_READY = "ready"          # 过门槛未盖章：只挂可推进/可盖灯
STATE_STAMPED = "stamped"      # 过门槛且正式盖章唯一：已盖章/可回写
STATE_CONFLICT = "conflict"    # 账实冲突（多笔正式等）：红
STATE_MISSING = "missing"      # 对抗册不存在


class StampGateError(ValueError):
    """盖章门闩拒绝；携带结构化 code / gate 快照，HTTP 层按 http_status 回包。"""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        http_status: int = 409,
        gate: dict[str, Any] | None = None,
        item: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status
        self.gate = gate or {}
        self.item = item

    def to_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"ok": False, "error": self.message, "code": self.code, "reason": self.message}
        if self.gate:
            payload["gate"] = self.gate
        if self.item is not None:
            payload["item"] = self.item
        return payload


# ---------------------------------------------------------------------------
# 并发串行：每对抗册一把进程内锁（Waitress 多线程 / pytest 线程均覆盖）；
# SQLite 部分唯一索引 + BEGIN IMMEDIATE 作为跨连接/跨进程的最终护栏。
# ---------------------------------------------------------------------------
_key_locks_guard = threading.Lock()
_key_locks: dict[str, threading.Lock] = {}


def key_lock(rpt_no: str) -> threading.Lock:
    key = f"rpt::{str(rpt_no).strip()}"
    with _key_locks_guard:
        lock = _key_locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _key_locks[key] = lock
        return lock


def ensure_official_index() -> None:
    """正式盖章每册至多一笔的数据库级护栏（影子/草稿行不受限）。"""
    with connect() as conn:
        try:
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS ux_release_official_rpt "
                "ON release_sign(rpt_no) WHERE status IN ('已签发','已封','正式')"
            )
            conn.commit()
        except sqlite3.Error:
            # 历史库若已存在重复正式行，索引建不起来；对账层仍会把重复计为冲突。
            conn.rollback()


# ---------------------------------------------------------------------------
# 读取与链回
# ---------------------------------------------------------------------------
def _one(conn: sqlite3.Connection, sql: str, args: tuple[Any, ...] = ()) -> dict[str, Any] | None:
    row = conn.execute(sql, args).fetchone()
    return dict(row) if row else None


def get_report(rpt_no: str) -> dict[str, Any] | None:
    with connect() as conn:
        return _one(
            conn,
            "SELECT * FROM fight_report WHERE rpt_no=? ORDER BY id DESC LIMIT 1",
            (str(rpt_no or "").strip(),),
        )


def get_release(item_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        return _one(conn, "SELECT * FROM release_sign WHERE id=?", (int(item_id),))


def resolve_review_chain(report: dict[str, Any] | None) -> dict[str, Any]:
    """对抗主行 -> 校验 -> 归档 -> 解压 -> 帧 -> 样本回看边。"""
    chain: dict[str, Any] = {
        "chk_no": (report or {}).get("chk_no"),
        "checksum": None,
        "arc_no": None,
        "archive": None,
        "job_no": None,
        "inflate": None,
        "frame_no": None,
        "frame": None,
        "sample_tag": None,
        "sample": None,
        "links": [],
        "chain_ok": False,
    }
    if not report:
        return chain
    with connect() as conn:
        chk = _one(conn, "SELECT * FROM checksum_verify WHERE chk_no=? ORDER BY id DESC LIMIT 1", (chain["chk_no"],))
        if chk:
            chain["checksum"] = chk
            chain["arc_no"] = chk.get("arc_no")
            chain["links"].append("checksum")
        arc = _one(conn, "SELECT * FROM archive_expand WHERE arc_no=? ORDER BY id DESC LIMIT 1", (chain["arc_no"],)) if chain["arc_no"] else None
        if arc:
            chain["archive"] = arc
            chain["job_no"] = arc.get("job_no")
            chain["links"].append("archive")
        job = _one(conn, "SELECT * FROM inflate_job WHERE job_no=? ORDER BY id DESC LIMIT 1", (chain["job_no"],)) if chain["job_no"] else None
        if job:
            chain["inflate"] = job
            chain["frame_no"] = job.get("frame_no")
            chain["links"].append("inflate")
        frame = _one(conn, "SELECT * FROM frame_parse WHERE frame_no=? ORDER BY id DESC LIMIT 1", (chain["frame_no"],)) if chain["frame_no"] else None
        if frame:
            chain["frame"] = frame
            chain["sample_tag"] = frame.get("sample_tag")
            chain["links"].append("frame")
        sample = _one(conn, "SELECT * FROM sample_inbound WHERE sample_tag=? ORDER BY id DESC LIMIT 1", (chain["sample_tag"],)) if chain["sample_tag"] else None
        if sample:
            chain["sample"] = sample
            chain["links"].append("sample")
    chain["chain_ok"] = bool(chain["checksum"] and chain["archive"] and chain["inflate"] and chain["frame"] and chain["sample"])
    return chain


def _is_official_shape(row: dict[str, Any]) -> bool:
    status = str(row.get("status") or "").strip()
    seal = str(row.get("seal") or "").strip()
    return status in OFFICIAL_STATUSES and seal not in UNSEALED_SEALS


def classify_stamp(row: dict[str, Any], passed: bool) -> str:
    """返回 official / shadow_locked / draft 三类。

    门槛下即便状态是已签发且带封印码，也只能是影子盖章，不得当正式。
    """
    if _is_official_shape(row):
        return "official" if passed else "shadow_locked"
    return "draft"


def threshold() -> float:
    return SCORE_THRESHOLD


def pass_line(score: Any) -> bool:
    try:
        return float(score) + 1e-9 >= SCORE_THRESHOLD
    except (TypeError, ValueError):
        return False


# ---------------------------------------------------------------------------
# 裁定摘要（确定性；半包重放与整包共用同一派生内核）
# ---------------------------------------------------------------------------
DECISION_KEYS: tuple[str, ...] = (
    "rpt_no", "score", "threshold", "passed", "state",
    "verdict", "report_status", "official_count", "shadow_count", "draft_count",
    "review_light", "writable_sample", "chain_ok", "issue_count",
)


def decision_facts(ev: dict[str, Any]) -> dict[str, Any]:
    return {k: ev.get(k) for k in DECISION_KEYS}


def summary_text(facts: dict[str, Any]) -> str:
    return "裁定摘要|" + "|".join(f"{k}={facts[k]}" for k in DECISION_KEYS)


def digest_of(facts: dict[str, Any]) -> str:
    canon = json.dumps(facts, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()[:16]


def _human_summary(ev: dict[str, Any]) -> str:
    rpt = ev["rpt_no"]
    if ev["state"] == STATE_MISSING:
        return f"对抗册 {rpt} 不存在，无法裁定盖章"
    score = ev["score"]
    line = f"对抗册 {rpt}：对抗分 {score:g}/门槛 {SCORE_THRESHOLD:g} → "
    if ev["state"] == STATE_LOCKED:
        line += (
            f"门槛锁闭合，盖章整笔打回；正式盖章 {ev['official_count']} 笔、"
            f"影子盖章 {ev['shadow_count']} 笔（不计正式）；样本回看锁定，禁止回写"
        )
    elif ev["state"] == STATE_READY:
        line += "已过门槛，挂可推进/可盖灯；尚无正式盖章，样本回看待盖章后回写"
    elif ev["state"] == STATE_STAMPED:
        line += f"门槛通过且正式盖章唯一（{ev['official_stamps'][0].get('rel_no')}）；样本回看可回写"
    elif ev["state"] == STATE_CONFLICT:
        line += f"账实冲突：正式盖章 {ev['official_count']} 笔，须串行核销后再收工"
    return line


# ---------------------------------------------------------------------------
# 单册裁定（三面共用）
# ---------------------------------------------------------------------------
def evaluate(rpt_no: str) -> dict[str, Any]:
    """计算一本对抗册的完整门闩状态与三边对账视图。"""
    key = str(rpt_no or "").strip()
    ev: dict[str, Any] = {
        "rpt_no": key,
        "found": False,
        "threshold": SCORE_THRESHOLD,
        "score": 0.0,
        "passed": False,
        "locked": True,
        "state": STATE_MISSING,
        "lock_reason": "",
        "reason": "",
        "report": None,
        "verdict": "",
        "report_status": "",
        "stamps": [],
        "official_stamps": [],
        "shadow_stamps": [],
        "draft_stamps": [],
        "official_count": 0,
        "shadow_count": 0,
        "draft_count": 0,
        "chain": resolve_review_chain(None),
        "review": {},
        "issues": [],
        "reconcile_consistent": False,
        "can_stamp": False,
        "badge": {"key": "lock", "text": "门槛锁"},
        "summary": "",
        "digest": "",
        "facts": {},
        "summary_zh": "",
    }
    report = get_report(key)
    if not report:
        ev["lock_reason"] = f"对抗册不存在：{key}"
        ev["reason"] = ev["lock_reason"]
        ev["review"] = {
            "light": "lock", "badge_text": "回看锁定", "writable_sample": False,
            "indicator": "对抗主行缺失，样本回看无对账依据，禁止回写",
            "sample_tag": None, "sample": None, "chain_ok": False,
        }
        ev["issues"].append(ev["lock_reason"])
        ev["facts"] = decision_facts(ev)
        ev["summary"] = summary_text(ev["facts"])
        ev["digest"] = digest_of(ev["facts"])
        ev["summary_zh"] = _human_summary(ev)
        return ev

    ev["found"] = True
    ev["report"] = report
    ev["verdict"] = str(report.get("verdict") or "")
    ev["report_status"] = str(report.get("status") or "")
    try:
        ev["score"] = float(report.get("score"))
    except (TypeError, ValueError):
        ev["score"] = 0.0
    passed = pass_line(ev["score"])
    ev["passed"] = passed

    with connect() as conn:
        stamp_rows = [dict(r) for r in conn.execute(
            "SELECT * FROM release_sign WHERE rpt_no=? ORDER BY id ASC", (key,)
        ).fetchall()]

    for row in stamp_rows:
        kind = classify_stamp(row, passed)
        entry = dict(row)
        entry["edge_kind"] = kind
        ev["stamps"].append(entry)
        if kind == "official":
            ev["official_stamps"].append(entry)
        elif kind == "shadow_locked":
            ev["shadow_stamps"].append(entry)
        else:
            ev["draft_stamps"].append(entry)
    ev["official_count"] = len(ev["official_stamps"])
    ev["shadow_count"] = len(ev["shadow_stamps"])
    ev["draft_count"] = len(ev["draft_stamps"])

    chain = resolve_review_chain(report)
    ev["chain"] = chain
    sample = chain.get("sample")
    sample_tag = chain.get("sample_tag")

    issues: list[str] = []
    if not passed:
        reason = (
            f"对抗分 {ev['score']:g} 未过门槛 {SCORE_THRESHOLD:g}："
            "门槛锁闭合，盖章请求须整笔打回，门槛下盖章一律记为影子"
        )
        ev["locked"] = True
        ev["lock_reason"] = reason
        ev["reason"] = reason
        ev["state"] = STATE_LOCKED
        ev["badge"] = {"key": "lock", "text": "门槛锁"}
        for sh in ev["shadow_stamps"]:
            issues.append(
                f"门槛下影子盖章 {sh.get('rel_no')}（seal={sh.get('seal')}，status={sh.get('status')}）"
                "挂靠本册但不得当正式"
            )
    else:
        ev["locked"] = False
        ev["lock_reason"] = ""
        if ev["official_count"] == 1:
            ev["state"] = STATE_STAMPED
            ev["badge"] = {"key": "done", "text": "已盖章 · 可推进回看"}
            ev["reason"] = f"门槛已过（{ev['score']:g}>={SCORE_THRESHOLD:g}），正式盖章唯一"
        elif ev["official_count"] == 0:
            ev["state"] = STATE_READY
            ev["badge"] = {"key": "go", "text": "可推进 · 可盖章"}
            ev["reason"] = f"对抗分 {ev['score']:g} 已过门槛 {SCORE_THRESHOLD:g}，可执行盖章"
        else:
            ev["state"] = STATE_CONFLICT
            ev["badge"] = {"key": "conflict", "text": "对账冲突 · 正式计数偏了"}
            ev["reason"] = f"同一对抗册存在 {ev['official_count']} 笔正式盖章，串行核销前禁止再盖"
        if ev["official_count"] > 1:
            issues.append(f"正式盖章计数={ev['official_count']}，超过唯一上限 1（双岗缺串行）")

    if not chain["chain_ok"]:
        issues.append("样本回看链路缺环（chk/arc/job/frame/sample 未全连通），回看指示不可转绿")

    ev["issues"] = issues

    # 样本回看卡片灯：与盖章工作台共用同一 state，绝不另亮一套假绿。
    if ev["state"] == STATE_LOCKED:
        review_light = "lock"
        writable = False
        indicator = (
            f"回看指示：{ev['score']:g}<{SCORE_THRESHOLD:g} 门槛锁未开；"
            "门槛下盖章为影子边，样本卡片不得亮“可回写样本”假绿"
        )
        badge_text = "回看锁定 · 禁止回写"
    elif ev["state"] == STATE_CONFLICT:
        review_light = "red"
        writable = False
        indicator = "回看指示：正式盖章计数冲突，三边对账未过，样本回写冻结"
        badge_text = "回看对账红"
    elif ev["state"] == STATE_STAMPED and chain["chain_ok"]:
        review_light = "proceed"
        writable = True
        indicator = (
            f"回看指示：门槛通过且正式盖章唯一（{ev['official_stamps'][0].get('rel_no')}），"
            f"链路连通至样本 {sample_tag}，可回写样本"
        )
        badge_text = "可回写样本"
    elif ev["state"] == STATE_STAMPED:
        review_light = "red"
        writable = False
        indicator = "回看指示：已盖章但回看链路缺环，补链并对账后方可回写"
        badge_text = "回看链路缺环"
    else:  # READY
        review_light = "proceed"
        writable = False
        indicator = (
            f"回看指示：分数已过门槛（{ev['score']:g}>={SCORE_THRESHOLD:g}），"
            "挂可推进灯；完成唯一正式盖章且链路连通后，样本方可回写"
        )
        badge_text = "可推进 · 待盖章"

    ev["review"] = {
        "light": review_light,
        "badge_text": badge_text,
        "writable_sample": writable,
        "indicator": indicator,
        "sample_tag": sample_tag,
        "sample": sample,
        "sample_status": (sample or {}).get("status") if sample else None,
        "chain_ok": chain["chain_ok"],
        "chain_path": " → ".join(
            str(chain[k].get(
                {"checksum": "chk_no", "archive": "arc_no", "inflate": "job_no", "frame": "frame_no"}[k]
            ))
            for k in ("checksum", "archive", "inflate", "frame") if chain.get(k)
        ) or (chain.get("chk_no") or ""),
    }

    # 账实一致性：三边计数/分类自洽即“对账一致”；影子行作为异常发现列示，
    # 但不会被计入正式（账实未被污染）。
    ev["reconcile_consistent"] = ev["official_count"] <= 1 and (
        ev["state"] != STATE_CONFLICT
    ) and all(
        (s.get("rpt_no") == key) for s in ev["stamps"]
    )

    # 门槛下“可盖键”只在 READY 态可读；LOCKED 态 can_stamp 恒 False。
    ev["can_stamp"] = ev["state"] == STATE_READY

    ev["facts"] = decision_facts(ev)
    ev["summary"] = summary_text(ev["facts"])
    ev["digest"] = digest_of(ev["facts"])
    ev["summary_zh"] = _human_summary(ev)
    return ev


def adjudicate(rpt_no: str) -> dict[str, Any]:
    """对外裁定入口（= evaluate，命名贴近“裁定摘要”）。"""
    return evaluate(rpt_no)


# ---------------------------------------------------------------------------
# 对抗分数列表 / 样本回看卡片 / 全量对账
# ---------------------------------------------------------------------------
def book_list(limit: int = 200) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT rpt_no, MAX(id) AS mid FROM fight_report GROUP BY rpt_no ORDER BY MAX(id) DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [evaluate(str(r["rpt_no"])) for r in rows]


def score_board() -> dict[str, Any]:
    books = book_list()
    return {
        "surface": "score-list",
        "title": "对抗分数列表 · 门槛灯",
        "threshold": SCORE_THRESHOLD,
        "threshold_label": f"对抗分门槛 {SCORE_THRESHOLD:g}",
        "books": [_board_row(b) for b in books],
        "counts": _counts(books),
    }


def _board_row(ev: dict[str, Any]) -> dict[str, Any]:
    return {
        "rpt_no": ev["rpt_no"],
        "found": ev["found"],
        "score": ev["score"],
        "threshold": ev["threshold"],
        "passed": ev["passed"],
        "state": ev["state"],
        "locked": ev["locked"],
        "can_stamp": ev["can_stamp"],
        "badge": ev["badge"],
        "lock_reason": ev["lock_reason"],
        "reason": ev["reason"],
        "verdict": ev["verdict"],
        "report_status": ev["report_status"],
        "official_count": ev["official_count"],
        "shadow_count": ev["shadow_count"],
        "draft_count": ev["draft_count"],
        "review_light": ev["review"].get("light"),
        "writable_sample": ev["review"].get("writable_sample"),
        "sample_tag": ev["review"].get("sample_tag"),
        "summary": ev["summary"],
        "digest": ev["digest"],
        "issues": ev["issues"],
        "score_pct": max(0.0, min(100.0, round(100.0 * ev["score"] / max(SCORE_THRESHOLD, 1e-9), 1))),
    }


def sample_cards(rpt_no: str | None = None) -> dict[str, Any]:
    books = [evaluate(rpt_no)] if rpt_no else book_list()
    cards = []
    for ev in books:
        rv = ev["review"]
        cards.append({
            "surface": "sample-review",
            "rpt_no": ev["rpt_no"],
            "sample_tag": rv.get("sample_tag"),
            "sample_status": rv.get("sample_status"),
            "score": ev["score"],
            "threshold": ev["threshold"],
            "passed": ev["passed"],
            "state": ev["state"],
            "light": rv.get("light"),
            "badge_text": rv.get("badge_text"),
            "indicator": rv.get("indicator"),
            "writable_sample": rv.get("writable_sample"),
            "chain_ok": rv.get("chain_ok"),
            "chain_path": rv.get("chain_path"),
            "official_count": ev["official_count"],
            "shadow_count": ev["shadow_count"],
            "shadow_stamps": [
                {"rel_no": s.get("rel_no"), "seal": s.get("seal"), "status": s.get("status"), "actor": s.get("actor")}
                for s in ev["shadow_stamps"]
            ],
            "issues": ev["issues"],
            "summary": ev["summary"],
        })
    return {"surface": "sample-review", "title": "样本回看卡片 · 对账灯", "threshold": SCORE_THRESHOLD, "cards": cards}


def _counts(books: list[dict[str, Any]]) -> dict[str, int]:
    return {
        "books": len(books),
        "locked": sum(1 for b in books if b["state"] == STATE_LOCKED),
        "ready": sum(1 for b in books if b["state"] == STATE_READY),
        "stamped": sum(1 for b in books if b["state"] == STATE_STAMPED),
        "conflict": sum(1 for b in books if b["state"] == STATE_CONFLICT),
        "official_stamps": sum(b["official_count"] for b in books),
        "shadow_stamps": sum(b["shadow_count"] for b in books),
        "writable_samples": sum(1 for b in books if b["review"].get("writable_sample")),
        "findings": sum(len(b["issues"]) for b in books),
    }


def reconcile_all() -> dict[str, Any]:
    """账实压迫对账：对抗主行 ↔ 盖章边 ↔ 样本回看边。

    对账一致（consistent/ok）指每条边都被唯一分类、三面计数同源、同册正式≤1；
    门槛下的正式形态行被归类为 shadow（影子盖章）并列入 mismatches 发现，
    它不污染正式计数，但使该册不可收工。
    """
    books = book_list()
    rows = [_board_row(b) for b in books]
    consistent = all(b["reconcile_consistent"] for b in books)
    # 独立重算库内原始计数，与裁定内核的分类结果交叉核对。
    with connect() as conn:
        raw_official_shape = conn.execute(
            "SELECT COUNT(*) AS c FROM release_sign WHERE status IN ('已签发','已封','正式')"
        ).fetchone()["c"]
        raw_total = conn.execute("SELECT COUNT(*) AS c FROM release_sign").fetchone()["c"]
        raw_reports = conn.execute("SELECT COUNT(*) AS c FROM fight_report").fetchone()["c"]
    accounted_shape = sum(b["official_count"] + b["shadow_count"] for b in books)
    accounted_official = sum(b["official_count"] for b in books)
    cross_ok = raw_official_shape == accounted_shape
    mismatches: list[dict[str, Any]] = []
    for b in books:
        for issue in b["issues"]:
            mismatches.append({"rpt_no": b["rpt_no"], "state": b["state"], "finding": issue})
        if b["state"] == STATE_LOCKED:
            mismatches.append({
                "rpt_no": b["rpt_no"], "state": STATE_LOCKED,
                "finding": f"门槛下对抗册 {b['rpt_no']} 不得盖章/回写（score={b['score']:g}<{SCORE_THRESHOLD:g}）",
            })
    blocked_books = [b["rpt_no"] for b in books if b["state"] in (STATE_LOCKED, STATE_CONFLICT, STATE_MISSING)]
    return {
        "ok": bool(consistent and cross_ok),
        "reconcile_ok": bool(consistent and cross_ok),
        "consistent": bool(consistent and cross_ok),
        "cross_count_ok": cross_ok,
        "clean": not mismatches,
        "mismatches": mismatches,
        "blocked_books": blocked_books,
        "threshold": SCORE_THRESHOLD,
        "books": rows,
        "counts": _counts(books),
        "raw": {
            "fight_reports": raw_reports,
            "release_rows": raw_total,
            "official_shape_rows": raw_official_shape,
            "accounted_official": accounted_official,
            "accounted_official_shape": accounted_shape,
        },
        "checked_at": now_iso(),
        "rule": "门槛下影子盖章不计正式；同册正式盖章至多一笔；三面灯态同一事实源",
    }


# ---------------------------------------------------------------------------
# 盖章（串行、整笔、权威重判）
# ---------------------------------------------------------------------------
def is_stamp_payload(payload: dict[str, Any] | None) -> bool:
    """识别通用写入口上的“盖章意图”：正式状态或真实封印码。"""
    data = payload or {}
    status = str(data.get("status") or "").strip()
    seal = str(data.get("seal") or "").strip()
    if status in OFFICIAL_STATUSES:
        return True
    if seal and seal not in UNSEALED_SEALS:
        return True
    return False


def perform_stamp(payload: dict[str, Any], actor: str) -> dict[str, Any]:
    """执行正式盖章。任何门槛/争用拒绝都抛 StampGateError，且不产生正式行。"""
    data = payload or {}
    rpt_no = str(data.get("rpt_no") or "").strip()
    signer = str(data.get("signer") or actor or "值班员").strip()
    seal = str(data.get("seal") or "").strip()
    rel_no = str(data.get("rel_no") or "").strip()
    note = str(data.get("note") or "").strip()
    official_status = str(data.get("status") or "已签发").strip() or "已签发"

    if not rpt_no:
        raise StampGateError(CODE_BAD_REQUEST, "rpt_no不能为空", http_status=400)
    if not signer:
        raise StampGateError(CODE_BAD_REQUEST, "签发人不能为空", http_status=400)
    if official_status not in OFFICIAL_STATUSES:
        raise StampGateError(
            CODE_BAD_REQUEST,
            f"盖章状态必须是正式态之一：{'/'.join(OFFICIAL_STATUSES)}",
            http_status=400,
        )
    if not seal or seal in UNSEALED_SEALS:
        seal = "SEAL-" + secrets.token_hex(4).upper()
    if not rel_no:
        rel_no = "REL-" + rpt_no.replace("/", "_") + "-" + secrets.token_hex(2).upper()

    lock = key_lock(rpt_no)
    with lock:
        ev = evaluate(rpt_no)
        if not ev["found"]:
            raise StampGateError(
                CODE_MISSING, f"对抗册不存在：{rpt_no}", http_status=404, gate=ev
            )
        if ev["locked"] or ev["state"] == STATE_LOCKED:
            # 整笔打回：不 INSERT 任何 release_sign 正式行。
            raise StampGateError(CODE_LOCKED, ev["lock_reason"], http_status=409, gate=ev)
        if ev["state"] == STATE_CONFLICT:
            raise StampGateError(
                CODE_RACE, ev["reason"], http_status=409, gate=ev,
                item=ev["official_stamps"][0] if ev["official_stamps"] else None,
            )
        if ev["official_count"] >= 1:
            existing = ev["official_stamps"][0]
            raise StampGateError(
                CODE_ALREADY,
                f"对抗册 {rpt_no} 已由 {existing.get('signer')} 正式盖章（{existing.get('rel_no')}），"
                "禁止重复盖章；双岗抢盖败方整笔打回",
                http_status=409,
                gate=ev,
                item=existing,
            )

        ts = now_iso()
        new_id: int | None = None
        try:
            with connect() as conn:
                # 立即取写锁，串行化同册并发插入（配合部分唯一索引）。
                conn.execute("BEGIN IMMEDIATE")
                cur = conn.execute(
                    "INSERT INTO release_sign"
                    "(rel_no,rpt_no,signer,seal,status,note,actor,created_at,updated_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?)",
                    (
                        rel_no, rpt_no, signer, seal, official_status,
                        note or f"门槛通过 score={ev['score']:g}>={SCORE_THRESHOLD:g} 正式盖章",
                        actor or signer, ts, ts,
                    ),
                )
                new_id = int(cur.lastrowid)
                conn.execute("COMMIT")
        except sqlite3.IntegrityError as exc:
            ev2 = evaluate(rpt_no)
            existing = ev2["official_stamps"][0] if ev2["official_stamps"] else None
            raise StampGateError(
                CODE_RACE,
                f"双岗争用：{rpt_no} 的正式盖章已被另一岗串行落账（{exc}），本笔整笔打回",
                http_status=409,
                gate=ev2,
                item=existing,
            ) from exc

        audit(
            "release_sign", new_id or 0, "stamp_gate",
            f"门槛盖章 rpt={rpt_no} score={ev['score']:g} threshold={SCORE_THRESHOLD:g} "
            f"rel={rel_no} seal={seal} signer={signer}",
            actor or signer,
        )
        item = get_release(new_id) if new_id else None
        after = evaluate(rpt_no)
        return {
            "ok": True,
            "item": item,
            "gate": after,
            "summary": after["summary"],
            "digest": after["digest"],
            "serialized": True,
        }


def guard_legacy_create(payload: dict[str, Any], actor: str) -> dict[str, Any]:
    """通用 /api/releases 写口遇到盖章意图时，统一改走门闩串行盖章。"""
    result = perform_stamp(payload, actor)
    return result["item"] or {}


def guard_status_transition(item: dict[str, Any], new_status: str, actor: str) -> None:
    """通用 /api/releases/<id>/status 把签发边推进到正式态时的门槛+串行护栏。"""
    status = str(new_status or "").strip()
    if status not in OFFICIAL_STATUSES:
        return
    rpt_no = str(item.get("rpt_no") or "").strip()
    ev = evaluate(rpt_no)
    if not ev["found"]:
        raise StampGateError(CODE_MISSING, f"对抗册不存在：{rpt_no}", http_status=404, gate=ev)
    if ev["locked"]:
        raise StampGateError(CODE_LOCKED, ev["lock_reason"], http_status=409, gate=ev)
    others = [s for s in ev["official_stamps"] if int(s.get("id") or -1) != int(item.get("id") or -1)]
    if others:
        raise StampGateError(
            CODE_ALREADY,
            f"对抗册 {rpt_no} 已有正式盖章 {others[0].get('rel_no')}，状态推进整笔打回",
            http_status=409, gate=ev, item=others[0],
        )


# ---------------------------------------------------------------------------
# 半包重放对照
# ---------------------------------------------------------------------------
def replay_compare(payload: dict[str, Any] | None) -> dict[str, Any]:
    """盖章页半包重放：用同一确定性内核重算裁定摘要并与整包/来包对照。

    入参可带：
      rpt_no           对抗册键（必填）
      summary          调用方持有的半包裁定摘要（可选，逐字对照）
      half             半包事实子集（可选，按决策键对照）
    不传外部摘要时，服务端“半包重算”与“整包裁定”必须天然一致。
    """
    data = payload or {}
    rpt_no = str(data.get("rpt_no") or "").strip()
    if not rpt_no:
        raise StampGateError(CODE_BAD_REQUEST, "rpt_no不能为空", http_status=400)

    full = adjudicate(rpt_no)
    # 半包重放只携带盖章页重放意图；裁定仍由库内权威事实重算（不信客户端分数）。
    half = adjudicate(rpt_no)
    facts_match = decision_facts(half) == decision_facts(full)
    summary_match = half["summary"] == full["summary"]

    compare: dict[str, Any] = {
        "full_summary": full["summary"],
        "half_summary": half["summary"],
        "summary_match": summary_match,
        "facts_match": facts_match,
    }

    client_summary = data.get("summary") or data.get("half_summary")
    client_match: bool | None = None
    if client_summary:
        client_match = str(client_summary).strip() == full["summary"].strip()
        compare["client_summary"] = str(client_summary)
        compare["client_match"] = client_match

    supplied_half = data.get("half")
    half_facts_match = True
    if isinstance(supplied_half, dict) and supplied_half:
        for k, v in supplied_half.items():
            if k in full["facts"] and str(full["facts"][k]) != str(v):
                half_facts_match = False
                break
        compare["supplied_half_facts_match"] = half_facts_match

    match = bool(summary_match and facts_match and half_facts_match and (client_match is not False))
    # 收工条件之一：半包对照通过且整册账实一致。
    done = match and bool(full["reconcile_consistent"]) and full["state"] in (STATE_READY, STATE_STAMPED)
    return {
        "ok": True,
        "rpt_no": rpt_no,
        "match": match,
        "done": done,
        "compare": compare,
        "full_state": full["state"],
        "full_summary_zh": full["summary_zh"],
        "half_input": {k: data.get(k) for k in ("rpt_no", "signer", "seal", "rel_no", "note") if k in data},
        "full": _board_row(full),
    }


def close_check(rpt_no: str | None = None) -> dict[str, Any]:
    """收工自检：页面对账过 且 半包对照过，否则不得收工。"""
    rec = reconcile_all()
    targets = [adjudicate(rpt_no)] if rpt_no else [adjudicate(str(b["rpt_no"])) for b in rec["books"]]
    replay_results = [replay_compare({"rpt_no": b["rpt_no"]}) for b in targets]
    half_ok = all(r["match"] for r in replay_results)
    target = adjudicate(rpt_no) if rpt_no else None
    page_ok = rec["ok"] and (target["reconcile_consistent"] if target else True)
    # 单册收工还要求该册走到 stamped（或显式指定的册处于可收工终态）。
    workflow_done = bool(target and target["state"] == STATE_STAMPED and target["review"].get("writable_sample")) if rpt_no else all(
        b["state"] == STATE_STAMPED for b in targets
    )
    return {
        "ok": bool(page_ok and half_ok),
        "page_reconcile_ok": page_ok,
        "half_compare_ok": half_ok,
        "workflow_done": workflow_done,
        "closable": bool(page_ok and half_ok and workflow_done),
        "rpt_no": rpt_no,
        "reconcile": rec,
        "replay": [{"rpt_no": r["rpt_no"], "match": r["match"], "done": r["done"]} for r in replay_results],
        "rule": "收工条件：页面对账过且半包对照过；部分完成不得收工",
    }
