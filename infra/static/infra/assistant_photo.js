// Shrinks a photo picked for the assistant, so that it fits the request size limit.
(function () {
  var MAX_SIDE = 1600;
  var MAX_BYTES = 700 * 1024;

  function note(input, text) {
    var help = document.getElementById(input.getAttribute('aria-describedby'));
    if (help) help.textContent = text;
  }

  document.addEventListener('change', function (event) {
    var input = event.target;
    if (input.name !== 'photo' || !input.files || !input.files[0] || !window.createImageBitmap) return;
    var file = input.files[0];
    createImageBitmap(file).then(function (bitmap) {
      var scale = Math.min(1, MAX_SIDE / Math.max(bitmap.width, bitmap.height));
      if (scale === 1 && file.size <= MAX_BYTES) return;
      var canvas = document.createElement('canvas');
      canvas.width = Math.round(bitmap.width * scale);
      canvas.height = Math.round(bitmap.height * scale);
      canvas.getContext('2d').drawImage(bitmap, 0, 0, canvas.width, canvas.height);
      canvas.toBlob(function (blob) {
        if (!blob) return;
        var files = new DataTransfer();
        files.items.add(new File([blob], 'photo.jpg', {type: 'image/jpeg'}));
        input.files = files.files;
        note(input, 'Made smaller for sending: ' + canvas.width + ' × ' + canvas.height + ', ' + Math.round(blob.size / 1024) + ' KiB.');
      }, 'image/jpeg', 0.85);
    }).catch(function () {
      note(input, 'This browser cannot read the photo. Choose a JPEG or PNG under 900 KiB.');
    });
  });
})();
