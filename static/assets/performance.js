// Chart notes on phones and tablets: a tap opens one, and a tap on it or
// anywhere else closes it. iOS keeps :hover and :focus on the last thing
// tapped, so neither can close a note there. performance.css shows .open only
// where notes open in the page; with a mouse on a wide screen it uses :hover.
(function () {
  "use strict";
  var open = null;
  function set(host) {
    if (open) open.classList.remove("open");
    open = host;
    if (open) open.classList.add("open");
  }
  var hosts = Array.prototype.filter.call(document.querySelectorAll('[tabindex="0"]'), function (el) {
    return el.querySelector(".tip");
  });
  hosts.forEach(function (host) {
    host.addEventListener("click", function () {
      set(open === host ? null : host);
    });
  });
  // pointerup, because iOS sends no click for a tap on plain text, and because
  // a scroll ends in pointercancel instead, which must not close the note.
  document.addEventListener("pointerup", function (e) {
    if (open && !hosts.some(function (host) { return host.contains(e.target); })) set(null);
  });
})();
