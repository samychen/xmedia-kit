export var $ = function (id) { return document.getElementById(id); };




export function log(msg, cls) {
  var el = document.createElement("div");
  if (cls) el.className = cls;
  el.textContent = msg;
  $("log").appendChild(el);
  $("log").scrollTop = $("log").scrollHeight;
}

var noticeTimer = null;
export function notice(msg, cls) {
  var el = $("tl-hint");
  if (!el) return;
  if (el.dataset.originalHint == null) el.dataset.originalHint = el.textContent;
  el.textContent = msg;
  el.className = "tl-hint tl-notice" + (cls ? " " + cls : "");
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(function () {
    el.textContent = el.dataset.originalHint;
    el.className = "tl-hint";
  }, 4000);
}










export function escHtml(s) {
  return String(s == null ? "" : s).replace(/&/g, "&amp;")
      .replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}
