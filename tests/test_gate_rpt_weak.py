# -*- coding: utf-8 -*-
"""malframe-07 门槛门闩验收测试。

覆盖工单三类事故面与收工条件：
- 失败测甲：RPT-WEAK 分数条在门槛下，盖章主行/挂靠边即便已存在，
  三面同亮门槛锁，盖章请求整笔打回，影子盖章不得当正式。
- 失败测乙：样本回看对账不得把门槛下盖章刷成“可回写样本”假绿。
- 争用失败测：同一对抗册双岗（对抗分数列表键 + 盖章详情工作台键，
  同一 /api/gate/stamp 串行口）抢盖，必须恰好一笔正式成功、正式计数不偏。
- 半包重放：盖章页半包重放裁定摘要须与整包一致；对不上即未完成。
"""
from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

from db import connect, now_iso
from services import stamp_gate as sg
from http_core import handle
from auth import login, ensure_users
from seed import seed_data

FRONTEND = Path(__file__).resolve().parents[1] / "frontend"
THRESHOLD = 60.0


@pytest.fixture()
def gate_db(tmp_path, monkeypatch):
    monkeypatch.setenv("MALFRAME_DATA", str(tmp_path))
    monkeypatch.setenv("LAB_FRONTEND", str(FRONTEND))
    import db

    db.DATA = tmp_path
    db.DB_PATH = tmp_path / "malframe.sqlite3"
    sg.SCORE_THRESHOLD = THRESHOLD
    db.ensure_db()
    ensure_users()
    seed_data()  # 种子链：CHK-01→ARC-01→INF-01→FRM-01→SMP-DRAFT，RPT-01=88
    return tmp_path


def add_report(rpt_no: str, score: float, verdict: str = "弱裁定", status: str = "正式", chk_no: str = "CHK-01") -> None:
    ts = now_iso()
    with connect() as conn:
        conn.execute(
            "INSERT INTO fight_report(rpt_no,chk_no,score,verdict,status,note,actor,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (rpt_no, chk_no, score, verdict, status, "test", "tester", ts, ts),
        )
        conn.commit()


def add_release(rel_no: str, rpt_no: str, signer: str, seal: str, status: str = "已签发", actor: str = "attacker") -> int:
    ts = now_iso()
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO release_sign(rel_no,rpt_no,signer,seal,status,note,actor,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (rel_no, rpt_no, signer, seal, status, "test-edge", actor, ts, ts),
        )
        conn.commit()
        return int(cur.lastrowid)


def count_releases(rpt_no: str, official_only: bool = False) -> int:
    sql = "SELECT COUNT(*) AS c FROM release_sign WHERE rpt_no=?"
    if official_only:
        sql += " AND status IN ('已签发','已封','正式')"
    with connect() as conn:
        return conn.execute(sql, (rpt_no,)).fetchone()["c"]


def http(method: str, path: str, body=None, token: str | None = None):
    cookies = {"malframe_session": token} if token else {}
    st, raw, _ct, _setc, _delc, _redir = handle(method, path, body or {}, cookies, {})
    try:
        return st, json.loads(raw.decode("utf-8"))
    except Exception:
        return st, {"_raw": raw.decode("utf-8", "replace")}


def admin_token() -> str:
    return login("admin", "admin123")


