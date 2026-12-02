// Runs before the page is painted, so a chosen theme never flashes the other one.
(function () {
  var root = document.documentElement;
  root.classList.add('js');
  // If the main script cannot be loaded, the menu button would do nothing; leave the links in the page flow instead.
  document.addEventListener('error', function (event) {
    if (event.target.tagName === 'SCRIPT' && event.target.hasAttribute('data-enhance')) root.classList.remove('js');
  }, true);
  try {
    var theme = localStorage.getItem('theme');
    if (theme === 'light' || theme === 'dark') root.dataset.theme = theme;
  } catch (error) { /* storage can be blocked; the system theme still applies */ }
})();
