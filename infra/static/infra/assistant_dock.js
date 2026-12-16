// Side panel with the assistant. Without JavaScript the sidebar link opens the full page.
(function () {
  var toggle = document.getElementById('assistant-dock-toggle');
  var dock = document.getElementById('assistant-dock');
  var closeBtn = document.getElementById('assistant-dock-close');
  var content = document.getElementById('assistant-dock-content');
  if (!toggle || !dock || !content) return;
  var url = toggle.dataset.url;
  var loaded = false;

  function showError(message) {
    content.innerHTML = '<p class="error" role="alert"></p>';
    content.firstElementChild.textContent = message;
  }

  function exchange(request, failure) {
    content.setAttribute('aria-busy', 'true');
    if (!content.firstElementChild) content.innerHTML = '<p class="muted" role="status">Loading…</p>';
    return request
      .then(function (response) {
        if (response.redirected) throw new Error('Your session has ended. Reload the page and sign in again.');
        // 400 and 409 are the assistant explaining what was wrong; anything else is not its markup.
        if (!response.ok && response.status !== 400 && response.status !== 409) throw new Error(failure);
        return response.text();
      })
      .then(function (html) {
        content.innerHTML = html;
        loaded = true;
        // Show the last question and its answer, not wherever the previous one was scrolled to.
        var questions = content.querySelectorAll('.msg-user');
        var target = content.querySelector('.composer-wrap [role=alert]') || questions[questions.length - 1];
        if (target) target.scrollIntoView({block: 'start'});
      })
      .catch(function (error) { loaded = false; showError(error instanceof TypeError ? failure : error.message); })
      .finally(function () { content.removeAttribute('aria-busy'); });
  }

  function setOpen(open) {
    dock.classList.toggle('is-open', open);
    dock.setAttribute('aria-hidden', open ? 'false' : 'true');
    toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
    if (open) {
      if (!loaded) exchange(fetch(url + '?panel=1', {headers: {'X-Requested-With': 'fetch'}}), 'Could not load the assistant.');
      closeBtn.focus();
    } else {
      toggle.focus();
    }
  }

  toggle.addEventListener('click', function () { setOpen(!dock.classList.contains('is-open')); });
  closeBtn.addEventListener('click', function () { setOpen(false); });
  document.addEventListener('keydown', function (event) {
    if (event.key === 'Escape' && dock.classList.contains('is-open')) setOpen(false);
  });

  content.addEventListener('submit', function (event) {
    var form = event.target;
    if (form.tagName !== 'FORM' || form.getAttribute('action')) return;  // explicit action (e.g. move approval) navigates normally
    event.preventDefault();
    exchange(fetch(url, {method: 'POST', body: new FormData(form, event.submitter)}), 'Could not send the question.');
  });
})();
