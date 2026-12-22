const dialog = document.querySelector('#control');
if (dialog) {
  const form = dialog.querySelector('form');
  const zone = dialog.querySelector('#zone');
  const device = form.elements.key;
  const op = form.elements.op;
  const submit = form.querySelector('[type=submit]');
  const close = dialog.querySelector('#dismiss');
  const status = dialog.querySelector('[role=status]');
  const target = dialog.querySelector('.target');
  const options = [...device.options].slice(1);
  function describeTarget() {
    const row = device.selectedOptions[0];
    target.textContent = device.value ? row.text + ' · 目前狀態 ' + row.dataset.state
      + (op.value ? ' → ' + op.selectedOptions[0].text : '') : '';
    submit.disabled = !op.value || !form.elements.ticket.value;
  }
  function selectDevice() {
    const actions = JSON.parse(device.selectedOptions[0].dataset.ops || '{}');
    op.replaceChildren(new Option('請選擇動作',''));
    for (const [key, label] of Object.entries(actions)) op.add(new Option(label, key));
    op.disabled = !device.value;
    describeTarget();
  }
  function selectZone() {
    device.replaceChildren(new Option('請選擇家電',''), ...options.filter(o => o.dataset.zone === zone.value));
    device.value = '';
    selectDevice();
  }
  document.querySelector('#try-device').onclick = () => {
    selectZone();
    dialog.showModal();
  };
  close.onclick = () => dialog.close();
  zone.onchange = selectZone;
  device.onchange = selectDevice;
  op.onchange = describeTarget;
  dialog.oncancel = event => { if (close.disabled) event.preventDefault(); };
  form.onsubmit = async event => {
    event.preventDefault();
    if (submit.disabled || !op.value || !device.value) return;
    const body = new URLSearchParams(new FormData(form));
    submit.disabled = close.disabled = zone.disabled = device.disabled = op.disabled = true;
    status.textContent = '正在核對設備並送出一次指令…';
    form.elements.ticket.value = '';
    try {
      const response = await fetch('./', {method:'POST',body,redirect:'error'});
      const result = await response.json();
      status.textContent = result.message;
      if (result.ticket) form.elements.ticket.value = result.ticket;
      if (result.state) device.selectedOptions[0].dataset.state = result.state;
    } catch {
      status.textContent = '結果未知，請先核對設備再重新整理。';
    } finally {
      close.disabled = false;
      zone.disabled = device.disabled = !form.elements.ticket.value;
      selectDevice();
      if (!form.elements.ticket.value) op.disabled = true;
    }
  };
}
