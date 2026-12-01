/* Pull down to close a bottom sheet, shared by the app's panels and the demo.

   The pull starts whenever a finger moves down while the sheet is scrolled to
   the top, also partway through a scroll that has just reached the top, so it
   feels like scrolling past the top. The sheet follows the finger (with a
   little weight past a third of its height). Let go far enough, or flick it,
   and `onClose(offset, velocity)` runs so the caller can finish the close from
   where the finger left it; otherwise the sheet springs back. */
"use strict";

window.Fanlight = window.Fanlight || {};

window.Fanlight.pullToClose = function pullToClose(sheet, options) {
  const scrim = options.scrim || null;
  const onClose = options.onClose;
  const tuning = { distance: 0.22, minDistance: 90, flick: 0.5, flickDistance: 24, ...(options.tuning || {}) };
  let touch = null;

  const offsetFor = (pulled) => {
    const knee = sheet.offsetHeight * 0.35;
    return pulled <= knee ? pulled : knee + (pulled - knee) * 0.75;
  };

  sheet.addEventListener("touchstart", (event) => {
    if (event.touches.length !== 1 || (options.canStart && !options.canStart())) { touch = null; return; }
    touch = { origin: null, lastY: event.touches[0].clientY, lastT: performance.now(), velocity: 0, offset: 0 };
  }, { passive: true });

  sheet.addEventListener("touchmove", (event) => {
    if (!touch || event.touches.length !== 1) return;
    const y = event.touches[0].clientY;
    const now = performance.now();
    const dt = Math.max(now - touch.lastT, 1);
    const step = y - touch.lastY;
    if (touch.origin === null) {
      // Not pulling yet: start only when moving down with the content at the top.
      if (step > 0 && sheet.scrollTop <= 0) {
        touch.origin = y - step;
        sheet.style.transition = "none";
        sheet.style.animation = "none";
        if (scrim) scrim.style.transition = "none";
        sheet.classList.add("pulling");
      } else {
        touch.lastY = y;
        touch.lastT = now;
        return;
      }
    }
    event.preventDefault(); // the sheet moves instead of the content
    touch.velocity = 0.7 * (step / dt) + 0.3 * touch.velocity;
    touch.lastY = y;
    touch.lastT = now;
    touch.offset = offsetFor(Math.max(y - touch.origin, 0));
    sheet.style.transform = `translateY(${touch.offset}px)`;
    if (scrim) scrim.style.opacity = String(1 - Math.min(touch.offset / sheet.offsetHeight, 1) * 0.85);
  }, { passive: false });

  const release = () => {
    if (!touch) return;
    const { origin, offset } = touch;
    // A finger that stopped before lifting has no flick left in it.
    const velocity = performance.now() - touch.lastT > 80 ? 0 : touch.velocity;
    touch = null;
    if (origin === null) return;
    sheet.classList.remove("pulling");
    const far = offset > Math.max(tuning.minDistance, sheet.offsetHeight * tuning.distance);
    const flicked = velocity > tuning.flick && offset > tuning.flickDistance;
    if (far || flicked) {
      sheet.style.transition = "";
      if (scrim) scrim.style.transition = "";
      onClose(offset, velocity);
      return;
    }
    sheet.style.transition = "transform 320ms cubic-bezier(0.2, 0.9, 0.25, 1)";
    sheet.style.transform = "translateY(0px)";
    if (scrim) { scrim.style.transition = "opacity 320ms"; scrim.style.opacity = ""; }
    setTimeout(() => {
      if (sheet.classList.contains("pulling")) return; // a new pull has started
      sheet.style.transition = "";
      sheet.style.transform = "";
      if (scrim) scrim.style.transition = "";
    }, 340);
  };
  sheet.addEventListener("touchend", release);
  sheet.addEventListener("touchcancel", release);
};

/* How long the rest of a close should take, so a flick finishes as fast as it was thrown. */
window.Fanlight.closeDuration = function closeDuration(remaining, velocity) {
  return Math.round(Math.min(Math.max(remaining / Math.max(velocity, 1.6), 140), 280));
};
