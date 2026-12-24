// The lesson videos. Each card is a plain link to YouTube and stays that without JS. Here a
// click opens the player over the page, so nothing is requested from YouTube before it. A
// phone held upright gets the tall cut and every other screen the wide one. Both cuts have the
// same timing, so turning the phone swaps them at the same second. Styles: lesson.css.
(function () {
  "use strict";
  var host = "https://www.youtube-nocookie.com";
  var upright = matchMedia("(orientation: portrait) and (max-width: 640px)");
  if (!window.HTMLDialogElement) return;

  var box, title, steps, frame, player, lesson, at, state, listening;

  function build() {
    box = document.createElement("dialog");
    box.className = "lesson-box";
    box.setAttribute("aria-labelledby", "lesson-box-title");
    box.innerHTML =
      '<div class="lesson-bar"><h2 id="lesson-box-title"></h2><a class="lesson-steps"></a>' +
      '<button type="button" class="lesson-close" autofocus aria-label="Close the video">' +
      '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" aria-hidden="true"><path d="M6 6l12 12M18 6 6 18"/></svg>' +
      '</button></div><div class="lesson-frame"></div>';
    title = box.querySelector("h2");
    steps = box.querySelector(".lesson-steps");
    frame = box.querySelector(".lesson-frame");
    box.querySelector(".lesson-close").addEventListener("click", function () { box.close(); });
    // A click on the dialog itself is one outside its content.
    box.addEventListener("click", function (e) { if (e.target === box) box.close(); });
    box.addEventListener("close", function () {
      clearInterval(listening);
      frame.textContent = "";
      player = lesson = null;
    });
    document.body.appendChild(box);
  }

  function cut() {
    return upright.matches && lesson.tall ? lesson.tall : lesson.wide;
  }

  function say(message) {
    if (player && player.contentWindow) player.contentWindow.postMessage(JSON.stringify(message), host);
  }

  function open(link) {
    if (!box) build();
    lesson = { wide: link.dataset.wide, tall: link.dataset.tall };
    at = 0;
    state = null;
    title.textContent = link.dataset.title;
    steps.hidden = !link.dataset.steps;
    if (link.dataset.steps) {
      steps.href = link.dataset.steps;
      steps.textContent = link.dataset.stepsLabel;
    }
    box.classList.toggle("has-tall", !!lesson.tall);
    player = document.createElement("iframe");
    player.title = link.dataset.title;
    player.allow = "autoplay; encrypted-media; fullscreen; picture-in-picture";
    player.allowFullscreen = true;
    // YouTube refuses to play when it can't see which site embeds it.
    player.referrerPolicy = "strict-origin-when-cross-origin";
    player.src = host + "/embed/" + cut() + "?autoplay=1&playsinline=1&rel=0&enablejsapi=1&origin=" + encodeURIComponent(location.origin);
    frame.appendChild(player);
    box.showModal();
    // The player tells its time only to a page that asked, and it can miss an early question.
    listening = setInterval(function () { say({ event: "listening", id: "lesson", channel: "widget" }); }, 500);
  }

  addEventListener("message", function (e) {
    if (!player || e.source !== player.contentWindow || e.origin !== host) return;
    var info;
    try { info = JSON.parse(e.data).info; } catch (err) { return; }
    if (!info) return;
    clearInterval(listening);
    if (typeof info.currentTime === "number") at = info.currentTime;
    if (typeof info.playerState === "number") state = info.playerState;
  });

  upright.addEventListener("change", function () {
    // Without an answer from the player there is no place to go on from, so it plays on as it is.
    if (!player || !lesson.tall || state === null) return;
    var paused = state === 2 || state === 0;
    say({ event: "command", func: paused ? "cueVideoById" : "loadVideoById", args: [cut(), state === 0 ? 0 : at] });
  });

  document.querySelectorAll("a.lesson").forEach(function (link) {
    link.setAttribute("aria-haspopup", "dialog");
    link.addEventListener("click", function (e) {
      // Leave "open in a new tab" to the browser.
      if (e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
      e.preventDefault();
      open(link);
    });
  });
})();
