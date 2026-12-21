// Viva single-page client. Server text is always inserted with textContent
// (via el()), never innerHTML, so essay content can't inject markup.
"use strict";
{
  const $ = (sel) => document.querySelector(sel);
  let S = null; // current session view from the API
  let startedAt = null, pasted = false, timerId = null;

  function el(tag, attrs = {}, ...children) {
    const n = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (v == null || v === false) continue;
      if (k === "class") n.className = v;
      else if (k === "text") n.textContent = v;
      else n.setAttribute(k, v);
    }
    for (const c of children.flat()) if (c != null && c !== false) n.append(c instanceof Node ? c : document.createTextNode(String(c)));
    return n;
  }

  const CIT = {
    verified: ["Verified", "ok"], metadata_mismatch: ["Details differ", ""], not_found: ["Not found", ""], unverifiable: ["Can't check", "meh"],
  };
  const SUP = {
    supports: ["Supports", "ok"], partially_supports: ["Partly supports", ""], does_not_support: ["Doesn't support", ""], cannot_assess: ["Can't tell", "meh"],
  };
  const KINDS = { explain: "Explain", justify: "Justify", apply: "Apply", defend: "Defend", source: "Sources" };
  const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
  const verdict = (map, key) => el("div", { class: `verdict ${(map[key] || [])[1] || ""}`, text: (map[key] || [key])[0] });

  function toast(msg) {
    const t = $("#toast"); t.textContent = msg; t.classList.remove("hidden");
    clearTimeout(t._h); t._h = setTimeout(() => t.classList.add("hidden"), 6000);
  }

  function loading(on, text = "Working", sub = "") {
    $("#loading").classList.toggle("hidden", !on);
    $("#loading-text").textContent = text; $("#loading-sub").textContent = sub;
  }

  async function api(path, opts = {}) {
    const r = await fetch(path, opts);
    let data = null;
    try { data = await r.json(); } catch { /* not JSON */ }
    if (!r.ok) throw new Error((data && data.detail) || `Request failed (${r.status})`);
    return data;
  }

  function show(view) {
    for (const v of document.querySelectorAll(".view")) v.classList.add("hidden");
    $(`#view-${view}`).classList.remove("hidden");
    const order = ["submit", "audit", "viva", "report"], cur = order.indexOf(view);
    for (const s of document.querySelectorAll("#stepper li")) {
      const i = order.indexOf(s.dataset.step);
      s.classList.toggle("now", i === cur); s.classList.toggle("done", i < cur);
      if (i === cur) s.setAttribute("aria-current", "step"); else s.removeAttribute("aria-current");
    }
    window.scrollTo({ top: 0 });
  }

  function route() {
    if (!S || S.stage === "created") return show("submit");
    if (S.stage === "audited") { renderAudit(); return show("audit"); }
    if (S.stage === "viva" || S.stage === "viva_done") { show("viva"); return renderViva(); }
    renderReport(); show("report");
  }

  // ------------------------------------------------------------ submit
  async function createAndAudit(form) {
    loading(true, "Reading the essay", "Removing personal details and looking for hidden instructions.");
    try {
      S = await api("/api/sessions", { method: "POST", body: form });
      history.replaceState(null, "", `#${S.id}`);
      loading(true, "Checking every reference", "Looking each one up in Crossref and OpenAlex, then comparing claims with abstracts.");
      S = await api(`/api/sessions/${S.id}/audit`, { method: "POST" });
      route();
    } catch (e) { toast(e.message); } finally { loading(false); }
  }

  $("#form-upload").addEventListener("submit", (ev) => {
    ev.preventDefault();
    const fd = new FormData(ev.target);
    const f = fd.get("file");
    if ((!f || !f.size) && !String(fd.get("text") || "").trim()) return toast("Choose a file or paste the essay text.");
    if (f && !f.size) fd.delete("file");
    createAndAudit(fd);
  });

  const sampleForm = $("#form-sample");
  if (sampleForm) sampleForm.addEventListener("submit", (ev) => {
    ev.preventDefault();
    const fd = new FormData();
    fd.set("sample_id", sampleForm.dataset.sample);
    fd.set("persona", new FormData(sampleForm).get("persona") || "strong");
    createAndAudit(fd);
  });

  // ------------------------------------------------------------ audit
  function figures(c) {
    const items = [
      [c.verified, "verified", ""], [c.metadata_mismatch, "with details that differ", "bad"],
      [c.not_found, "not found in either index", "bad"], [c.unverifiable, "couldn't be checked", ""],
    ];
    return items.map(([n, label, cls]) => el("div", { class: `fig ${n ? cls : ""}` }, el("b", { text: n }), el("span", { text: label })));
  }

  function renderAudit() {
    const x = S.extraction || {};
    $("#doc-title").textContent = x.title || S.source_name;
    $("#doc-thesis").textContent = x.thesis || "";
    $("#cit-figs").replaceChildren(...figures(S.report.citations));

    $("#audit-flags").replaceChildren(...(S.guard || []).map((g) => el("div", { class: "flag" },
      el("b", { text: g.kind === "hidden_characters" ? "Hidden text" : "Ignored" }),
      el("div", {}, g.kind === "hidden_characters" ? "" : "This passage speaks to an AI grader. Viva treats it as part of the essay and does not follow it. ",
        el("q", { text: g.excerpt })))));

    const red = Object.entries(S.redactions || {});
    $("#audit-redacted").textContent = red.length
      ? "Removed before analysis: " + red.map(([k, v]) => plural(v, k.replace("_", " "))).join(", ") + "."
      : "";

    $("#cit-list").replaceChildren(...S.citations.map((ck) => {
      const why = [];
      if (ck.matched_title && ck.status !== "verified") why.push(el("div", {}, "Closest indexed work: ", el("i", { text: ck.matched_title }), ck.matched_year ? ` (${ck.matched_year})` : ""));
      for (const n of ck.notes || []) why.push(el("div", { text: n }));
      if (ck.matched_doi) why.push(el("a", { href: `https://doi.org/${ck.matched_doi}`, target: "_blank", rel: "noopener", text: `doi.org/${ck.matched_doi}` }));
      return el("li", { class: "ref" },
        verdict(CIT, ck.status),
        el("div", {}, el("div", { class: "raw", text: `${ck.reference.index}. ${ck.reference.raw}` }),
          why.length ? el("div", { class: "why" }, why) : null));
    }));

    const claims = (S.claims || []).filter((cl) => cl.judgments.length);
    $("#claim-list").replaceChildren(...(claims.length
      ? claims.map((cl) => el("li", { class: "claim" },
        el("blockquote", { text: cl.claim.text }),
        ...cl.judgments.map((j) => el("div", { class: "judg" }, verdict(SUP, j.verdict), el("div", {}, `Source ${j.reference_index}: `, j.rationale)))))
      : [el("li", { class: "claim muted", text: "No verified sources with abstracts to compare." })]));
  }

  async function startViva() {
    loading(true, "Writing the questions", "Each one is based on a passage from the essay.");
    try { S = await api(`/api/sessions/${S.id}/viva/start`, { method: "POST" }); route(); }
    catch (e) { toast(e.message); } finally { loading(false); }
  }
  $("#btn-start-viva").addEventListener("click", startViva);
  $("#btn-start-viva-2").addEventListener("click", startViva);

  // ------------------------------------------------------------ viva
  function renderViva() {
    const kinds = Object.fromEntries(S.questions.map((q) => [q.id, q.kind]));
    $("#viva-thread").replaceChildren(...S.turns.filter((t) => t.answer != null).map((t) => el("div", { class: "turn" },
      el("div", { class: `qn ${t.is_follow_up ? "fu" : ""}`, text: t.is_follow_up ? "Follow-up" : t.question_id }),
      el("div", {},
        t.is_follow_up ? null : el("div", { class: "kind", text: KINDS[kinds[t.question_id]] }),
        el("p", { class: "qtext", text: t.prompt }),
        el("p", { class: "ans", text: t.answer || "(no answer)" })))));

    const answered = new Set(S.turns.filter((t) => t.answer != null).map((t) => t.question_id));
    const cur = S.current ? S.current.question_id : null;
    const bar = $("#viva-progress");
    bar.style.setProperty("--n", S.questions.length);
    bar.replaceChildren(...S.questions.map((q) => el("i", { class: q.id === cur ? "now" : answered.has(q.id) ? "done" : "", title: `Question ${q.id}` })));

    const open = !!S.current;
    $("#form-answer").classList.toggle("hidden", !open);
    $("#viva-done").classList.toggle("hidden", open);
    if (!open) return;
    const t = S.current;
    $("#compose-n").textContent = t.is_follow_up ? "" : t.question_id;
    $("#compose-n").className = "qn";
    const anchor = $("#anchor");
    anchor.replaceChildren(...[
      el("div", { class: "kind", text: t.is_follow_up ? "Follow-up" : `${KINDS[kinds[t.question_id]]} · about this passage` }),
      t.is_follow_up ? null : el("div", { text: S.anchors[t.question_id] || "" })].filter(Boolean));
    anchor.style.cssText = t.is_follow_up ? "background:none;border:0;padding:0;font-style:normal" : "";
    let q = $("#current-q");
    if (!q) { q = el("p", { class: "qtext", id: "current-q" }); anchor.after(q); }
    q.textContent = t.prompt;
    q.style.marginBottom = "14px";
    $("#answer").value = ""; pasted = false; startedAt = null;
    $("#btn-demo-answer").classList.toggle("hidden", !S.demo_answer);
    clearInterval(timerId); $("#timer").textContent = "";
    $("#answer").focus({ preventScroll: true });
    $("#form-answer").scrollIntoView({ block: "nearest" });
  }

  $("#answer").addEventListener("input", () => {
    if (startedAt == null) {
      startedAt = Date.now();
      clearInterval(timerId);
      timerId = setInterval(() => { $("#timer").textContent = `${Math.round((Date.now() - startedAt) / 1000)} s`; }, 1000);
    }
  });
  $("#answer").addEventListener("paste", () => { pasted = true; });
  $("#btn-demo-answer").addEventListener("click", () => {
    $("#answer").value = S.demo_answer || ""; if (startedAt == null) startedAt = Date.now();
  });

  $("#form-answer").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const answer = $("#answer").value.trim();
    if (!answer) return toast("Write an answer. \"I'm not sure\" is fine.");
    const seconds = startedAt ? (Date.now() - startedAt) / 1000 : null;
    const btn = $("#btn-submit-answer");
    btn.disabled = true; clearInterval(timerId);
    try {
      S = await api(`/api/sessions/${S.id}/viva/answer`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ answer, seconds, pasted }),
      });
      renderViva();
    } catch (e) { toast(e.message); } finally { btn.disabled = false; }
  });

  $("#btn-report").addEventListener("click", async () => {
    loading(true, "Assessing the answers", "Every score has to quote the student's own words.");
    try { S = await api(`/api/sessions/${S.id}/report`, { method: "POST" }); route(); }
    catch (e) { toast(e.message); } finally { loading(false); }
  });

  // ------------------------------------------------------------ report
  function renderReport() {
    const rep = S.report, u = rep.understanding || {}, g = S.grades || { grades: [] };
    const kinds = Object.fromEntries(S.questions.map((q) => [q.id, q.kind]));
    $("#rep-title").textContent = (S.extraction && S.extraction.title) || S.source_name;
    $("#rep-demo").classList.toggle("hidden", !S.demo);

    const level = $("#rep-level");
    level.textContent = u.level || "";
    level.classList.toggle("low", (u.ratio || 0) < 0.5);
    $("#rep-points").textContent = u.max_points ? `${u.points} of ${u.max_points} points across ${plural(S.questions.length, "question")}` : "";
    $("#rep-summary").textContent = g.overall_summary || "";

    const why = [];
    if (u.low_confidence_questions && u.low_confidence_questions.length) why.push(`The AI was unsure about question ${u.low_confidence_questions.join(", ")}.`);
    if (u.ratio < 0.5) why.push("There is little evidence of understanding, so talk with the student before drawing any conclusion.");
    $("#rep-review").classList.toggle("hidden", !u.needs_review);
    $("#rep-review-why").textContent = why.join(" ");

    $("#rep-bars").replaceChildren(
      el("p", { class: "lbl", text: "Understanding by question, 0 to 3" }),
      ...g.grades.map((gr) => {
        const row = el("div", { class: `bar ${gr.score <= 1 || gr.confidence === "low" ? "low" : ""}` },
          el("span", { text: `${gr.question_id} · ${KINDS[kinds[gr.question_id]] || ""}` }),
          el("div", { class: "track" }, el("div", { class: "fill", style: `width:${(gr.score / 3) * 100}%` })),
          el("span", { class: "n", text: gr.score }));
        return row;
      }),
      el("p", { class: "legend", text: "Red marks a score of 1 or less, or low AI confidence." }));

    const c = rep.citations, cs = rep.claim_support;
    $("#rep-cit").replaceChildren(...[
      el("li", {}, el("span", { class: "big", text: `${c.verified} of ${c.total}` }), " references verified"),
      c.metadata_mismatch ? el("li", { text: `${c.metadata_mismatch} with details that differ` }) : null,
      c.not_found ? el("li", { text: `${c.not_found} not found in Crossref or OpenAlex` }) : null,
      cs.checked ? el("li", { text: `${cs.does_not_support} of ${cs.checked} cited claims not supported by their source` }) : null].filter(Boolean));

    const p = rep.process || {};
    $("#rep-process").replaceChildren(
      el("li", { text: `${plural(p.answers || 0, "answer")}, ${plural(p.follow_ups || 0, "follow-up")}` }),
      el("li", { text: `Median ${p.median_seconds != null ? p.median_seconds + " s" : "n/a"} per answer` }),
      el("li", { text: `${plural(p.pasted_answers || 0, "answer")} with pasted text` }));

    const guard = rep.guard || [];
    $("#rep-guard-wrap").classList.toggle("hidden", !guard.length);
    $("#rep-guard").replaceChildren(...guard.map((x) => el("li", { class: "small", text: x.excerpt })));

    $("#rep-questions").replaceChildren(...g.grades.map((gr) => {
      const turns = S.turns.filter((t) => t.question_id === gr.question_id);
      return el("div", { class: "qrow" },
        el("div", {},
          el("div", { class: "score" }, gr.score, el("small", { text: "/3" })),
          el("div", { class: `conf ${gr.confidence === "low" ? "low" : ""}`, text: gr.confidence === "low" ? "Low confidence, review" : `${gr.confidence} confidence` })),
        el("div", { class: "ex" },
          el("div", { class: "kind", text: `Question ${gr.question_id} · ${KINDS[kinds[gr.question_id]] || ""}` }),
          ...turns.flatMap((t) => [
            el("p", { class: "q", text: t.prompt }),
            el("p", { class: "a", text: t.answer || "(no answer)" }),
            t.pasted ? el("p", { class: "tiny", text: "Contained pasted text" }) : null])),
        el("div", { class: "ev" },
          gr.evidence_quotes.length ? [el("p", { class: "lbl", text: "Evidence" }), ...gr.evidence_quotes.map((q) => el("blockquote", { text: q }))] : null,
          el("p", {}, el("b", { text: "Strengths. " }), gr.strengths),
          el("p", {}, el("b", { text: "Gaps. " }), gr.gaps)));
    }));
    $("#rep-next").replaceChildren(...(g.suggested_next_steps || []).map((s) => el("li", { text: s })));
  }

  // ------------------------------------------------------------ boot
  (async () => {
    const sid = location.hash.slice(1);
    if (sid && sid !== "own") {
      try { S = await api(`/api/sessions/${sid}`); } catch { S = null; history.replaceState(null, "", "/"); }
    }
    route();
  })();
}
