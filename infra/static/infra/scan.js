// Reads a barcode or QR code with the phone camera into a field marked data-scan. Only on touch screens whose
// browser can detect codes itself (BarcodeDetector), on a secure page; elsewhere nothing is added.
(function () {
  if (!('BarcodeDetector' in window) || !navigator.mediaDevices || !window.isSecureContext) return;
  if (!window.matchMedia('(pointer: coarse)').matches) return;
  var fields = document.querySelectorAll('input[data-scan]');
  if (!fields.length) return;

  var dialog = document.createElement('dialog');
  dialog.className = 'scan-dialog';
  dialog.innerHTML = '<p><strong>Point the camera at a barcode or QR code</strong></p>' +
    '<video playsinline muted></video><p class="muted" role="status"></p>' +
    '<button type="button" class="button">Cancel</button>';
  document.body.appendChild(dialog);
  var video = dialog.querySelector('video');
  var status = dialog.querySelector('[role=status]');
  var stream = null;
  var timer = null;

  function stop() {
    clearInterval(timer);
    if (stream) stream.getTracks().forEach(function (track) { track.stop(); });
    stream = null;
    if (dialog.open) dialog.close();
  }
  dialog.querySelector('button').addEventListener('click', stop);
  dialog.addEventListener('cancel', stop);

  function use(field, value) {
    stop();
    // A label printed by this application holds the address of a device page: open it.
    try {
      var url = new URL(value);
      if (url.origin === location.origin && /^\/devices\/\d+\/$/.test(url.pathname)) {
        location.href = url.href;
        return;
      }
    } catch (error) { /* not an address */ }
    field.value = value;
    field.dispatchEvent(new Event('input', {bubbles: true}));
    field.focus();
  }

  function scan(field) {
    var detector = new BarcodeDetector();
    status.textContent = 'Starting the camera…';
    dialog.showModal();
    navigator.mediaDevices.getUserMedia({video: {facingMode: 'environment'}}).then(function (media) {
      stream = media;
      video.srcObject = media;
      video.play();
      status.textContent = '';
      timer = setInterval(function () {
        detector.detect(video).then(function (codes) {
          if (codes.length) use(field, codes[0].rawValue.trim());
        }).catch(function () { /* the next frame may work */ });
      }, 300);
    }).catch(function () {
      status.textContent = 'The camera is not available. Allow it for this site, or type the value.';
    });
  }

  fields.forEach(function (field) {
    var wrap = document.createElement('div');
    wrap.className = 'scan-field';
    field.parentNode.insertBefore(wrap, field);
    wrap.appendChild(field);
    var button = document.createElement('button');
    button.type = 'button';
    button.className = 'button';
    button.textContent = 'Scan';
    button.setAttribute('aria-label', 'Scan a code into ' + ((field.labels && field.labels[0] && field.labels[0].textContent) || 'this field'));
    button.addEventListener('click', function () { scan(field); });
    wrap.appendChild(button);
  });
})();
