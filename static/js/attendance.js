/* Attendance pages. Each part runs only when its elements exist, so one file
   serves the dashboard, the attendance list and the manual-entry form. */
(function () {
  "use strict";

  function ready(callback) {
    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", callback);
    } else {
      callback();
    }
  }

  function pad(number) {
    return (number < 10 ? "0" : "") + number;
  }

  // "2026-12-13 19:07:12" -> milliseconds. The parts are read as plain numbers,
  // so the browser's own time zone never changes the result.
  var STAMP = /^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})(?::(\d{2}))?$/;

  function parseStamp(text) {
    var match = STAMP.exec((text || "").trim());
    if (!match) { return null; }
    return Date.UTC(+match[1], +match[2] - 1, +match[3], +match[4], +match[5], +(match[6] || 0));
  }

  // ---------------------------------------------------------------------------
  // "Today" card: a live clock and the time worked so far.
  // The server prints its own local time in data-now when the page is built, and the
  // clock counts forward from it, so it matches the time the server records for a
  // check-in even when the computer is set to another time zone.
  //   <span data-live-clock data-now="2026-12-13 19:07:12"></span>
  //   <span data-worked-since="2026-12-13 09:30:00" hidden></span>
  // ---------------------------------------------------------------------------
  function initPunchCard() {
    var anchor = document.querySelector("[data-now]");
    var serverNow = anchor ? parseStamp(anchor.getAttribute("data-now")) : null;
    if (serverNow === null) { return; }

    var loadedAt = Date.now();
    var clocks = document.querySelectorAll("[data-live-clock]");
    var timers = document.querySelectorAll("[data-worked-since]");
    var DAY = 86400000;

    function render() {
      var now = serverNow + (Date.now() - loadedAt);
      var moment = new Date(now); // read with getUTC*: these are the server's wall-clock numbers
      var text = pad(moment.getUTCHours()) + ":" + pad(moment.getUTCMinutes()) + ":" + pad(moment.getUTCSeconds());
      clocks.forEach(function (el) { el.textContent = text; });

      timers.forEach(function (el) {
        var since = parseStamp(el.getAttribute("data-worked-since"));
        // Hidden when the check-in is unreadable, in the future, or on an earlier day
        // (the page was left open past midnight)
        if (since === null || since > now || Math.floor(since / DAY) !== Math.floor(now / DAY)) {
          el.hidden = true;
          return;
        }
        var minutes = Math.floor((now - since) / 60000);
        el.textContent = "(" + Math.floor(minutes / 60) + "h " + pad(minutes % 60) + "m so far)";
        el.hidden = false;
      });
    }

    render();
    setInterval(render, 1000);
  }

  // ---------------------------------------------------------------------------
  // Manual-entry form: absent / on-leave days have no times, and a live
  // "time worked" line. The server validates everything again.
  // ---------------------------------------------------------------------------
  function initEntryForm() {
    var preview = document.getElementById("hours-preview");
    var status = document.getElementById("id_status");
    var checkIn = document.getElementById("id_check_in");
    var checkOut = document.getElementById("id_check_out");
    if (!preview || !status || !checkIn || !checkOut) { return; }

    function toMinutes(value) {
      var match = /^(\d{1,2}):(\d{2})/.exec(value || "");
      return match ? parseInt(match[1], 10) * 60 + parseInt(match[2], 10) : null;
    }

    function say(text, isProblem) {
      preview.textContent = text;
      preview.classList.toggle("text-danger", isProblem);
      preview.classList.toggle("text-body-secondary", !isProblem);
    }

    function update() {
      var noTimes = status.value === "absent" || status.value === "on_leave";
      // Disabled boxes are not submitted, which is what absent and on-leave days need
      checkIn.disabled = noTimes;
      checkOut.disabled = noTimes;

      if (noTimes) {
        say("Absent and on-leave days have no check-in or check-out times.", false);
        return;
      }

      var start = toMinutes(checkIn.value);
      var end = toMinutes(checkOut.value);
      if (start === null || end === null) { say("", false); return; }
      if (end <= start) { say("Check-out must be later than check-in.", true); return; }

      var minutes = end - start;
      say("Time worked: " + Math.floor(minutes / 60) + "h " + pad(minutes % 60) + "m", false);
    }

    [status, checkIn, checkOut].forEach(function (input) {
      input.addEventListener("input", update);
      input.addEventListener("change", update);
    });
    update();
  }

  // ---------------------------------------------------------------------------
  // List filters: the date pickers cannot be set to a reversed range
  // ---------------------------------------------------------------------------
  function initDateRange() {
    var from = document.getElementById("id_date_from");
    var to = document.getElementById("id_date_to");
    if (!from || !to) { return; }

    function limit(input, attribute, value) {
      if (value) { input.setAttribute(attribute, value); } else { input.removeAttribute(attribute); }
    }

    function sync() {
      limit(to, "min", from.value);
      limit(from, "max", to.value);
    }

    from.addEventListener("change", sync);
    to.addEventListener("change", sync);
    sync();
  }

  // ---------------------------------------------------------------------------
  // "Mark absentees" dialog: say so before submitting if the day is a weekend
  // (the server refuses weekends as well)
  // ---------------------------------------------------------------------------
  function initAbsenteesDialog() {
    var input = document.getElementById("absentees-date");
    if (!input) { return; }

    function check() {
      var stamp = input.value ? parseStamp(input.value + " 00:00:00") : null;
      var weekday = stamp === null ? null : new Date(stamp).getUTCDay();
      var isWeekend = weekday === 0 || weekday === 6;
      input.setCustomValidity(
        isWeekend ? "That day is a weekend, so there is nothing to mark. Choose a weekday." : ""
      );
    }

    input.addEventListener("input", check);
    input.addEventListener("change", check);
    check();
  }

  ready(function () {
    initPunchCard();
    initEntryForm();
    initDateRange();
    initAbsenteesDialog();
  });
})();