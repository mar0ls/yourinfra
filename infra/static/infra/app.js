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

  // The login for SSH and RDP stays in this browser; without one, a program uses the local account name.
  var login = document.querySelector('[data-login]');
  if (login) {
    var key = 'login-' + login.dataset.login;
    var ssh = document.querySelector('[data-ssh]');
    var rdp = document.querySelector('[data-rdp]');
    var file = rdp.getAttribute('href');
    var apply = function () {
      var name = login.value.trim();
      // A leading dash would reach the SSH program as an option.
      var safe = /^\w[\w.-]*$/.test(name) ? name + '@' : '';
      ssh.setAttribute('href', 'ssh://' + safe + ssh.dataset.ssh);
      rdp.setAttribute('href', name ? file + '?user=' + encodeURIComponent(name) : file);
      try { localStorage.setItem(key, name); } catch (error) { /* used on this page only */ }
    };
    try { login.value = localStorage.getItem(key) || ''; } catch (error) { /* starts empty */ }
    login.addEventListener('input', apply);
    apply();
  }

  // A second tap on Save while the first request is still on its way would be refused as a conflict.
  document.addEventListener('submit', function (event) {
    var form = event.target;
    if (event.defaultPrevented || form.method.toLowerCase() !== 'post') return;
    if (form.dataset.sending) { event.preventDefault(); return; }
    form.dataset.sending = '1';
    var submitter = event.submitter;
    if (submitter && submitter.name) {
      // A disabled button is not submitted, so its value travels in a hidden copy.
      var copy = document.createElement('input');
      copy.type = 'hidden';
      copy.name = submitter.name;
      copy.value = submitter.value;
      copy.dataset.submitterCopy = '';
      form.appendChild(copy);
    }
    setTimeout(function () {
      form.querySelectorAll('button:not([disabled])').forEach(function (button) {
        button.disabled = true;
        button.dataset.sendingDisabled = '';
      });
    }, 0);
  });
  window.addEventListener('pageshow', function () {
    document.querySelectorAll('form[data-sending]').forEach(function (form) {
      delete form.dataset.sending;
      form.querySelectorAll('[data-submitter-copy]').forEach(function (copy) { copy.remove(); });
      form.querySelectorAll('button[data-sending-disabled]').forEach(function (button) {
        button.disabled = false;
        delete button.dataset.sendingDisabled;
      });
    });
  });

  // After a refused save, show the first field that needs attention rather than the top of a long form.
  var invalid = document.querySelector('.field-invalid input, .field-invalid select, .field-invalid textarea');
  if (invalid) {
    invalid.scrollIntoView({block: 'center'});
    invalid.focus({preventScroll: true});
  }

  var guarded = document.querySelector('form[data-unsaved-warning]');
  if (guarded) {
    var dirty = false;
    guarded.addEventListener('input', function () { dirty = true; });
    guarded.addEventListener('submit', function () { dirty = false; });
    window.addEventListener('beforeunload', function (event) {
      if (dirty) { event.preventDefault(); event.returnValue = ''; }
    });
  }
})();
