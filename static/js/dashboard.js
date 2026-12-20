/* Dashboard: keeps the numbers from going stale.
   The page is a snapshot of the moment it loaded. It reloads itself when you come
   back to the tab after a while, or when the date has changed, and an "Updated ..."
   line with a Refresh button shows how old the numbers are. */
(function () {
  "use strict";

  var STALE_AFTER_MS = 5 * 60 * 1000;   // away from the tab this long: reload on return
  var BACK_BUTTON_MS = 60 * 1000;       // page restored from the back/forward cache
  var CHECK_EVERY_MS = 30 * 1000;

  var loadedAt = Date.now();
  var loadedDay = new Date().toDateString();
  var hiddenAt = null;
  var label = null;

  function reload() {
    window.location.reload();
  }

  // Never reload under someone who is typing or has a dialog open
  function isBusy() {
    var active = document.activeElement;
    var typing = active && /^(INPUT|TEXTAREA|SELECT)$/.test(active.tagName);
    return Boolean(typing || document.querySelector(".modal.show"));
  }

  function isNewDay() {
    return new Date().toDateString() !== loadedDay;
  }

  function ageText() {
    var minutes = Math.floor((Date.now() - loadedAt) / 60000);
    if (minutes < 1) { return "Updated just now"; }
    if (minutes < 60) { return "Updated " + minutes + " min ago"; }
    return "Updated " + Math.floor(minutes / 60) + " h ago";
  }

  function refreshLabel() {
    if (label) { label.textContent = ageText(); }
  }

  function addUpdatedLine() {
    var host = document.querySelector(".page-header > div");
    if (!host) { return; }

    var line = document.createElement("div");
    line.className = "small text-body-secondary mt-1 no-print";

    label = document.createElement("span");
    line.appendChild(label);

    var button = document.createElement("button");
    button.type = "button";
    button.className = "btn btn-link btn-sm p-0 ms-2 align-baseline";
    button.textContent = "Refresh";
    button.setAttribute("aria-label", "Refresh the dashboard");
    button.addEventListener("click", reload);
    line.appendChild(button);

    host.appendChild(line);
    refreshLabel();
  }

  document.addEventListener("visibilitychange", function () {
    if (document.visibilityState === "hidden") {
      hiddenAt = Date.now();
      return;
    }
    var away = hiddenAt === null ? 0 : Date.now() - hiddenAt;
    hiddenAt = null;

    if ((away >= STALE_AFTER_MS || isNewDay()) && !isBusy()) {
      reload();
      return;
    }
    refreshLabel();
  });

  // Back button: the cached copy may show numbers from before a check-in or approval
  window.addEventListener("pageshow", function (event) {
    if (event.persisted && Date.now() - loadedAt >= BACK_BUTTON_MS) {
      reload();
    }
  });

  // A dashboard left open overnight switches to the new day by itself
  setInterval(function () {
    if (document.visibilityState !== "visible") { return; }
    if (isNewDay() && !isBusy()) {
      reload();
      return;
    }
    refreshLabel();
  }, CHECK_EVERY_MS);

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", addUpdatedLine);
  } else {
    addUpdatedLine();
  }
})();