const panels = [...document.querySelectorAll('main > section')];
const links = [...document.querySelectorAll('nav a')];
const positions = new Map();
let current;
function navigate() {
  const next = panels.find(p => '#' + p.id === location.hash) || panels[0];
  if (current === next) { window.scrollTo(0, 0); return; }
  if (current) {
    positions.set(current.id, window.scrollY);
    document.querySelector('main > [role=status]').hidden = true;
  }
  for (const panel of panels) panel.hidden = panel !== next;
  for (const link of links) {
    if (link.hash === '#' + next.id) link.setAttribute('aria-current', 'page');
    else link.removeAttribute('aria-current');
  }
  current = next;
  next.focus({preventScroll:true});
  window.scrollTo(0, positions.get(next.id) || 0);
}
document.querySelectorAll('main a[href^="#"],nav a').forEach(link => {
  link.addEventListener('click', event => {
    if (event.ctrlKey || event.metaKey || event.shiftKey) return;
    event.preventDefault();
    if (location.hash !== link.hash) history.pushState(null, '', link.hash);
    navigate();
  });
});
history.scrollRestoration = 'manual';
window.addEventListener('popstate', navigate);
navigate();
for (const form of document.forms) {
  form.action = './#' + form.closest('section').id;
}
for (const form of document.querySelectorAll('.grants')) {
  const search = form.querySelector('input[type=search]');
  const groups = [...form.querySelectorAll('.group')];
  const resident = form.closest('.resident');
  const units = [...form.querySelectorAll('.unit')];
  const sections = [...groups, ...units];
  function members(box) {
    const selector = '.appliance:not([hidden]) input[name=' + box.dataset.all + ']';
    return [...box.closest('.group').querySelectorAll(selector)].filter(input => !input.disabled);
  }
  function syncAll() {
    for (const unit of units) {
      const rows = unit.querySelectorAll('.appliance:not([hidden])');
      const selected = [...rows].filter(row => row.querySelector('input:checked')).length;
      unit.querySelector('summary span').textContent = '已選 ' + selected + ' / ' + rows.length;
    }
    for (const box of form.querySelectorAll('[data-all]')) {
      const inputs = members(box);
      const count = inputs.filter(input => input.checked).length;
      box.disabled = !inputs.length;
      box.checked = count > 0 && count === inputs.length;
      box.indeterminate = count > 0 && count < inputs.length;
    }
  }
  form.addEventListener('change', event => {
    const box = event.target;
    if (box.dataset.all) {
      for (const input of members(box)) input.checked = box.checked;
    }
    syncAll();
  });
  form.addEventListener('keydown', event => {
    if (event.key === 'Enter' && event.target.matches('input')) event.preventDefault();
  });
  form.querySelector('.apply')?.addEventListener('click', () => {
    const option = form.querySelector('select').selectedOptions[0];
    if (!option?.dataset.modes) return;
    const modes = JSON.parse(option.dataset.modes);
    const inputs = [...form.querySelectorAll('.appliance input')];
    const selected = inputs.filter(input => modes[input.value]?.includes(input.name));
    const feedback = form.querySelector('.feedback');
    if (!selected.length || selected.some(input => input.disabled)) {
      feedback.textContent = '範本設備目前無法套用，已保留原勾選。';
      return;
    }
    search.value = '';
    for (const input of inputs) input.checked = !!modes[input.value]?.includes(input.name);
    filter();
    for (const group of groups) group.open = !!group.querySelector('.appliance input:checked');
    const skipped = Object.values(modes).join('').length - selected.length;
    feedback.textContent = '已勾選 ' + selected.length + ' 項權限，略過 ' + skipped + ' 項。請確認後儲存。';
  });
  syncAll();
  let before;
  function filter() {
    const query = search.value.trim().toLowerCase();
    if (query && !before) before = sections.map(group => group.open);
    let matches = 0;
    const named = group => group.querySelector('summary').firstChild.textContent.toLowerCase().includes(query);
    for (const kind of form.querySelectorAll('.kind')) {
      const showAll = named(kind) || named(kind.closest('.area'));
      for (const row of kind.querySelectorAll('.appliance')) {
        const unit = row.closest('.unit');
        row.hidden = !showAll && !(unit && named(unit)) && !row.dataset.search.toLowerCase().includes(query);
        if (!row.hidden) matches++;
      }
    }
    units.forEach((unit, i) => {
      unit.hidden = !unit.querySelector('.appliance:not([hidden])');
      if (before) unit.open = query ? !unit.hidden && !named(unit) &&
        !named(unit.closest('.kind')) && !named(unit.closest('.area')) : before[groups.length+i];
    });
    groups.forEach((group, i) => {
      const count = group.querySelectorAll('.unit:not([hidden]), .kind > .appliance:not([hidden])').length;
      group.hidden = !count;
      group.querySelector('summary span').textContent = '（'+count+'）';
      if (before) group.open = query ? count > 0 : before[i];
    });
    if (!query) before = null;
    syncAll();
    form.querySelector('.empty').hidden = matches > 0;
  }
  search.addEventListener('input', filter);
  form.addEventListener('reset', () => setTimeout(filter, 0));
  const key = location.pathname + ':grants:' + form.elements.room.value;
  form.addEventListener('submit', () => {
    try {
      sessionStorage.setItem(key, JSON.stringify([search.value,sections.map(g => g.open)]));
    } catch {}
  });
  try {
    const saved = sessionStorage.getItem(key);
    sessionStorage.removeItem(key);
    if (saved && current.id === 'home') {
      const [query, opened] = JSON.parse(saved);
      resident.open = true;
      sections.forEach((group,i) => group.open = !!opened[i]);
      search.value = query;
      filter();
    }
  } catch {}
}
