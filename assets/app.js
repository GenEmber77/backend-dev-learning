// Seven Days to Python Backend on AWS: progress, quizzes and small conveniences. Everything is kept in this browser's localStorage;
// "Back up my progress" in the footer downloads it as a file you can restore on another device.
(function () {
  "use strict";
  var KEY = "bd7.progress.v1";
  var TOTAL = 21;
  var PER_DAY = 3;

  function load() {
    try {
      var s = JSON.parse(localStorage.getItem(KEY) || "{}");
      return { done: s.done || {}, quiz: s.quiz || {}, tasks: s.tasks || {}, start: s.start || "" };
    } catch (e) { return { done: {}, quiz: {}, tasks: {}, start: "" }; }
  }
  var state = load();
  function save() { try { localStorage.setItem(KEY, JSON.stringify(state)); } catch (e) { /* private mode: keep in memory */ } }

  function $(sel, el) { return (el || document).querySelector(sel); }
  function $$(sel, el) { return Array.prototype.slice.call((el || document).querySelectorAll(sel)); }
  var root = document.body.getAttribute("data-root") || "";
  function pad(n) { return (n < 10 ? "0" : "") + n; }
  function doneCount() { return Object.keys(state.done).length; }
  function nextLesson() { for (var i = 1; i <= TOTAL; i++) if (!state.done[i]) return i; return 0; }
  function today() { var d = new Date(); return d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate()); }
  function fmt(iso) {
    var p = iso.split("-"); var d = new Date(+p[0], +p[1] - 1, +p[2]);
    return d.toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
  }

  // ---------- everywhere: header pill
  function paintPill() { $$("[data-done-count]").forEach(function (el) { el.textContent = doneCount(); }); }

  // ---------- home
  function paintHome() {
    var nxt = nextLesson();
    $$("[data-lesson]").forEach(function (el) {
      var n = +el.getAttribute("data-lesson");
      el.classList.toggle("done", !!state.done[n]);
      el.classList.toggle("next", n === nxt);
    });
    var cont = $("[data-continue]");
    if (cont) {
      if (nxt === 0) { cont.textContent = "Take the practice exam"; cont.href = root + "practice/readiness.html"; }
      else if (doneCount() === 0) { cont.textContent = "Start lesson 1"; cont.href = root + "lessons/l01.html"; }
      else { cont.textContent = "Continue with lesson " + nxt; cont.href = root + "lessons/l" + pad(nxt) + ".html"; }
    }
    var status = $("[data-status]");
    if (status) {
      var parts = ["<strong>" + doneCount() + " of " + TOTAL + "</strong> lessons done"];
      if (state.start) {
        var p = state.start.split("-"); var s = new Date(+p[0], +p[1] - 1, +p[2]);
        var day = Math.floor((new Date() - s) / 86400000) + 1;          // 1 on the start date
        var planned = Math.min(TOTAL, Math.max(0, (day - 1) * PER_DAY)); // lessons due before today
        var diff = doneCount() - planned;
        if (day >= 1 && day <= 7) parts.push("day " + day + " of 7");
        if (day > 1) parts.push(diff >= 0 ? (diff === 0 ? "on schedule" : diff + " ahead of schedule") : (-diff) + " behind schedule");
      }
      status.innerHTML = parts.join(", ");
    }
    var form = $("[data-start-form]");
    if (form) {
      var input = form.querySelector("input");
      input.value = state.start || "";
      var note = $("[data-start-note]");
      if (state.start && note) note.textContent = "Started " + fmt(state.start) + ". Day 7 falls on " + fmt(addDays(state.start, 6)) + ".";
      form.onsubmit = function (e) { e.preventDefault(); state.start = input.value || ""; save(); paintHome(); };
    }
  }
  function addDays(iso, n) {
    var p = iso.split("-"); var d = new Date(+p[0], +p[1] - 1, +p[2] + n);
    return d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate());
  }

  function wireFilter() {
    var f = $("[data-filter]");
    if (!f) return;
    f.addEventListener("input", function () {
      var q = f.value.trim().toLowerCase();
      var any = false;
      $$(".module").forEach(function (m) {
        var shown = 0;
        $$(".station", m).forEach(function (li) {
          var hit = !q || li.getAttribute("data-search").indexOf(q) !== -1;
          li.hidden = !hit; if (hit) shown++;
        });
        m.classList.toggle("is-empty", shown === 0);
        if (shown) any = true;
      });
      $("[data-filter-empty]").hidden = any;
    });
  }

  // ---------- lesson page
  function wireLesson() {
    var art = $("[data-lesson-page]");
    if (!art) return;
    var n = +art.getAttribute("data-lesson-page");
    var btn = $("[data-toggle-done]");
    var facts = $(".facts", art);
    function paint() {
      var d = state.done[n];
      btn.textContent = d ? "Done on " + fmt(d) + ", click to undo" : "Mark lesson " + n + " as done";
      btn.classList.toggle("is-done", !!d);
      var tag = $(".done-on", facts);
      if (d && !tag) { tag = document.createElement("span"); tag.className = "fact done-on"; facts.appendChild(tag); }
      if (tag) { if (d) tag.textContent = "Done " + fmt(d); else tag.remove(); }
      paintPill();
    }
    btn.addEventListener("click", function () {
      if (state.done[n]) delete state.done[n]; else state.done[n] = today();
      save(); paint();
    });
    paint();
  }

  // ---------- quizzes
  function wireQuizzes() {
    $$(".quiz").forEach(function (quiz) {
      var id = quiz.getAttribute("data-quiz");
      var total = +quiz.getAttribute("data-total");
      var scoreEl = $(".quiz-score", quiz);
      var reset = $(".quiz-reset", quiz);
      function tally() {
        var answered = $$(".q.answered", quiz).length;
        var right = $$(".q.answered:not(.missed)", quiz).length;
        if (answered === total) {
          scoreEl.textContent = right + " of " + total + " right." + (right === total ? " Nicely done." : " Re-read the explanations, then try again.");
          reset.hidden = false;
          var best = state.quiz[id] || 0;
          if (right > best) { state.quiz[id] = right; save(); }
        }
      }
      $$(".q", quiz).forEach(function (q) {
        var answer = +q.getAttribute("data-answer");
        var opts = $$(".opt", q);
        $$("input", q).forEach(function (input) {
          input.addEventListener("change", function () {
            if (q.classList.contains("answered")) return;
            var chosen = +input.value;
            q.classList.add("answered");
            if (chosen !== answer) q.classList.add("missed");
            opts[answer].classList.add("right");
            if (chosen !== answer) opts[chosen].classList.add("wrong");
            $$("input", q).forEach(function (i) { i.disabled = true; });
            var why = $(".why", q);
            $(".verdict", why).textContent = chosen === answer ? "Correct." : "Not quite.";
            why.hidden = false;
            tally();
          });
        });
      });
      reset.addEventListener("click", function () {
        $$(".q", quiz).forEach(function (q) {
          q.classList.remove("answered", "missed");
          $$(".opt", q).forEach(function (o) { o.classList.remove("right", "wrong"); });
          $$("input", q).forEach(function (i) { i.disabled = false; i.checked = false; });
          $(".why", q).hidden = true;
        });
        scoreEl.textContent = ""; reset.hidden = true;
        $(".q input", quiz).focus();
      });
    });
  }

  // ---------- project checklists
  function wireTasks() {
    var art = $("[data-project]");
    if (art) {
      var id = art.getAttribute("data-project");
      var saved = state.tasks[id] || [];
      $$("[data-task]", art).forEach(function (box) {
        var i = +box.getAttribute("data-task");
        box.checked = saved.indexOf(i) !== -1;
        box.addEventListener("change", function () {
          var list = state.tasks[id] || [];
          if (box.checked) { if (list.indexOf(i) === -1) list.push(i); } else list = list.filter(function (x) { return x !== i; });
          state.tasks[id] = list; save(); paintSkills();
        });
      });
    }
    $$("[data-proj-progress]").forEach(function (el) {
      var n = (state.tasks[el.getAttribute("data-proj-progress")] || []).length;
      el.textContent = n ? n + " acceptance " + (n === 1 ? "check" : "checks") + " ticked" : "";
    });
  }

  // ---------- skills map counter
  function paintSkills() {
    var el = $("[data-skill-count]");
    if (el) el.textContent = (state.tasks.skills || []).length;
  }

  // ---------- code copy buttons
  function wireCopy() {
    if (!navigator.clipboard) return;
    $$(".prose pre").forEach(function (pre) {
      var b = document.createElement("button");
      b.type = "button"; b.className = "copy"; b.textContent = "Copy";
      b.addEventListener("click", function () {
        navigator.clipboard.writeText(pre.querySelector("code") ? pre.querySelector("code").innerText : pre.innerText).then(function () {
          b.textContent = "Copied"; setTimeout(function () { b.textContent = "Copy"; }, 1500);
        });
      });
      pre.appendChild(b);
    });
  }

  // ---------- service map filter
  function wireMap() {
    var f = $("[data-map-filter]");
    if (!f) return;
    f.addEventListener("input", function () {
      var q = f.value.trim().toLowerCase(), any = false;
      $$(".map-group").forEach(function (g) {
        var shown = 0;
        $$("tbody tr", g).forEach(function (tr) {
          var hit = !q || tr.getAttribute("data-search").indexOf(q) !== -1;
          tr.hidden = !hit; if (hit) shown++;
        });
        g.hidden = shown === 0; if (shown) any = true;
      });
      $("[data-map-empty]").hidden = any;
    });
  }

  // ---------- backup and restore
  function wireBackup() {
    var ex = $("[data-export]");
    if (ex) ex.addEventListener("click", function () {
      var blob = new Blob([JSON.stringify(state, null, 2)], { type: "application/json" });
      var a = document.createElement("a");
      a.href = URL.createObjectURL(blob); a.download = "bd7-progress-" + today() + ".json";
      document.body.appendChild(a); a.click(); a.remove();
    });
    var im = $("[data-import]");
    if (im) im.addEventListener("change", function () {
      var file = im.files && im.files[0];
      if (!file) return;
      var r = new FileReader();
      r.onload = function () {
        try {
          var s = JSON.parse(r.result);
          if (!s || typeof s.done !== "object") throw new Error("not a progress file");
          state = { done: s.done || {}, quiz: s.quiz || {}, tasks: s.tasks || {}, start: s.start || "" };
          save(); location.reload();
        } catch (e) { alert("That file isn't a progress backup from this site. Choose a file named bd7-progress-….json."); }
      };
      r.readAsText(file);
    });
  }

  // ---------- practice exam scores (practice index and home page)
  function wirePractice() {
    var hist;
    try { hist = JSON.parse(localStorage.getItem("bd7.exams.v1") || "[]"); } catch (e) { hist = []; }
    $$("[data-best]").forEach(function (el) {
      var mine = hist.filter(function (h) { return h.id === el.getAttribute("data-best"); });
      if (!mine.length) { el.textContent = ""; return; }
      var best = Math.max.apply(null, mine.map(function (h) { return h.pct; }));
      el.textContent = "Best " + best + "%, " + mine.length + (mine.length === 1 ? " attempt" : " attempts");
      el.classList.add("has-best");
    });
    var tb = $("[data-hist]");
    if (!tb || !hist.length) return;
    $("[data-hist-empty]").hidden = true;
    $("[data-hist-wrap]").hidden = false;
    tb.innerHTML = hist.slice().reverse().slice(0, 30).map(function (h) {
      var d = new Date(h.date).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
      var esc = function (t) { return String(t).replace(/[&<>"']/g, function (c) { return "&#" + c.charCodeAt(0) + ";"; }); };
      return "<tr><td>" + esc(d) + "</td><td>" + esc(h.code) + "</td><td>" + (h.mode === "exam" ? "Exam" : "Practice") + "</td><td>" + esc(h.pct) + "% (" + esc(h.correct) + " of " + esc(h.total) + ")</td></tr>";
    }).join("");
  }


  paintPill();
  wirePractice();
  if (document.body.classList.contains("home")) { paintHome(); wireFilter(); }
  wireLesson(); wireQuizzes(); wireTasks(); paintSkills(); wireCopy(); wireMap(); wireBackup();
})();
