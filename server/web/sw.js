self.addEventListener('push',event=>event.waitUntil(
 self.registration.showNotification('ByMe',{body:'有新訊息，點一下開啟聊天。',icon:'./icon-192.png',tag:'byme-new'})
));
self.addEventListener('notificationclick',event=>{
 event.notification.close();
 event.waitUntil((async()=>{
  const pages=await self.clients.matchAll({type:'window',includeUncontrolled:true});
  const page=pages.find(p=>p.url.startsWith(self.registration.scope));
  if(page){await page.focus();page.postMessage('refresh');return}
  await self.clients.openWindow(self.registration.scope);
 })());
});

