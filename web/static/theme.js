// Applies the saved light/dark theme before the page draws (S04-04), so there's no white flash.
// Loaded in <head>, before the stylesheet. Dark unless this device chose light; any storage error
// (private mode, storage switched off) falls back to dark. app.js holds the switch itself.
(function () {
  var theme = "dark";
  try {
    var saved = localStorage.getItem("pimon.theme");
    if (saved === "light" || saved === "dark") theme = saved;
  } catch (e) { /* storage off: dark */ }
  document.documentElement.setAttribute("data-theme", theme);
  var meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.setAttribute("content", theme === "light" ? "#f4f6fa" : "#0f172a");
})();
