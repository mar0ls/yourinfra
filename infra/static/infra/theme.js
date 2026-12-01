// Runs before the page is painted, so a chosen theme never flashes the other one.
(function () {
  var root = document.documentElement;
  root.classList.add('js');
  try {
    var theme = localStorage.getItem('theme');
    if (theme === 'light' || theme === 'dark') root.dataset.theme = theme;
  } catch (error) { /* storage can be blocked; the system theme still applies */ }
})();
