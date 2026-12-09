/* 畸形字节流台 · 放行签发（含盖章详情工作台 · 门槛灯三面之一） */
(function () {
  const api = "/api/releases";
  const title = "放行签发";

  function queryRpt() {
    try {
      const u = new URL(location.href);
      return (u.searchParams.get("rpt") || u.searchParams.get("rpt_no") || "").trim();
    } catch (_) { return ""; }
  }

  async function refreshLegacy() {
    const rows = await MF.get(api);
    MF.renderTable(document.getElementById("data-table"), rows.items || [], ["id", "status", "rel_no", "rpt_no", "seal"]);
    const sum = await MF.get(api + "/summary");
    document.getElementById("summary-box").textContent = JSON.stringify(sum, null, 2);
  }

  function renderWorkbench(ev) {
    const state = ev.state || "missing";
    const badges = document.getElementById("wb-badges");
    if (badges) badges.innerHTML = MF.gateUI.badge(state, ev.badge && ev.badge.text);

    const bar = document.getElementById("wb-scorebar");
    if (bar) bar.innerHTML = MF.gateUI.scoreBar(ev.score, ev.threshold, state);

    const refusal = document.getElementById("wb-refusal");
    if (refusal) {
      const html = MF.gateUI.refusalBox(ev);
      refusal.innerHTML = html || "";
      refusal.style.display = html ? "flex" : "none";
    }

    const sum = document.getElementById("wb-summary");
    if (sum) {
      sum.textContent = (ev.summary_zh || "") + "\n" + (ev.summary || "") + "\n裁定摘要指纹=" + (ev.digest || "");
    }

    const rows = document.getElementById("wb-stamp-rows");
    if (rows) {
      if (!ev.stamps || !ev.stamps.length) {
        rows.innerHTML = '<p class="muted" style="font-size:.84rem">该对抗册尚无盖章边（release_sign）。</p>';
      } else {
        rows.innerHTML = ev.stamps.map((s) => {
          const kindCls = s.edge_kind === "official" ? "official" : s.edge_kind === "shadow_locked" ? "shadow" : "draft";
          const kindText = s.edge_kind === "official" ? "正式盖章" : s.edge_kind === "shadow_locked" ? "影子盖章(门槛下·不计正式)" : "草稿/挂靠边";
          return '<div class="wb-row" data-rel="' + MF.esc(s.rel_no) + '" data-edge-kind="' + kindCls + '">' +
            '<span class="edge-tag ' + kindCls + '">' + kindText + "</span>" +
            "<b>" + MF.esc(s.rel_no) + "</b> · 报告 " + MF.esc(s.rpt_no) +
            " · 签发人 " + MF.esc(s.signer) + " · 封印 " + MF.esc(s.seal) +
            " · 状态 " + MF.esc(s.status) + " · " + MF.esc(s.updated_at || s.created_at || "") +
            "</div>";
        }).join("");
      }
    }

    // 盖章键状态机：仅 ready 态可点；locked 态页面上根本不存在可用盖章键。
    const btn = document.getElementById("btn-stamp");
    const form = document.getElementById("stamp-form");
    if (form) form.setAttribute("data-gate-state", state);
    if (btn) {
      const writable = MF.currentUser && MF.currentUser.role === "dispatcher";
      btn.disabled = !(state === "ready" && writable);
      btn.textContent = state === "ready"
        ? (writable ? "执行盖章（串行落账）" : "只读账号不可盖章")
        : state === "stamped" ? "已盖章 · 禁止重复盖章"
        : state === "conflict" ? "对账冲突 · 暂停盖章"
        : "门槛锁闭合 · 盖章整笔打回";
    }

    const cc = document.getElementById("close-check-line");
    if (cc) {
      cc.innerHTML = "收工自检：加载中…";
      MF.get("/api/gate/close-check?rpt_no=" + encodeURIComponent(ev.rpt_no))
        .then((c) => {
          cc.innerHTML =
            '页面对账 <span class="' + (c.page_reconcile_ok ? "cc-ok" : "cc-bad") + '">' +
            (c.page_reconcile_ok ? "通过" : "不通过") + "</span> ｜ " +
            '半包对照 <span class="' + (c.half_compare_ok ? "cc-ok" : "cc-bad") + '">' +
            (c.half_compare_ok ? "一致" : "不一致") + "</span> ｜ " +
            '流程终态 <span class="' + (c.workflow_done ? "cc-ok" : "cc-bad") + '">' +
            (c.workflow_done ? "已完成" : "未完成（部分完成不得收工）") + "</span> ｜ " +
            '可收工 <span class="' + (c.closable ? "cc-ok" : "cc-bad") + '">' + (c.closable ? "是" : "否") + "</span>";
        })
        .catch((e) => { cc.textContent = "收工自检读取失败：" + (e.message || e); });
    }
    return ev;
  }

  async function loadWorkbench() {
    const keyEl = document.getElementById("stamp-rpt-key");
    const rpt = (keyEl && keyEl.value.trim()) || queryRpt();
    if (!rpt) { MF.flash("请先填写对抗册键 rpt_no", true); return null; }
    if (keyEl) keyEl.value = rpt;
    const out = document.getElementById("wb-json");
    try {
      const ev = await MF.get("/api/gate/workbench?rpt_no=" + encodeURIComponent(rpt));
      if (out) out.textContent = JSON.stringify(ev, null, 2);
      return renderWorkbench(ev);
    } catch (ex) {
      MF.flash(ex, true);
      const refusal = document.getElementById("wb-refusal");
      if (refusal) {
        refusal.style.display = "flex";
        refusal.innerHTML = '<span class="refusal-tag">门闩读取失败</span><span>' + MF.esc(ex.message || String(ex)) + "</span>";
      }
      return null;
    }
  }

  async function loadReconcile() {
    const box = document.getElementById("reconcile-box");
    if (!box) return;
    try {
      const rec = await MF.get("/api/gate/reconcile");
      const c = rec.counts || {};
      const pills =
        '<span class="kv-pill ' + (rec.ok ? "good" : "bad") + '">页面对账 ' + (rec.ok ? "一致" : "不一致") + "</span>" +
        '<span class="kv-pill">对抗册 ' + c.books + "</span>" +
        '<span class="kv-pill bad">门槛锁 ' + c.locked + "</span>" +
        '<span class="kv-pill warn">可盖 ' + c.ready + "</span>" +
        '<span class="kv-pill good">正式盖章 ' + c.stamped + "册/" + c.official_stamps + "笔</span>" +
        '<span class="kv-pill bad">影子盖章 ' + c.shadow_stamps + "笔</span>" +
        '<span class="kv-pill good">可回写样本 ' + c.writable_samples + "</span>";
      const mism = (rec.mismatches || []).slice(0, 20).map((m) =>
        "<li><b>" + MF.esc(m.rpt_no) + "</b> [" + MF.esc(m.state) + "] " + MF.esc(m.finding) + "</li>").join("");
      box.innerHTML =
        '<div class="reconcile-kv">' + pills + "</div>" +
        '<p class="muted" style="font-size:.82rem">' + MF.esc(rec.rule || "") +
        "（库内正式形态行 " + (rec.raw && rec.raw.official_shape_rows) +
        " = 正式 " + (rec.raw && rec.raw.accounted_official) + " + 影子 " + c.shadow_stamps + "）</p>" +
        (mism ? '<ul class="review-shadow-list">' + mism + "</ul>" : '<p class="replay-ok">无账实差异。</p>');
    } catch (ex) {
      box.innerHTML = '<div class="gate-reason"><span class="refusal-tag">对账读取失败</span><span>' + MF.esc(ex.message) + "</span></div>";
    }
  }

  async function runReplay() {
    const rpt = (document.getElementById("stamp-rpt-key").value || "").trim();
    const res = document.getElementById("replay-result");
    const out = document.getElementById("replay-out");
    if (!rpt) { MF.flash("请先填写对抗册键", true); return; }
    res.textContent = "半包重放对照中…";
    res.className = "muted";
    try {
      const rp = await MF.post("/api/gate/replay", { rpt_no: rpt });
      if (out) out.textContent = JSON.stringify(rp.compare, null, 2) + "\n\n整包裁定：\n" + (rp.full_summary_zh || "");
      if (rp.match) {
        res.textContent = "半包对照通过：半包重放裁定摘要与整包一致（指纹 " + (rp.full && rp.full.digest) + "）";
        res.className = "replay-ok";
      } else {
        res.textContent = "半包对照不通过：裁定摘要对不上，按未做完处理";
        res.className = "replay-bad";
      }
    } catch (ex) {
      res.textContent = "半包重放失败：" + (ex.message || ex);
      res.className = "replay-bad";
    }
  }

  function bind() {
    MF.wireChrome();
    document.getElementById("btn-refresh").onclick = () => refreshLegacy().then(loadReconcile).catch((e) => MF.flash(e, true));
    const wbLoad = document.getElementById("btn-workbench-load");
    if (wbLoad) wbLoad.onclick = () => loadWorkbench().catch((e) => MF.flash(e, true));
    const rpBtn = document.getElementById("btn-replay");
    if (rpBtn) rpBtn.onclick = () => runReplay().catch((e) => MF.flash(e, true));
    const rcBtn = document.getElementById("btn-reconcile-refresh");
    if (rcBtn) rcBtn.onclick = () => loadReconcile().catch((e) => MF.flash(e, true));

    // 盖章工作台表单：唯一盖章入口（服务端再判门槛 + 串行）。
    const stampForm = document.getElementById("stamp-form");
    if (stampForm) {
      stampForm.onsubmit = async (e) => {
        e.preventDefault();
        const keyEl = document.getElementById("stamp-rpt-key");
        const rpt = (keyEl && keyEl.value.trim()) || queryRpt();
        if (!rpt) { MF.flash("缺少 rpt_no", true); return; }
        const fd = new FormData(stampForm);
        const body = { rpt_no: rpt };
        fd.forEach((v, k) => { body[k] = v; });
        const btn = document.getElementById("btn-stamp");
        if (btn) { btn.disabled = true; btn.textContent = "盖章串行中…"; }
        try {
          const out = await MF.post("/api/gate/stamp", body);
          MF.flash("盖章成功：" + ((out.item && out.item.rel_no) || rpt) + "｜" + (out.summary || ""), false);
          stampForm.reset();
          await loadWorkbench();
          await loadReconcile();
          await refreshLegacy();
        } catch (ex) {
          MF.flash(ex, true);
          // 结构化拒因上工作台（门槛锁/争用/重复）。
          const ev = ex.data && ex.data.gate ? ex.data.gate : null;
          if (ev) renderWorkbench(ev);
          else await loadWorkbench();
          await loadReconcile();
        }
      };
    }

    // 旧版通用写入表单保留为“签发边登记”，默认草稿/未签，不触发盖章门闩。
    document.getElementById("action-form").onsubmit = async (e) => {
      e.preventDefault();
      try {
        const fd = new FormData(e.target);
        const body = {};
        fd.forEach((v, k) => { body[k] = v; });
        await MF.post(api, body);
        MF.flash(title + "已写入", false);
        e.target.reset();
        await refreshLegacy();
        await loadWorkbench();
        await loadReconcile();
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
      try {
        const me = await MF.boot(title);
        const keyEl = document.getElementById("stamp-rpt-key");
        if (keyEl && !keyEl.value) keyEl.value = queryRpt();
        const signer = document.getElementById("stamp-signer");
        if (signer && me && me.user && !signer.value) signer.value = me.user.username || "";
        await Promise.all([refreshLegacy(), loadWorkbench(), loadReconcile()]);
      } catch (e) { MF.flash(e, true); }
    }, 50);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