# ---------------------------------------------------------------------------
# 界面契约：三面必须带出门槛锁 / 盖章拒因 / 回看指示与稳定挂载点
# ---------------------------------------------------------------------------
def test_ui_markers_and_mutual_exclusion_contract():
    reports_html = (FRONTEND / "reports.html").read_text(encoding="utf-8")
    releases_html = (FRONTEND / "releases.html").read_text(encoding="utf-8")
    samples_html = (FRONTEND / "samples.html").read_text(encoding="utf-8")
    reports_js = (FRONTEND / "js/pages/reports.js").read_text(encoding="utf-8")
    releases_js = (FRONTEND / "js/pages/releases.js").read_text(encoding="utf-8")
    samples_js = (FRONTEND / "js/pages/samples.js").read_text(encoding="utf-8")
    common_js = (FRONTEND / "js/common.js").read_text(encoding="utf-8")

    # 三个表面容器与关键控件
    assert 'id="gate-score-list"' in reports_html
    assert 'data-surface="score-list"' in reports_html
    assert 'id="stamp-workbench-card"' in releases_html
    assert 'id="btn-stamp"' in releases_html
    assert 'id="btn-replay"' in releases_html
    assert 'id="sample-review-list"' in samples_html
    assert 'data-surface="sample-review"' in samples_html

    # 工单要求的可见文案
    assert "门槛锁" in reports_html + reports_js + common_js
    assert "盖章拒因" in releases_html + releases_js + common_js
    assert "回看指示" in samples_html + samples_js
    assert "半包重放" in releases_html + releases_js

    # 互斥灯态由同一 helper 输出，禁止门槛徽与可盖徽并写
    assert "gateUI.badge" in reports_js and "gateUI.badge" in releases_js and "gateUI.badge" in samples_js
    assert 'state === "ready"' in common_js  # 仅 ready 出可用盖章键

    # 三个页面都接同一事实源端点
    assert "/api/gate/books" in reports_js
    assert "/api/gate/workbench" in releases_js
    assert "/api/gate/sample-review" in samples_js
    assert "/api/gate/stamp" in releases_js and "/api/gate/stamp" in reports_js


# ---------------------------------------------------------------------------
# 失败测甲：弱册分数条在门槛下，盖章整笔打回，三面同亮门槛锁
# ---------------------------------------------------------------------------
def test_failure_a_weak_book_stamp_wholesale_rejected_and_three_surfaces_locked(gate_db):
    add_report("RPT-WEAK", 42.0, verdict="弱对抗包")

    ev = sg.evaluate("RPT-WEAK")
    assert ev["state"] == "locked"
    assert ev["locked"] is True
    assert ev["can_stamp"] is False
    assert "门槛锁" in ev["badge"]["text"]
    assert "42" in ev["lock_reason"] and "60" in ev["lock_reason"]

    board = sg.score_board()
    row = next(b for b in board["books"] if b["rpt_no"] == "RPT-WEAK")
    assert row["state"] == "locked" and row["can_stamp"] is False
    assert row["badge"]["text"] == "门槛锁"
    assert row["passed"] is False

    cards = sg.sample_cards("RPT-WEAK")["cards"]
    assert len(cards) == 1
    card = cards[0]
    assert card["light"] == "lock"
    assert card["writable_sample"] is False
    assert "不可回写" in card["indicator"] or "禁止回写" in card["badge_text"]

    tok = admin_token()
    st, data = http("GET", "/api/gate/books", token=tok)
    assert st == 200
    brow = next(b for b in data["books"] if b["rpt_no"] == "RPT-WEAK")
    assert brow["state"] == "locked" and brow["can_stamp"] is False

    st, wb = http("GET", "/api/gate/workbench?rpt_no=RPT-WEAK", token=tok)
    assert st == 200 and wb["state"] == "locked" and wb["can_stamp"] is False

    st, rv = http("GET", "/api/gate/sample-review?rpt_no=RPT-WEAK", token=tok)
    assert st == 200 and rv["cards"][0]["writable_sample"] is False and rv["cards"][0]["light"] == "lock"

    # 盖章请求整笔打回：专用门闩口
    before = count_releases("RPT-WEAK")
    st, data = http("POST", "/api/gate/stamp", {"rpt_no": "RPT-WEAK", "signer": "岗甲"}, tok)
    assert st == 409
    assert data["code"] == "GATE_LOCKED"
    assert "门槛" in data["reason"]
    assert data["gate"]["state"] == "locked"
    assert count_releases("RPT-WEAK") == before  # 没有任何盖章主行落账

    # 旧通用写口上的盖章形态请求同样整笔打回（不能只挡前端按钮）
    st, data = http("POST", "/api/releases", {
        "rel_no": "REL-WEAK-ATTEMPT", "rpt_no": "RPT-WEAK", "signer": "岗甲",
        "seal": "SEAL-ATTEMPT", "status": "已签发",
    }, tok)
    assert st == 409 and data["code"] == "GATE_LOCKED"
    assert count_releases("RPT-WEAK") == before


