// Chat behaviour of the assistant, on the full page and in the side panel.
(function () {
  function box() { return document.getElementById('question'); }

  document.addEventListener('keydown', function (event) {
    var field = event.target;
    if (field.id !== 'question' || event.key !== 'Enter' || event.shiftKey || event.isComposing) return;
    if (!window.matchMedia('(pointer: fine)').matches) return;  // a phone keyboard keeps Enter for new lines
    event.preventDefault();
    field.form.requestSubmit(field.form.querySelector('.composer-send'));
  });

  document.addEventListener('click', function (event) {
    var button = event.target.closest('[data-fill]');
    if (!button || !box()) return;
    box().value = button.dataset.fill;
    box().focus();
  });

  document.addEventListener('change', function (event) {
    var input = event.target;
    var help = input.name === 'photo' && document.getElementById('photo-help');
    if (!help || !input.files[0]) return;
    help.textContent = 'Photo attached: ' + input.files[0].name;
    help.parentElement.open = true;
  });

  // The question shows at once; a model can take a minute to answer.
  document.addEventListener('submit', function (event) {
    var form = event.target;
    if (form.id !== 'assistant-form' || !box().value.trim()) return;
    var log = document.querySelector('.chat-log');
    var pending = document.createElement('div');
    pending.className = 'msg-pending';
    pending.innerHTML = '<p class="msg msg-user"><span class="bubble"></span></p><p class="muted" role="status">Working…</p>';
    pending.querySelector('.bubble').textContent = box().value;
    log.appendChild(pending);
    pending.scrollIntoView({block: 'nearest'});
  });
  window.addEventListener('pageshow', function () {
    document.querySelectorAll('.msg-pending').forEach(function (node) { node.remove(); });
  });

  var answer = document.querySelector('.msg-answer');
  if (answer) {
    var questions = document.querySelectorAll('.msg-user');
    (questions[questions.length - 1] || answer).scrollIntoView({block: 'start'});
  }
})();
