const assets=['/','/app.js','/style.css','/manifest.webmanifest','/icon.svg'];
self.addEventListener('install',e=>e.waitUntil(caches.open('byme-shell-1').then(c=>c.addAll(assets))));
self.addEventListener('fetch',e=>{
  const url=new URL(e.request.url);
  if(url.origin===location.origin&&assets.includes(url.pathname)&&e.request.method==='GET')
    e.respondWith(fetch(e.request).catch(()=>caches.match(url.pathname)));
});