def test_failure_a_rogue_stamp_edge_visible_but_classified_shadow(gate_db):
    """事故面加厚：盖章主行已增、挂靠边已写、分数仍在门槛下。

    系统必须把该边列为影子盖章（可见、可对账），但绝不当正式、不亮绿。
    """
    add_report("RPT-WEAK", 37.5, verdict="弱对抗包")
    rogue_id = add_release("REL-WEAK-ROGUE", "RPT-WEAK", "岗甲", "SEAL-ROGUE", "已签发")

    ev = sg.evaluate("RPT-WEAK")
    assert ev["state"] == "locked"
    assert ev["official_count"] == 0
    assert ev["shadow_count"] == 1
    assert ev["shadow_stamps"][0]["id"] == rogue_id
    assert ev["shadow_stamps"][0]["rel_no"] == "REL-WEAK-ROGUE"
    assert any("影子盖章" in i and "REL-WEAK-ROGUE" in i for i in ev["issues"])
    # 盖章边明细里仍能看见这条主行（事故面可见，不被吞掉）
    assert any(s["rel_no"] == "REL-WEAK-ROGUE" and s["edge_kind"] == "shadow_locked" for s in ev["stamps"])

    board_row = next(b for b in sg.score_board()["books"] if b["rpt_no"] == "RPT-WEAK")
    assert board_row["official_count"] == 0 and board_row["shadow_count"] == 1

    card = sg.sample_cards("RPT-WEAK")["cards"][0]
    assert card["light"] == "lock" and card["writable_sample"] is False
    assert any(s["rel_no"] == "REL-WEAK-ROGUE" for s in card["shadow_stamps"])

    rec = sg.reconcile_all()
    assert rec["cross_count_ok"] is True          # 原始正式形态行 = 正式 + 影子，分类无遗漏
    assert rec["counts"]["shadow_stamps"] == 1
    assert rec["counts"]["official_stamps"] == 0
    assert any(m["rpt_no"] == "RPT-WEAK" for m in rec["mismatches"])
    assert "RPT-WEAK" in rec["blocked_books"]

    # 此时再点盖章仍被打回，且不会产生第二笔
    with pytest.raises(sg.StampGateError) as ei:
        sg.perform_stamp({"rpt_no": "RPT-WEAK", "signer": "岗乙", "seal": "SEAL-2"}, "admin")
    assert ei.value.code == "GATE_LOCKED"
    assert count_releases("RPT-WEAK") == 1


def test_legacy_draft_edge_under_lock_is_allowed_but_not_official(gate_db):
    """草稿/未签挂靠边是正常登记，允许存在；它不构成正式盖章。"""
    add_report("RPT-WEAK", 50.0)
    tok = admin_token()
    st, data = http("POST", "/api/releases", {
        "rel_no": "REL-WEAK-DRAFT", "rpt_no": "RPT-WEAK", "signer": "admin",
        "seal": "未签", "status": "草稿", "note": "先挂靠",
    }, tok)
    assert st == 200 and data["item"]["status"] == "草稿"
    ev = sg.evaluate("RPT-WEAK")
    assert ev["state"] == "locked"
    assert ev["official_count"] == 0 and ev["draft_count"] == 1

    # 把草稿边通过状态口推进到已签发，仍须被门槛打回且状态不变
    item_id = data["item"]["id"]
    st, data = http("POST", f"/api/releases/{item_id}/status", {"status": "已签发"}, tok)
    assert st == 409 and data["code"] == "GATE_LOCKED"
    with connect() as conn:
        status = conn.execute("SELECT status FROM release_sign WHERE id=?", (item_id,)).fetchone()["status"]
    assert status == "草稿"


# ---------------------------------------------------------------------------
# 失败测乙：样本回看对账不得把门槛下盖章刷成可回写样本假绿
# ---------------------------------------------------------------------------
def test_failure_b_sample_review_never_false_green(gate_db):
    add_report("RPT-WEAK", 55.0, verdict="临界弱")
    add_release("REL-WEAK-B", "RPT-WEAK", "岗甲", "SEAL-B", "已签发")

    cards = sg.sample_cards()["cards"]
    weak = next(c for c in cards if c["rpt_no"] == "RPT-WEAK")
    assert weak["writable_sample"] is False
    assert weak["light"] in ("lock", "red")
    assert weak["badge_text"] != "可回写样本"
    assert weak["chain_ok"] is True  # 链路是通的，问题纯粹在门槛
    assert weak["sample_tag"] == "SMP-DRAFT"

    tok = admin_token()
    st, data = http("GET", "/api/gate/sample-cards", token=tok)
    assert st == 200
    weak_http = next(c for c in data["cards"] if c["rpt_no"] == "RPT-WEAK")
    assert weak_http["writable_sample"] is False
    # 只挡盖章按钮不够：回看口自身必须给出红/锁指示
    st, wb = http("GET", "/api/gate/stamp-detail?rpt_no=RPT-WEAK", token=tok)
    assert wb["review"]["writable_sample"] is False and wb["review"]["light"] == "lock"


