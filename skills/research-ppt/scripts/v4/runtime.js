(function () {
  "use strict";
  var root = document.getElementById("deck-root");
  var slides = Array.prototype.slice.call(document.querySelectorAll("#stage-scaler > .slide"));
  var select = document.getElementById("slide-select");
  var counter = document.getElementById("slide-counter-label");
  var drawer = document.getElementById("notes-drawer");
  var notesBtn = document.getElementById("notes-toggle-btn");
  var printBtn = document.getElementById("print-all-btn");
  var viewport = document.getElementById("stage-viewport");
  var scaler = document.getElementById("stage-scaler");
  var current = 0;

  function fit() {
    if (root.classList.contains("print-all")) { scaler.style.transform = "none"; return; }
    var scale = Math.min(viewport.clientWidth / 1280, viewport.clientHeight / 720) || 1;
    scaler.style.transform = "scale(" + scale + ")";
  }

  function show(index) {
    current = Math.max(0, Math.min(slides.length - 1, index));
    slides.forEach(function (s, i) { s.classList.toggle("active", i === current); });
    select.value = String(current);
    counter.textContent = (current + 1) + " / " + slides.length;
    var notes = slides[current].querySelector(".speaker-notes");
    drawer.textContent = notes ? notes.textContent : "";
  }

  document.getElementById("prev-slide-btn").addEventListener("click", function () { show(current - 1); });
  document.getElementById("next-slide-btn").addEventListener("click", function () { show(current + 1); });
  select.addEventListener("change", function () { show(parseInt(select.value, 10)); });
  notesBtn.addEventListener("click", function () {
    drawer.hidden = !drawer.hidden;
    notesBtn.setAttribute("aria-pressed", String(!drawer.hidden));
    fit();
  });
  printBtn.addEventListener("click", function () {
    var on = root.classList.toggle("print-all");
    printBtn.setAttribute("aria-pressed", String(on));
    fit();
  });
  document.addEventListener("keydown", function (e) {
    if (e.target && (e.target.tagName === "SELECT" || e.target.tagName === "INPUT")) { return; }
    if (e.key === "ArrowRight" || e.key === "PageDown") { show(current + 1); }
    if (e.key === "ArrowLeft" || e.key === "PageUp") { show(current - 1); }
  });
  if (window.ResizeObserver) { new ResizeObserver(fit).observe(viewport); } else { window.addEventListener("resize", fit); }
  show(0);
  fit();
})();
