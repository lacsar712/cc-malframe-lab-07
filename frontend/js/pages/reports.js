/* 畸形字节流台 · 对抗报告（含对抗分数列表 · 门槛灯三面之一） */
(function () {
  const api = "/api/reports";
  const title = "对抗报告";
  const boardEl = () => document.getElementById("gate-score-list");

  async function refresh() {
    const rows = await MF.get(api);
    MF.renderTable(document.getElementById("data-table"), rows.items || [], ["id", "status", "rpt_no"]);
    const sum = await MF.get(api + "/summary");
    document.getElementById("summary-box").textContent = JSON.stringify(sum, null, 2);
    await refreshBoard();
  }

  function badgeLight(state) {
    return { locked: "lock", ready: "proceed", stamped: "done", conflict: "red", missing: "lock" }[state] || "lock";
  }

  function rowHtml(b) {
    const state = b.state || "missing";
    const badge = MF.gateUI.badge(state, b.badge && b.badge.text);
    const bar = MF.gateUI.scoreBar(b.score, b.threshold, state);
    let refusal = "";
    if (state === "locked") {
      refusal = '<div class="gate-reason" data-role="refusal"><span class="refusal-tag">盖章拒因</span><span data-role="refusal-text">' +
        MF.esc(b.lock_reason || b.reason || "对抗分未过门槛，盖章整笔打回") + "</span></div>";
    } else if (state === "conflict") {
      refusal = '<div class="gate-reason" data-role="refusal"><span class="refusal-tag">对账异常</span><span>' +
        MF.esc(b.reason || "正式盖章计数冲突") + "</span></div>";
    }
    const edges =
      '<div class="gate-edges">' +
      '<span class="edge-tag official" data-edge="official">正式盖章 ' + b.official_count + "</span>" +
      '<span class="edge-tag shadow" data-edge="shadow">影子盖章 ' + b.shadow_count + "</span>" +
      '<span class="edge-tag draft" data-edge="draft">草稿边 ' + b.draft_count + "</span>" +
      '<span class="edge-tag" data-edge="review">回看灯 ' + MF.esc(b.review_light || "-") +
      (b.writable_sample ? " · 可回写" : " · 不可回写") + "</span>" +
      "</div>";
    const actions =
      '<div class="gate-actions">' +
      MF.gateUI.stampKey(b.rpt_no, state) +
      '<a class="btn-link" href="/releases.html?rpt=' + encodeURIComponent(b.rpt_no) + '">盖章详情工作台 →</a>' +
      '<a class="btn-link" href="/samples.html?rpt=' + encodeURIComponent(b.rpt_no) + '">样本回看卡片 →</a>' +
      "</div>";
    return (
      '<div class="gate-row" data-rpt="' + MF.esc(b.rpt_no) + '" data-gate-state="' + state +
      '" data-light="' + badgeLight(state) + '" data-threshold-passed="' + (b.passed ? "true" : "false") +
      '" data-stampable="' + (b.can_stamp ? "true" : "false") + '">' +
      '<div class="gate-row-main">' +
      '<span class="gate-key">' + MF.esc(b.rpt_no) + "</span>" +
      '<span class="gate-score">对抗分 <b data-role="score">' + (b.score ?? 0) + "</b> / 门槛 " +
      MF.esc(b.threshold) + " · " + MF.esc(b.verdict || "") + "</span>" +
      bar + badge +
      "</div>" + refusal + edges + actions +
      '<div class="muted" data-role="summary" style="font-size:.78rem">裁定摘要：' + MF.esc(b.summary || "") + "</div>" +
      "</div>"
    );
  }

  async function refreshBoard() {
    const el = boardEl();
    if (!el) return;
    try {
      const data = await MF.get("/api/gate/books");
      const policy = document.getElementById("gate-policy");
      if (policy) {
        const c = data.counts || {};
        policy.textContent = "门槛 " + data.threshold + " 分 · 对抗册 " + c.books +
          " · 门槛锁 " + c.locked + " · 可盖 " + c.ready + " · 已盖章 " + c.stamped + " · 冲突 " + c.conflict;
      }
      if (!data.books || !data.books.length) {
        el.innerHTML = '<p class="muted">暂无对抗册；先在下方写入对抗报告（含 score）。</p>';
        return;
      }
      // 灯态由服务端单一事实源渲染；门槛徽与可盖徽互斥。
      el.innerHTML = data.books.map(rowHtml).join("");
    } catch (ex) {
      el.innerHTML = '<div class="gate-reason"><span class="refusal-tag">门闩读取失败</span><span>' +
        MF.esc(ex.message || String(ex)) + "</span></div>";
    }
  }

  function bindBoardStamps() {
    const el = boardEl();
    if (!el || el.dataset.stampBound) return;
    el.dataset.stampBound = "1";
    el.addEventListener("click", async (e) => {
      const btn = e.target.closest("[data-gate-stamp]");
      if (!btn || btn.disabled) return;
      const rpt = btn.getAttribute("data-gate-stamp");
      btn.disabled = true;
      const old = btn.textContent;
      btn.textContent = "盖章串行中…";
      try {
        const out = await MF.post("/api/gate/stamp", { rpt_no: rpt });
        MF.flash("盖章成功：" + ((out.item && out.item.rel_no) || rpt) + "｜" + (out.summary || ""), false);
      } catch (ex) {
        MF.flash(ex, true);
      } finally {
        await refreshBoard();
      }
    });
  }

  function bind() {
    MF.wireChrome();
    bindBoardStamps();
    document.getElementById("btn-refresh").onclick = () => refresh().catch((e) => MF.flash(e, true));
    const gb = document.getElementById("btn-gate-refresh");
    if (gb) gb.onclick = () => refreshBoard().catch((e) => MF.flash(e, true));
    document.getElementById("action-form").onsubmit = async (e) => {
      e.preventDefault();
      try {
        const fd = new FormData(e.target);
        const body = {};
        fd.forEach((v, k) => { body[k] = v; });
        await MF.post(api, body);
        MF.flash(title + "已写入；门槛灯已重算", false);
        e.target.reset();
        await refresh();
      } catch (ex) { MF.flash(ex, true); }
    };
    document.getElementById("btn-cross").onclick = async () => {
      try {
        const ref = document.getElementById("cross-ref").value.trim();
        const out = await MF.get("/api/gate/snapshot?ref=" + encodeURIComponent(ref));
        document.getElementById("cross-out").textContent = JSON.stringify(out, null, 2);
        MF.renderReadiness(document.getElementById("readiness-box"), out.readiness);
      } catch (ex) { MF.flash(ex, true); }
    };
  }

  function start() {
    bind();
    setTimeout(async () => {
      try { await MF.boot(title); await refresh(); }
      catch (e) { MF.flash(e, true); }
    }, 50);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
