'use strict';
const $ = id => document.getElementById(id);
const form = document.querySelector('form'), input = form.querySelector('input');
const invitation = location.hash.slice(1);
history.replaceState(null,'','/');
let session = sessionStorage.getItem('session'), room, page='住戶', busy=false;
let rooms = {}, messages = [];
const key = 'byme-test-cache';
function clear(){
  sessionStorage.removeItem('session');
  localStorage.removeItem(key);
  session=null;rooms={};messages=[];room=null;input.value='';render();
}
async function api(path, body, auth=session){
  const response = await fetch('/v1/'+path,{method:body?'POST':'GET',
    headers:{Authorization:'Bearer '+auth,'Content-Type':'application/json'},
    body:body?JSON.stringify(body):undefined,cache:'no-store',redirect:'error'});
  if(response.status===401)clear();
  if(!response.ok)throw Error('連線失敗');
  return response.json();
}
function element(tag,text){
  const e=document.createElement(tag);e.textContent=text;return e;
}
function show(id,tab){
  input.value='';room=id;page=tab;render();
}
function render(){
  const rows=$('rows');
  rows.replaceChildren();form.hidden=!room;
  $('title').textContent=room?rooms[room]:page;
  if(!session){rows.append(element('p','請從配對連結開啟 ByMe。'));return;}
  if(room){
    for(const m of messages.filter(m=>m.room===room))rows.append(element('p',(m.id.startsWith('reply:')?rooms[room]:'我')+' · '+m.body));
    if(!rows.childElementCount)rows.append(element('p','還沒有訊息'));
    return;
  }
  const last = new Map(messages.map(m=>[m.room,m]));
  const ids=Object.keys(rooms);
  if(page==='聊天')ids.sort((a,b)=>(last.get(b)?.seq||0)-(last.get(a)?.seq||0));
  for(const id of ids){
    const button=element('button',rooms[id]);
    button.onclick=()=>show(id,page);
    button.append(element('small',page==='聊天'?(last.get(id)?.body||'尚無訊息').slice(0,64):
      (id.startsWith('group:')?'群組':'私聊')));
    rows.append(button);
  }
}
$('home').onclick=()=>show(null,'住戶');
$('list').onclick=()=>show(null,'聊天');
async function sync(){
  if(!session||busy)return;
  busy=true;
  try{
    rooms=await api('rooms');
    let batch;
    do{
      batch=await api('messages?after='+(messages.at(-1)?.seq||0));
      messages.push(...batch);
    }while(batch.length===100);
    localStorage.setItem(key,JSON.stringify({rooms,messages}));
    $('health').textContent='測試連線 · 未接模型';
  }catch{$('health').textContent=session?'離線 · 快取':'請重新配對';}
  finally{busy=false;render();}
}
let draft;
form.onsubmit=async event=>{
  event.preventDefault();
  if(!input.value.trim()||!room)return;
  if(draft?.body!==input.value||draft.room!==room)draft={id:crypto.randomUUID(),room,body:input.value};
  const request=draft;
  form.querySelector('button').disabled=true;
  try{
    await api('messages',request);
    if(room===request.room&&input.value===request.body)input.value='';
    draft=null;await sync();
  }catch{$('health').textContent='未確認送達';}
  finally{form.querySelector('button').disabled=false;}
};
async function start(){
  if(invitation){
    clear();
    session=(await api('pair',{},invitation)).token;
    sessionStorage.setItem('session',session);
  }else if(session){
    ({rooms,messages}=JSON.parse(localStorage.getItem(key)||'{"rooms":{},"messages":[]}'));
  }
  render();await sync();setInterval(sync,5000);
}
start().catch(()=>{$('health').textContent='配對失敗';});
if('serviceWorker' in navigator)navigator.serviceWorker.register('/sw.js');
