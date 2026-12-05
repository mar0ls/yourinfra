// Adds address rows to the device form (the server already renders one blank row)
// and fills in free addresses.
(function () {
  var button = document.getElementById('address-add');
  var template = document.getElementById('address-template');
  var rows = document.getElementById('address-rows');
  var total = document.getElementById('id_addresses-TOTAL_FORMS');
  var fill = document.getElementById('free-fill');
  var network = document.getElementById('free-network');
  var status = document.getElementById('free-status');

  function addRow() {
    var index = Number(total.value);
    var holder = document.createElement('div');
    holder.innerHTML = template.innerHTML.replace(/__prefix__/g, String(index));
    var row = holder.firstElementChild;
    rows.appendChild(row);
    total.value = String(index + 1);
    row.querySelector('input:not([type=hidden])').focus();
    return row;
  }

  if (button && template && rows && total) {
    button.hidden = false;
    button.addEventListener('click', addRow);
  }

  // The link to the rack view follows the rack chosen in the form.
  var pick = document.getElementById('pick-unit');
  var rack = document.getElementById('id_rack');
  if (pick && rack) {
    var follow = function () {
      pick.hidden = !rack.value;
      if (rack.value) pick.href = '/racks/' + encodeURIComponent(rack.value) + '/?place=' + pick.dataset.place;
    };
    rack.addEventListener('change', follow);
    follow();
  }

  if (fill && network && status) {
    fill.addEventListener('click', function () {
      var fields = Array.prototype.slice.call(document.querySelectorAll('#address-rows input[name$="-ip"]'));
      var taken = fields.map(function (field) { return field.value.trim().toLowerCase(); });
      var address = network.value.split(' ').filter(function (candidate) { return taken.indexOf(candidate) < 0; })[0];
      if (!address) { status.textContent = 'No more free addresses offered here. Save first, then try again.'; return; }
      var target = fields.filter(function (field) { return !field.value.trim() && !field.disabled; })[0];
      if (!target && button && !button.hidden) target = addRow().querySelector('input[name$="-ip"]');
      if (!target) { status.textContent = 'There is no empty address field to fill.'; return; }
      target.value = address;
      target.focus();
      status.textContent = 'Filled in ' + address + '. Not saved yet.';
    });
  }
})();
