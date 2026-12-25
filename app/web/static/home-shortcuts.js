/* «میان‌بر» on the home page: a switch or an arrow in its window is saved at once, and the tiles behind it follow. The
   rows are the order: the tiles stand as the rows that are on. A change that was not saved goes back. */
(function (root) {
  "use strict";

  var doc = root.document;
  var form = doc.querySelector("[data-home-shortcuts]");
  if (!form) return;
  var FAILED = "ذخیره نشد؛ دوباره تلاش کنید.";
  var list = form.querySelector("[data-shortcut-list]");
  var problem = form.querySelector("[data-shortcut-problem]");
  var most = Number(form.dataset.max);
  var tiles = "";
  var turn = Promise.resolve();
  var asked = 0;

  function rows() { return Array.prototype.slice.call(list.children); }
  function box(row) { return row.querySelector("input"); }
  function chosen() { return rows().filter(function (row) { return box(row).checked; }); }
  function snapshot() { return { rows: rows(), on: chosen() }; }

  /** How everything stood at the last save. */
  var saved = snapshot();

  /** Arrows only where there is somewhere to go, and no switch to turn on past the limit. */
  function dress() {
    var on = chosen();
    rows().forEach(function (row) {
      var at = on.indexOf(row);
      box(row).disabled = at === -1 && on.length >= most;
      row.querySelector("[data-shortcut-moves]").hidden = at === -1;
      row.querySelector('[data-step="-1"]').disabled = at === 0;
      row.querySelector('[data-step="1"]').disabled = at === on.length - 1;
    });
  }

  function goBack() {
    saved.rows.forEach(function (row) {
      list.append(row);
      box(row).checked = saved.on.indexOf(row) !== -1;
    });
    dress();
  }

  function showTiles() {
    var old = doc.querySelector("[data-shortcut-tiles]");
    if (old && tiles) old.outerHTML = tiles;
  }

  function send(body) {
    return root.fetch(form.action, { method: "POST", body: body, credentials: "same-origin", redirect: "manual" })
      .then(function (answer) {
        return answer.text().then(function (text) {
          if (!answer.ok) throw new Error(answer.status === 400 ? text : FAILED);
          return text;
        });
      });
  }

  /** One request at a time, so the last change is also the last one stored. */
  function save() {
    var now = snapshot(), body = new FormData(form), mine = asked += 1;
    problem.hidden = true;
    turn = turn.then(function () { return send(body); }).then(function (text) {
      saved = now;
      tiles = text;
      showTiles();
    }).catch(function (error) {
      // A later change is already on its way and answers for the list.
      if (mine !== asked) return;
      goBack();
      problem.lastElementChild.textContent = error instanceof TypeError ? FAILED : error.message;
      problem.hidden = false;
      problem.scrollIntoView({ block: "nearest" });
    });
  }

  function move(row, step) {
    var on = chosen(), other = on[on.indexOf(row) + step];
    if (!other) return false;
    if (step < 0) other.before(row); else other.after(row);
    dress();
    return true;
  }

  form.addEventListener("submit", function (event) { event.preventDefault(); });
  form.addEventListener("change", function () { dress(); save(); });
  form.addEventListener("click", function (event) {
    var button = event.target.closest("[data-step]"), row = button && button.closest("[data-shortcut-row]");
    if (!row || !move(row, Number(button.dataset.step))) return;
    // Moving a node drops its focus, and at the end of the list the pressed arrow is off.
    (button.disabled ? row.querySelector("[data-step]:not(:disabled)") : button).focus({ preventScroll: true });
    row.scrollIntoView({ block: "nearest" });
    save();
  });
  // The page fills itself after it is shown; a body that was asked for before a change still has the former tiles.
  doc.addEventListener("panel-widgets-ready", showTiles);
  dress();
})(window);