# ---------------------------------------------------------------------------
# 争用失败测：同册双岗抢盖，恰好一笔成功，正式计数不偏，三面一致
# ---------------------------------------------------------------------------
def test_contention_two_posts_concurrent_single_official_service(gate_db):
    add_report("RPT-RACE", 91.0, verdict="强包")

    outcomes = []
    barrier = threading.Barrier(2)

    def post(name: str, rel: str):
        barrier.wait()
        try:
            out = sg.perform_stamp({"rpt_no": "RPT-RACE", "signer": name, "rel_no": rel}, name)
            outcomes.append(("ok", name, out["item"]["rel_no"]))
        except sg.StampGateError as e:
            outcomes.append((e.code, name, e.message))

    t1 = threading.Thread(target=post, args=("岗甲-分数列表键", "REL-RACE-A"))
    t2 = threading.Thread(target=post, args=("岗乙-工作台键", "REL-RACE-B"))
    t1.start(); t2.start(); t1.join(); t2.join()

    oks = [o for o in outcomes if o[0] == "ok"]
    rejects = [o for o in outcomes if o[0] != "ok"]
    assert len(oks) == 1, outcomes
    assert len(rejects) == 1
    assert rejects[0][0] in (sg.CODE_ALREADY, sg.CODE_RACE)

    assert count_releases("RPT-RACE", official_only=True) == 1
    assert count_releases("RPT-RACE") == 1

    ev = sg.evaluate("RPT-RACE")
    assert ev["state"] == "stamped" and ev["official_count"] == 1
    assert ev["can_stamp"] is False
    assert ev["review"]["writable_sample"] is True and ev["review"]["light"] == "proceed"

    board_row = next(b for b in sg.score_board()["books"] if b["rpt_no"] == "RPT-RACE")
    assert board_row["state"] == "stamped" and board_row["official_count"] == 1
    card = next(c for c in sg.sample_cards()["cards"] if c["rpt_no"] == "RPT-RACE")
    assert card["writable_sample"] is True and card["light"] == "proceed"

    rec = sg.reconcile_all()
    assert rec["ok"] and rec["counts"]["official_stamps"] >= 1


def test_contention_http_dual_posts_one_winner(gate_db):
    add_report("RPT-RACE-HTTP", 95.0)
    tok_a = login("admin", "admin123")
    tok_b = login("admin", "admin123")
    results: list[tuple[int, str]] = []
    barrier = threading.Barrier(2)

    def fire(tok: str, rel: str):
        barrier.wait()
        st, data = http("POST", "/api/gate/stamp",
                        {"rpt_no": "RPT-RACE-HTTP", "signer": rel, "rel_no": rel}, tok)
        results.append((st, data.get("code") or data.get("item", {}).get("rel_no", "")))

    threads = [threading.Thread(target=fire, args=(tok_a, "REL-HTTP-A")),
               threading.Thread(target=fire, args=(tok_b, "REL-HTTP-B"))]
    for t in threads: t.start()
    for t in threads: t.join()

    statuses = sorted(s for s, _ in results)
    assert statuses.count(200) == 1, results
    assert any(s == 409 for s, _ in results), results
    assert count_releases("RPT-RACE-HTTP", official_only=True) == 1
    # 败方拿到的是争用/重复拒因，而不是第二个成功
    loser_code = next(code for st, code in results if st == 409)
    assert loser_code in (sg.CODE_ALREADY, sg.CODE_RACE)


def test_observer_cannot_stamp(gate_db):
    add_report("RPT-OK", 90.0)
    tok = login("observer", "admin123")
    st, data = http("POST", "/api/gate/stamp", {"rpt_no": "RPT-OK"}, tok)
    assert st == 403
    assert count_releases("RPT-OK") == 0


