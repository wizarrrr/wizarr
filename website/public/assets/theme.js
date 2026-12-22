/* Sets the theme before the first paint: the saved choice, or the system. */
(function () {
  var saved = null;
  try { saved = localStorage.getItem('wizarr-theme'); } catch (e) {}
  if (saved === 'light' || saved === 'dark') document.documentElement.dataset.theme = saved;
})();
