/* 畸形字节流台 · 样本入库（含样本回看卡片 · 门槛灯三面之一） */
(function () {
  const api = "/api/samples";
  const title = "样本入库";
  const boardEl = () => document.getElementById("sample-review-list");

  function queryRpt() {
    try {
      const u = new URL(location.href);
      return (u.searchParams.get("rpt") || u.searchParams.get("rpt_no") || "").trim();
    } catch (_) { return ""; }
  }

  async function refresh() {
    const rows = await MF.get(api);
    MF.renderTable(document.getElementById("data-table"), rows.items || [], ["id", "status", "sample_tag", "blob_kind"]);
    const sum = await MF.get(api + "/summary");
    document.getElementById("summary-box").textContent = JSON.stringify(sum, null, 2);
    await refreshReview();
  }

  function cardHtml(c) {
    const state = c.state || "missing";
    // 与对抗分数列表、盖章工作台共用同一互斥灯徽：门槛锁与可盖/可回写徽绝不并写。
    const badge = MF.gateUI.badge(state, c.badge_text);
    const shadows = (c.shadow_stamps || []).map((s) =>
      "<li>影子盖章边 " + MF.esc(s.rel_no) + "（seal=" + MF.esc(s.seal) + "，" + MF.esc(s.status) + "，" + MF.esc(s.actor) + "）不计正式</li>"
    ).join("");
    const issues = (c.issues || []).slice(0, 5).map((i) => "<li>" + MF.esc(i) + "</li>").join("");
    return (
      '<article class="review-card" data-rpt="' + MF.esc(c.rpt_no) + '" data-sample="' + MF.esc(c.sample_tag || "") +
      '" data-light="' + MF.esc(c.light || "lock") + '" data-writable-sample="' + (c.writable_sample ? "true" : "false") + '">' +
      "<header>" +
      '<span class="review-tag">样本 ' + MF.esc(c.sample_tag || "未链路") + "</span>" +
      badge +
      "</header>" +
      '<div class="review-indicator" data-role="review-indicator">' + MF.esc(c.indicator || "") + "</div>" +
      '<div class="review-meta">' +
      "<span>对抗册 " + MF.esc(c.rpt_no) + "</span>" +
      "<span>对抗分 " + (c.score ?? 0) + " / 门槛 " + MF.esc(c.threshold) + "</span>" +
      "<span>正式盖章 " + c.official_count + "</span>" +
      "<span>影子 " + c.shadow_count + "</span>" +
      '<span>样本状态 ' + MF.esc(c.sample_status || "-") + "</span>" +
      "</div>" +
      '<div class="review-edge" data-role="chain">回看链路：' + MF.esc(c.chain_path || "链路未连通") + "</div>" +
      (shadows ? '<ul class="review-shadow-list" data-role="shadows">' + shadows + "</ul>" : "") +
      (issues ? '<ul class="review-shadow-list" data-role="issues">' + issues + "</ul>" : "") +
      '<div class="gate-actions"><a class="btn-link" href="/releases.html?rpt=' + encodeURIComponent(c.rpt_no) +
      '">打开盖章详情工作台 →</a>' +
      '<a class="btn-link" href="/reports.html?rpt=' + encodeURIComponent(c.rpt_no) + '">对抗分数列表 →</a></div>' +
      "</article>"
    );
  }

  async function refreshReview() {
    const el = boardEl();
    if (!el) return;
    const filterEl = document.getElementById("review-rpt-filter");
    const rpt = (filterEl && filterEl.value.trim()) || queryRpt();
    try {
      const url = "/api/gate/sample-review" + (rpt ? "?rpt_no=" + encodeURIComponent(rpt) : "");
      const data = await MF.get(url);
      const policy = document.getElementById("review-policy");
      if (policy) {
        const cards = data.cards || [];
        const locked = cards.filter((c) => c.light === "lock" || c.light === "red").length;
        const writable = cards.filter((c) => c.writable_sample).length;
        policy.textContent = "门槛 " + data.threshold + " 分 · 回看卡片 " + cards.length +
          " · 锁定/红 " + locked + " · 可回写样本 " + writable + "（门槛下一律不亮绿）";
      }
      if (!data.cards || !data.cards.length) {
        el.innerHTML = '<p class="muted">暂无对抗册回看卡片。</p>';
        return;
      }
      el.innerHTML = data.cards.map(cardHtml).join("");
    } catch (ex) {
      el.innerHTML = '<div class="gate-reason"><span class="refusal-tag">回看读取失败</span><span>' +
        MF.esc(ex.message || String(ex)) + "</span></div>";
    }
  }

  function bind() {
    MF.wireChrome();
    document.getElementById("btn-refresh").onclick = () => refresh().catch((e) => MF.flash(e, true));
    const rb = document.getElementById("btn-review-refresh");
    if (rb) rb.onclick = () => refreshReview().catch((e) => MF.flash(e, true));
    const rf = document.getElementById("review-rpt-filter");
    if (rf) rf.addEventListener("keydown", (e) => { if (e.key === "Enter") refreshReview().catch((x) => MF.flash(x, true)); });
    document.getElementById("action-form").onsubmit = async (e) => {
      e.preventDefault();
      try {
        const fd = new FormData(e.target);
        const body = {};
        fd.forEach((v, k) => { body[k] = v; });
        await MF.post(api, body);
        MF.flash(title + "已写入", false);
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
      try {
        await MF.boot(title);
        const rf = document.getElementById("review-rpt-filter");
        if (rf && !rf.value) rf.value = queryRpt();
        await refresh();
      } catch (e) { MF.flash(e, true); }
    }, 50);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
