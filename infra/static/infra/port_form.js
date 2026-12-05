// Suggests the ports of the device chosen at the other end of the cable, with what each is plugged into.
(function () {
  var data = document.getElementById('peer-ports');
  var device = document.getElementById('id_peer_device');
  var list = document.getElementById('peer-port-names');
  if (!data || !device || !list) return;
  var ports = JSON.parse(data.textContent);

  function fill() {
    list.textContent = '';
    (ports[device.value] || []).forEach(function (port) {
      var option = document.createElement('option');
      option.value = port[0];
      option.label = port[1] ? 'connected to ' + port[1] : 'free';
      list.appendChild(option);
    });
  }
  device.addEventListener('change', fill);
  fill();
})();