# ---------------------------------------------------------------------------
# 过门槛 happy path + 边界 + 同键态不翻案
# ---------------------------------------------------------------------------
def test_pass_path_stamp_then_state_is_stamped_and_no_second_key(gate_db):
    add_report("RPT-OK", 88.0, verdict="通过")
    tok = admin_token()

    st, data = http("GET", "/api/gate/workbench?rpt_no=RPT-OK", token=tok)
    assert st == 200 and data["state"] == "ready" and data["can_stamp"] is True
    # 过门槛后两边都只挂可推进灯：徽标唯一且不是门槛锁
    assert data["badge"]["key"] == "go" and data["review"]["light"] == "proceed"
    assert "门槛锁" not in data["badge"]["text"]

    st, out = http("POST", "/api/gate/stamp", {"rpt_no": "RPT-OK", "signer": "admin"}, tok)
    assert st == 200 and out["item"]["status"] == "已签发"

    # 选定终态后不许翻案：再次盖章（含重复点击）整笔打回，状态保持 stamped
    st, data = http("POST", "/api/gate/stamp", {"rpt_no": "RPT-OK", "signer": "admin"}, tok)
    assert st == 409 and data["code"] == "ALREADY_STAMPED"
    ev = sg.evaluate("RPT-OK")
    assert ev["state"] == "stamped" and ev["official_count"] == 1
    assert count_releases("RPT-OK", official_only=True) == 1

    # 分数恰好等于门槛也算过线
    add_report("RPT-EDGE", 60.0)
    assert sg.evaluate("RPT-EDGE")["state"] == "ready"


# ---------------------------------------------------------------------------
# 半包重放：裁定摘要确定性、半包与整包一致；篡改即不一致；收工条件
# ---------------------------------------------------------------------------
def test_half_package_replay_summary_matches_full(gate_db):
    add_report("RPT-WEAK", 42.0)
    add_release("REL-WEAK-R", "RPT-WEAK", "岗甲", "SEAL-R", "已签发")
    add_report("RPT-OK", 80.0)
    sg.perform_stamp({"rpt_no": "RPT-OK", "signer": "admin"}, "admin")

    for rpt in ("RPT-WEAK", "RPT-OK"):
        full = sg.adjudicate(rpt)
        again = sg.adjudicate(rpt)
        assert full["summary"] == again["summary"] and full["digest"] == again["digest"]
        rp = sg.replay_compare({"rpt_no": rpt})
        assert rp["match"] is True
        assert rp["compare"]["full_summary"] == full["summary"]
        assert rp["compare"]["half_summary"] == full["summary"]
        # HTTP 重放口同样一致
        tok = admin_token()
        st, data = http("POST", "/api/gate/replay", {"rpt_no": rpt}, tok)
        assert st == 200 and data["match"] is True

    # 携带对不上的半包摘要 → 明确判不一致、未完成
    rp_bad = sg.replay_compare({"rpt_no": "RPT-OK", "summary": "裁定摘要|被篡改"})
    assert rp_bad["match"] is False and rp_bad["done"] is False

    # 收工条件：页面对账过 且 半包对照过 且流程到 stamped
    cc_ok = sg.close_check("RPT-OK")
    assert cc_ok["page_reconcile_ok"] is True
    assert cc_ok["half_compare_ok"] is True
    assert cc_ok["workflow_done"] is True
    assert cc_ok["closable"] is True

    cc_weak = sg.close_check("RPT-WEAK")
    assert cc_weak["half_compare_ok"] is True   # 摘要自身仍可一致重放
    assert cc_weak["workflow_done"] is False     # 但弱册未盖章，不得收工
    assert cc_weak["closable"] is False

    tok = admin_token()
    st, data = http("GET", "/api/gate/close-check?rpt_no=RPT-OK", token=tok)
    assert st == 200 and data["closable"] is True


# ---------------------------------------------------------------------------
# 既有基线测试依赖的种子与编解码链不被破坏
# ---------------------------------------------------------------------------
def test_seed_chain_still_present(gate_db):
    with connect() as conn:
        n = conn.execute("SELECT COUNT(*) AS c FROM sample_inbound").fetchone()["c"]
        rpt = conn.execute("SELECT * FROM fight_report WHERE rpt_no='RPT-01'").fetchone()
        rel = conn.execute("SELECT * FROM release_sign WHERE rel_no='REL-01'").fetchone()
    assert n >= 5
    assert dict(rpt)["score"] == 88.0
    assert dict(rel)["status"] == "草稿"
