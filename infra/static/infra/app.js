// Navigation drawer, theme switch and copy buttons.
(function () {
  var root = document.documentElement;
  var menu = document.getElementById('menu-toggle');
  var sidebar = document.getElementById('sidebar');
  var scrim = document.getElementById('scrim');

  function setMenu(open) {
    root.classList.toggle('menu-open', open);
    menu.setAttribute('aria-expanded', open ? 'true' : 'false');
    scrim.hidden = !open;
    if (open) sidebar.querySelector('a').focus();
  }

  if (menu && sidebar && scrim) {
    menu.addEventListener('click', function () { setMenu(!root.classList.contains('menu-open')); });
    scrim.addEventListener('click', function () { setMenu(false); });
    document.addEventListener('keydown', function (event) {
      if (event.key === 'Escape' && root.classList.contains('menu-open')) { setMenu(false); menu.focus(); }
    });
    // Widening the window must not leave the page behind a scrim.
    window.matchMedia('(min-width: 60.01rem)').addEventListener('change', function () { setMenu(false); });
  }

  var themeButton = document.getElementById('theme-toggle');
  if (themeButton) {
    var label = document.getElementById('theme-label');
    var names = {system: 'Theme: system', light: 'Theme: light', dark: 'Theme: dark'};
    var show = function () { label.textContent = names[root.dataset.theme || 'system']; };
    show();
    themeButton.addEventListener('click', function () {
      var order = ['system', 'light', 'dark'];
      var next = order[(order.indexOf(root.dataset.theme || 'system') + 1) % order.length];
      if (next === 'system') delete root.dataset.theme; else root.dataset.theme = next;
      try { localStorage.setItem('theme', next); } catch (error) { /* applies to this page only */ }
      show();
    });
  }

  // The clipboard is only available over HTTPS or on localhost, so buttons stay hidden elsewhere.
  if (navigator.clipboard && window.isSecureContext) {
    root.classList.add('can-copy');
    document.addEventListener('click', function (event) {
      var button = event.target.closest('[data-copy]');
      if (!button) return;
      navigator.clipboard.writeText(button.dataset.copy).then(function () {
        button.classList.add('copied');
        document.getElementById('copy-status').textContent = 'Copied ' + button.dataset.copy;
        setTimeout(function () { button.classList.remove('copied'); }, 1500);
      });
    });
    var status = document.createElement('p');
    status.id = 'copy-status';
    status.className = 'visually-hidden';
    status.setAttribute('role', 'status');
    document.body.appendChild(status);
  }

  document.addEventListener('click', function (event) {
    if (event.target.closest('[data-print]')) window.print();
  });
})();
