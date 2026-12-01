// Quick search dialog (Ctrl+K / Cmd+K). Without JavaScript the header link opens /search/.
(function () {
  var dialog = document.getElementById('search-dialog');
  var opener = document.getElementById('search-open');
  if (!dialog || !opener || typeof dialog.showModal !== 'function') return;
  var form = dialog.querySelector('form');
  var input = document.getElementById('search-input');
  var live = document.getElementById('search-live');
  var start = document.getElementById('search-start');  // shortcuts shown before anything is typed
  var timer = null;
  var request = null;
  var active = -1;

  // The per-row Edit link is reached with Ctrl/Cmd+Enter, so arrows skip it.
  function links() { return (start.hidden ? live : start).querySelectorAll('.search-results a:not(.result-edit)'); }

  function highlight(index) {
    var items = links();
    if (!items.length) { active = -1; return; }
    active = (index + items.length) % items.length;
    items.forEach(function (item, position) { item.classList.toggle('is-active', position === active); });
    items[active].scrollIntoView({block: 'nearest'});
  }

  function run() {
    var query = input.value.trim();
    if (request) request.abort();  // an older, slower response must not replace a newer one
    active = -1;
    if (!query) { live.textContent = ''; live.removeAttribute('aria-busy'); start.hidden = false; return; }
    request = new AbortController();
    live.setAttribute('aria-busy', 'true');
    if (!live.textContent.trim()) { start.hidden = true; live.innerHTML = '<p class="search-empty muted">Searching…</p>'; }
    fetch(form.action + '?panel=1&q=' + encodeURIComponent(query), {signal: request.signal})
      .then(function (response) {
        if (response.redirected || !response.ok) throw new Error('search unavailable');
        return response.text();
      })
      .then(function (html) { start.hidden = true; live.innerHTML = html; live.removeAttribute('aria-busy'); highlight(0); })
      .catch(function (error) {
        if (error.name === 'AbortError') return;
        live.removeAttribute('aria-busy');
        start.hidden = true;
        live.textContent = 'Search is unavailable. Press Enter to open the search page.';
      });
  }

  function open() {
    if (!dialog.open) dialog.showModal();
    input.select();
  }

  opener.addEventListener('click', function (event) { event.preventDefault(); open(); });
  document.getElementById('search-close').addEventListener('click', function () { dialog.close(); });
  document.addEventListener('keydown', function (event) {
    if ((event.ctrlKey || event.metaKey) && !event.altKey && event.key.toLowerCase() === 'k') {
      event.preventDefault();
      open();
    }
  });
  input.addEventListener('input', function () {
    clearTimeout(timer);
    active = -1;
    timer = setTimeout(run, 150);
  });
  input.addEventListener('keydown', function (event) {
    if (event.key === 'Escape') {
      // A search field would use the first Escape to clear its text and leave the dialog open.
      event.preventDefault();
      dialog.close();
    } else if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      highlight(active + (event.key === 'ArrowDown' ? 1 : -1));
    } else if (event.key === 'Enter' && active >= 0 && links()[active]) {
      event.preventDefault();
      var chosen = links()[active];
      window.location.href = (event.ctrlKey || event.metaKey) && chosen.dataset.edit ? chosen.dataset.edit : chosen.href;
    }
  });

  if (/Mac|iPhone|iPad/.test(navigator.platform)) {
    var hint = opener.querySelector('kbd');
    if (hint) hint.textContent = '⌘ K';
    dialog.querySelectorAll('.mod-key').forEach(function (key) { key.textContent = '⌘'; });
  }
})();
