const panels = [...document.querySelectorAll('main > section')];
const links = [...document.querySelectorAll('nav a')];
const positions = new Map();
let current;
function navigate() {
  const next = panels.find(p => '#' + p.id === location.hash) || panels[0];
  if (current === next) { window.scrollTo(0, 0); return; }
  if (current) {
    positions.set(current.id, window.scrollY);
    document.querySelector('[role=status]').hidden = true;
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
const search = document.querySelector('#search');
const groups = [...document.querySelectorAll('.group')];
let before;
function filter() {
  const query = search.value.trim().toLowerCase();
  if (query && !before) before = groups.map(group => group.open);
  let matches = 0;
  groups.forEach((group, i) => {
    let count = 0;
    for (const row of group.querySelectorAll('.entity')) {
      row.hidden = !row.querySelector('summary').textContent.toLowerCase().includes(query);
      if (!row.hidden) count++;
    }
    group.hidden = !!query && !count;
    group.querySelector('summary').textContent =
      group.querySelector('summary').textContent.replace(/（\d+）$/, '（'+count+'）');
    if (before) group.open = query ? count > 0 : before[i];
    matches += count;
  });
  if (!query) before = null;
  document.querySelector('#empty').hidden = matches > 0;
}
search?.addEventListener('input', filter);
if (search) {
  const rows = [...document.querySelectorAll('.entity')];
  const key = location.pathname + ':equipment';
  // Only persist a search and non-secret UI indices across one device form POST.
  document.querySelector('#home').addEventListener('submit', event => {
    const row = event.target.closest('.entity');
    if (!row) return;
    try {
      sessionStorage.setItem(key, JSON.stringify([search.value, rows.indexOf(row), scrollY]));
    } catch {}
  });
  try {
    const saved = sessionStorage.getItem(key);
    sessionStorage.removeItem(key);
    if (saved && current.id === 'home') {
      const [query, i, y] = JSON.parse(saved);
      search.value = query;
      filter();
      if (rows[i]) {
        rows[i].closest('.group').open = true;
        rows[i].open = true;
      }
      scrollTo(0, y);
    }
  } catch {}
}
