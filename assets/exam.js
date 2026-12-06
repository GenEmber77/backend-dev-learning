// Practice exam engine: exam mode (timed, results at the end) and practice mode (instant feedback).
// An attempt in progress is saved in localStorage, so closing the page pauses it and you can resume.
(function () {
  "use strict";
  var dataEl = document.getElementById("exam-data");
  if (!dataEl) return;
  var EX = JSON.parse(dataEl.textContent);
  var RUN_KEY = "bd7.exam.run." + EX.id;
  var HIST_KEY = "bd7.exams.v1";

  function load(k, d) { try { var v = localStorage.getItem(k); return v ? JSON.parse(v) : d; } catch (e) { return d; } }
  function store(k, v) { try { if (v === null) localStorage.removeItem(k); else localStorage.setItem(k, JSON.stringify(v)); } catch (e) { /* private mode */ } }
  function $(s, el) { return (el || document).querySelector(s); }
  function $$(s, el) { return Array.prototype.slice.call((el || document).querySelectorAll(s)); }
  function shuffle(a) { a = a.slice(); for (var i = a.length - 1; i > 0; i--) { var j = Math.floor(Math.random() * (i + 1)); var t = a[i]; a[i] = a[j]; a[j] = t; } return a; }
  function clock(s) { s = Math.max(0, Math.round(s)); var h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60), x = s % 60; return (h ? h + ":" + (m < 10 ? "0" : "") : "") + m + ":" + (x < 10 ? "0" : "") + x; }
  function mins(s) { var m = Math.round(s / 60); return m < 1 ? "under a minute" : m + (m === 1 ? " minute" : " minutes"); }
  function sameSet(a, b) { if (a.length !== b.length) return false; a = a.slice().sort(); b = b.slice().sort(); for (var i = 0; i < a.length; i++) if (a[i] !== b[i]) return false; return true; }
  function fmtDate(t) { return new Date(t).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" }); }

  var view = { intro: $("[data-view=intro]"), run: $("[data-view=run]"), results: $("[data-view=results]") };
  function show(name) {
    Object.keys(view).forEach(function (k) { view[k].hidden = k !== name; });
    document.querySelector(".exam-page").classList.toggle("running", name === "run");
    window.scrollTo(0, 0);
  }

  var run = null; // {qs:[qIndex], opts:[[optIndex]], ans:{}, flags:{}, checked:{}, cur, mode, remaining, used, started}
  var timerId = null;

  // ---------------- intro
  function paintIntro() {
    var saved = load(RUN_KEY, null);
    var resume = $("[data-resume]");
    if (saved && saved.qs && saved.qs.length) {
      var answered = Object.keys(saved.ans).length;
      resume.hidden = false;
      resume.textContent = "Resume: " + answered + " of " + saved.qs.length + " answered" +
        (saved.mode === "exam" ? ", " + clock(saved.remaining) + " left" : "");
    } else resume.hidden = true;
    var hist = (load(HIST_KEY, []) || []).filter(function (h) { return h.id === EX.id; }).slice(-5).reverse();
    var box = $("[data-history]");
    if (!hist.length) { box.innerHTML = ""; return; }
    box.innerHTML = "<h2>Your recent attempts</h2><ol class=\"attempts\">" + hist.map(function (h) {
      var pass = h.pct >= EX.pass;
      return "<li><span class=\"a-date\">" + fmtDate(h.date) + "</span><span class=\"a-mode\">" + (h.mode === "exam" ? "Exam mode" : "Practice mode") +
        "</span><span class=\"a-score " + (pass ? "pass" : "fail") + "\">" + h.pct + "%</span><span class=\"a-detail\">" + h.correct + " of " + h.total + " right in " + mins(h.used) + "</span></li>";
    }).join("") + "</ol>";
  }

  function start() {
    var mode = ($("input[name=mode]:checked") || {}).value || "exam";
    var pool = EX.questions.map(function (_, i) { return i; });
    var src = $("[data-source]");
    if (src && src.value !== "all") pool = pool.filter(function (i) { return (EX.questions[i].t || []).indexOf(src.value) !== -1; });
    var order;
    if (EX.sample) order = shuffle(pool).slice(0, EX.sample);
    else {
      // keep each case study's questions together, in a random position
      var groups = {}, loose = [];
      pool.forEach(function (i) { var c = EX.questions[i].c; if (c === null || c === undefined) loose.push([i]); else (groups[c] = groups[c] || []).push(i); });
      var blocks = loose.concat(Object.keys(groups).map(function (k) { return groups[k]; }));
      order = [].concat.apply([], shuffle(blocks));
    }
    var minutes = EX.sample ? Math.ceil(order.length * EX.minutes / EX.sample) : EX.minutes;
    run = {
      qs: order,
      opts: order.map(function (i) { return shuffle(EX.questions[i].o.map(function (_, j) { return j; })); }),
      ans: {}, flags: {}, checked: {}, cur: 0, mode: mode,
      remaining: minutes * 60, used: 0, started: Date.now()
    };
    save();
    begin();
  }

  function resume() { run = load(RUN_KEY, null); if (run) begin(); }

  function begin() {
    show("run");
    $("[data-timer]").hidden = run.mode !== "exam";
    $("[data-timer]").textContent = clock(run.remaining) + " left";
    $("[data-map-toggle]").setAttribute("aria-expanded", "false");
    $("[data-map]").hidden = true;
    paintQuestion();
    clearInterval(timerId);
    timerId = setInterval(tick, 1000);
  }

  function save() { if (run) store(RUN_KEY, run); }

  function tick() {
    if (!run) return;
    run.used += 1;
    if (run.mode === "exam") {
      run.remaining -= 1;
      var t = $("[data-timer]");
      t.textContent = clock(run.remaining) + " left";
      t.classList.toggle("low", run.remaining <= 300);
      if (run.remaining <= 0) { finish(true); return; }
    }
    if (run.used % 5 === 0) save();
  }

  // ---------------- question
  function paintQuestion() {
    var n = run.cur, qi = run.qs[n], q = EX.questions[qi];
    var multi = q.a.length > 1;
    $("[data-pos]").textContent = "Question " + (n + 1) + " of " + run.qs.length;
    var flag = $("[data-flag]");
    flag.setAttribute("aria-pressed", run.flags[n] ? "true" : "false");
    flag.textContent = run.flags[n] ? "Flagged for review" : "Flag for review";
    var caseBox = $("[data-case]");
    if (q.c !== null && q.c !== undefined && EX.cases && EX.cases[q.c]) {
      caseBox.hidden = false;
      $("summary", caseBox).textContent = "Case study: " + EX.cases[q.c].title;
      $(".case-body", caseBox).innerHTML = EX.cases[q.c].html;
      var prev = n > 0 ? EX.questions[run.qs[n - 1]].c : null;
      if (prev !== q.c) caseBox.open = true;
    } else caseBox.hidden = true;
    var chosen = run.ans[n] || [];
    var html = "<p class=\"q-domain\">" + EX.domains[q.d] + "</p><h2 class=\"q-stem\" tabindex=\"-1\">" + q.q + "</h2>";
    html += "<div class=\"q-opts\" role=\"" + (multi ? "group" : "radiogroup") + "\">";
    run.opts[n].forEach(function (oi, k) {
      var id = "o" + n + "-" + k;
      html += "<label class=\"opt\" for=\"" + id + "\"><input id=\"" + id + "\" type=\"" + (multi ? "checkbox" : "radio") + "\" name=\"q" + n + "\" value=\"" + oi + "\"" +
        (chosen.indexOf(oi) !== -1 ? " checked" : "") + "><span>" + q.o[oi] + "</span></label>";
    });
    html += "</div>";
    var box = $("[data-q]");
    box.innerHTML = html;
    $$("input", box).forEach(function (inp) { inp.addEventListener("change", onPick); });
    var fb = $("[data-feedback]");
    fb.hidden = true;
    var practice = run.mode === "practice";
    $("[data-check]").hidden = !practice;
    if (practice && run.checked[n]) reveal(false);
    else $("[data-check]").disabled = !(run.ans[n] && run.ans[n].length);
    $("[data-prev]").disabled = n === 0;
    $("[data-next]").textContent = n === run.qs.length - 1 ? "Review and submit" : "Next question";
    $("[data-confirm]").hidden = true;
    paintMap();
  }

  function onPick() {
    var n = run.cur;
    var vals = $$("[data-q] input:checked").map(function (i) { return +i.value; });
    if (vals.length) run.ans[n] = vals; else delete run.ans[n];
    $("[data-check]").disabled = !vals.length;
    save(); paintMap();
  }

  function reveal(focus) {
    var n = run.cur, q = EX.questions[run.qs[n]];
    run.checked[n] = true;
    var mine = run.ans[n] || [];
    $$("[data-q] .opt").forEach(function (lab) {
      var inp = $("input", lab), v = +inp.value;
      inp.disabled = true;
      if (q.a.indexOf(v) !== -1) lab.classList.add("right");
      else if (mine.indexOf(v) !== -1) lab.classList.add("wrong");
    });
    var ok = sameSet(mine, q.a);
    var fb = $("[data-feedback]");
    fb.className = "feedback " + (ok ? "ok" : "no");
    fb.innerHTML = "<strong>" + (ok ? "Correct." : "Not quite.") + "</strong> " + q.w;
    fb.hidden = false;
    $("[data-check]").hidden = true;
    if (focus) fb.focus();
    save(); paintMap();
  }

  function go(n) {
    run.cur = Math.max(0, Math.min(run.qs.length - 1, n));
    save(); paintQuestion();
    var h = $(".q-stem"); if (h) h.focus({ preventScroll: true });
    $("[data-view=run]").scrollIntoView({ block: "start" });
  }

  function paintMap() {
    $("[data-map]").innerHTML = run.qs.map(function (qi, n) {
      var cls = [];
      if (run.ans[n]) cls.push("answered");
      if (run.flags[n]) cls.push("flagged");
      if (n === run.cur) cls.push("current");
      if (run.mode === "practice" && run.checked[n]) cls.push(sameSet(run.ans[n] || [], EX.questions[qi].a) ? "right" : "wrong");
      return "<button type=\"button\" class=\"" + cls.join(" ") + "\" data-go=\"" + n + "\" aria-label=\"Question " + (n + 1) +
        (run.ans[n] ? ", answered" : ", not answered") + (run.flags[n] ? ", flagged" : "") + "\">" + (n + 1) + "</button>";
    }).join("");
    var answered = Object.keys(run.ans).length;
    $("[data-map-summary]").textContent = answered + " of " + run.qs.length + " answered, " + Object.keys(run.flags).length + " flagged";
  }

  function askSubmit() {
    var un = run.qs.length - Object.keys(run.ans).length, fl = Object.keys(run.flags).length;
    var msg = [];
    if (un) msg.push(un + (un === 1 ? " question is" : " questions are") + " unanswered");
    if (fl) msg.push(fl + (fl === 1 ? " question is" : " questions are") + " flagged for review");
    $("[data-confirm-text]").textContent = msg.length ? msg.join(" and ") + ". Unanswered questions count as wrong." : "All questions are answered.";
    $("[data-confirm]").hidden = false;
    $("[data-submit-now]").focus();
  }

  // ---------------- results
  function finish(timeUp) {
    clearInterval(timerId);
    var res = { correct: 0, total: run.qs.length, dom: {} };
    run.qs.forEach(function (qi, n) {
      var q = EX.questions[qi], ok = sameSet(run.ans[n] || [], q.a);
      if (ok) res.correct++;
      var d = res.dom[q.d] = res.dom[q.d] || [0, 0];
      d[1]++; if (ok) d[0]++;
    });
    var pct = Math.round(100 * res.correct / res.total);
    var hist = load(HIST_KEY, []) || [];
    hist.push({ id: EX.id, code: EX.code, date: Date.now(), mode: run.mode, pct: pct, correct: res.correct, total: res.total, used: run.used, dom: res.dom });
    store(HIST_KEY, hist.slice(-100));
    store(RUN_KEY, null);
    paintResults(res, pct, timeUp);
  }

  function paintResults(res, pct, timeUp) {
    var pass = pct >= EX.pass;
    var doms = Object.keys(EX.domains).filter(function (k) { return res.dom[k]; }).map(function (k) {
      var d = res.dom[k], p = Math.round(100 * d[0] / d[1]);
      return "<li><span class=\"dom\">" + EX.domains[k] + "</span><span class=\"w\">" + d[0] + " of " + d[1] + "</span>" +
        "<span class=\"bar\"><span style=\"width:" + p + "%\" class=\"" + (p >= EX.pass ? "good" : "weak") + "\"></span></span></li>";
    }).join("");
    var weakest = Object.keys(res.dom).sort(function (a, b) { return res.dom[a][0] / res.dom[a][1] - res.dom[b][0] / res.dom[b][1]; })[0];
    var html = "<div class=\"score " + (pass ? "pass" : "fail") + "\"><p class=\"big\">" + pct + "%</p><div><h2>" +
      (pass ? "Pass. The pass mark is " + EX.pass + "%." : "Not yet. You need " + EX.pass + "% to pass.") + "</h2><p>" + res.correct + " of " + res.total +
      " right in " + mins(run.used) + (timeUp ? ". Time ran out, so the exam was submitted automatically." : ".") + "</p></div></div>";
    if (weakest && res.dom[weakest][0] < res.dom[weakest][1])
      html += "<p class=\"advice\">Weakest area: <strong>" + EX.domains[weakest] + "</strong>. Re-read the explanations below, then revisit the lessons for that area.</p>";
    html += "<h2 class=\"res-h\">By domain</h2><ul class=\"domains res\">" + doms + "</ul>";
    html += "<div class=\"res-actions\"><button type=\"button\" class=\"btn primary\" data-again>Take it again with a new order</button>" +
      "<a class=\"btn quiet\" href=\"index.html\">All practice exams</a></div>";
    html += "<h2 class=\"res-h\" id=\"review\">Review your answers</h2><div class=\"review-filter\" role=\"group\" aria-label=\"Show\">" +
      "<button type=\"button\" aria-pressed=\"true\" data-filter=\"all\">All</button><button type=\"button\" aria-pressed=\"false\" data-filter=\"wrong\">Wrong or unanswered</button>" +
      "<button type=\"button\" aria-pressed=\"false\" data-filter=\"flagged\">Flagged</button></div><ol class=\"review\">";
    run.qs.forEach(function (qi, n) {
      var q = EX.questions[qi], mine = run.ans[n] || [], ok = sameSet(mine, q.a);
      html += "<li class=\"" + (ok ? "ok" : "no") + (run.flags[n] ? " flagged" : "") + "\"><p class=\"q-domain\">Question " + (n + 1) + ", " + EX.domains[q.d] +
        (ok ? "" : mine.length ? ", answered wrong" : ", not answered") + "</p>" +
        (q.c !== null && q.c !== undefined && EX.cases ? "<p class=\"r-case\">Case study: " + EX.cases[q.c].title + "</p>" : "") +
        "<p class=\"r-stem\">" + q.q + "</p><ul class=\"r-opts\">" +
        run.opts[n].map(function (oi) {
          var c = q.a.indexOf(oi) !== -1 ? "right" : mine.indexOf(oi) !== -1 ? "wrong" : "";
          var tag = q.a.indexOf(oi) !== -1 ? (mine.indexOf(oi) !== -1 ? "Correct, your answer" : "Correct answer") : mine.indexOf(oi) !== -1 ? "Your answer" : "";
          return "<li class=\"" + c + "\"><span>" + q.o[oi] + "</span>" + (tag ? "<em>" + tag + "</em>" : "") + "</li>";
        }).join("") + "</ul><p class=\"r-why\">" + q.w + "</p></li>";
    });
    html += "</ol>";
    view.results.innerHTML = html;
    show("results");
    $$("[data-filter]", view.results).forEach(function (b) {
      b.addEventListener("click", function () {
        var f = b.getAttribute("data-filter");
        $$("[data-filter]", view.results).forEach(function (x) { x.setAttribute("aria-pressed", x === b ? "true" : "false"); });
        $$(".review > li", view.results).forEach(function (li) {
          li.hidden = f === "wrong" ? li.classList.contains("ok") : f === "flagged" ? !li.classList.contains("flagged") : false;
        });
      });
    });
    $("[data-again]", view.results).addEventListener("click", function () { show("intro"); paintIntro(); });
    var h = view.results.querySelector("h2");
    h.setAttribute("tabindex", "-1");
    h.focus();
  }

  // ---------------- wiring
  $("[data-start]").addEventListener("click", start);
  $("[data-resume]").addEventListener("click", resume);
  $("[data-prev]").addEventListener("click", function () { go(run.cur - 1); });
  $("[data-next]").addEventListener("click", function () {
    if (run.cur === run.qs.length - 1) askSubmit(); else go(run.cur + 1);
  });
  $("[data-check]").addEventListener("click", function () { reveal(true); });
  $("[data-flag]").addEventListener("click", function () {
    if (run.flags[run.cur]) delete run.flags[run.cur]; else run.flags[run.cur] = true;
    save(); paintQuestion();
  });
  $("[data-map-toggle]").addEventListener("click", function () {
    var m = $("[data-map]"); m.hidden = !m.hidden;
    $("[data-map-toggle]").setAttribute("aria-expanded", m.hidden ? "false" : "true");
  });
  $("[data-map]").addEventListener("click", function (e) {
    var b = e.target.closest("[data-go]"); if (b) go(+b.getAttribute("data-go"));
  });
  $("[data-finish]").addEventListener("click", askSubmit);
  $("[data-submit-now]").addEventListener("click", function () { finish(false); });
  $("[data-keep-going]").addEventListener("click", function () { $("[data-confirm]").hidden = true; });
  window.addEventListener("pagehide", save);
  paintIntro();
})();
