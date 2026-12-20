/* Site-wide behaviour. base.html loads this on every page, after Bootstrap. */
(function () {
  "use strict";

  var LOCK_RESET_MS = 30000; // safety net: locked buttons come back after 30 s

  // ---------------------------------------------------------------------------
  // Success and info messages close themselves after a few seconds
  // ---------------------------------------------------------------------------
  function initAutoDismiss() {
    document.querySelectorAll("[data-auto-dismiss]").forEach(function (alertEl) {
      var delay = parseInt(alertEl.dataset.autoDismiss, 10) || 6000;
      setTimeout(function () {
        if (window.bootstrap && document.body.contains(alertEl)) {
          bootstrap.Alert.getOrCreateInstance(alertEl).close();
        }
      }, delay);
    });
  }

  // ---------------------------------------------------------------------------
  // Forms
  //   <form data-confirm="Delete this record?">  asks before submitting
  //   <form data-no-lock>                        opts out of the double-submit lock
  // ---------------------------------------------------------------------------
  var SUBMIT_BUTTONS = 'button[type="submit"], button:not([type]), input[type="submit"]';

  function lockButtons(form, submitter) {
    var buttons = Array.prototype.slice.call(form.querySelectorAll(SUBMIT_BUTTONS));
    if (submitter && buttons.indexOf(submitter) === -1) {
      buttons.push(submitter);
    }
    buttons.forEach(function (button) {
      if (button.disabled) { return; }
      button.disabled = true;
      button.setAttribute("data-locked", "1");
    });
    if (submitter) { submitter.setAttribute("aria-busy", "true"); }
  }

  function unlockButtons() {
    document.querySelectorAll("[data-locked]").forEach(function (button) {
      button.disabled = false;
      button.removeAttribute("data-locked");
      button.removeAttribute("aria-busy");
    });
  }

  document.addEventListener("submit", function (event) {
    var form = event.target;
    if (!form || form.tagName !== "FORM") { return; }

    var message = form.dataset.confirm;
    if (message && !window.confirm(message)) {
      event.preventDefault();
      return;
    }

    // Searches and filters (GET) are safe to repeat; only lock forms that change data
    var method = (form.getAttribute("method") || "get").toLowerCase();
    if (method === "get" || form.hasAttribute("data-no-lock")) { return; }

    var submitter = event.submitter || null;

    // Disable after the browser has read the form. A disabled button is left out of
    // the submitted data, which would lose the Approve / Reject value on the leave review page.
    setTimeout(function () {
      if (event.defaultPrevented) { return; }
      lockButtons(form, submitter);
      setTimeout(unlockButtons, LOCK_RESET_MS);
    }, 0);
  });

  // The Back button can restore a page from cache with its buttons still disabled
  window.addEventListener("pageshow", function (event) {
    if (event.persisted) { unlockButtons(); }
  });

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initAutoDismiss);
  } else {
    initAutoDismiss();
  }
})();