/* Sets the theme before first paint (no inline scripts under the CSP).
   Order: ?theme=light|dark (not saved), then the saved choice, then the OS preference (prefers-color-scheme). */
(function () {
  var theme = null;
  try {
    var q = new URLSearchParams(location.search).get("theme");
    if (q === "light" || q === "dark") theme = q;
  } catch (e) { /* old browser */ }
  if (!theme) {
    try {
      var saved = window.localStorage.getItem("nsetrader.theme");
      if (saved === "light" || saved === "dark") theme = saved;
    } catch (e) { /* storage blocked: fall through to the OS preference */ }
  }
  if (!theme) {
    try {
      theme = window.matchMedia && window.matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark";
    } catch (e) { theme = "dark"; }
  }
  document.documentElement.setAttribute("data-theme", theme);
})();
