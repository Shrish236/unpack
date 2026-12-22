// Sets the theme before the first paint, so there is no flash.
try {
  var t = localStorage.getItem("unpack-theme");
  if (t !== "light" && t !== "dark") t = matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  document.documentElement.dataset.theme = t;
} catch (e) {}
