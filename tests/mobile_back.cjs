// Run with node tests/mobile_back.cjs. No network or installed browser required.
const assert=require('node:assert/strict'),vm=require('node:vm'),fs=require('node:fs');
class Node {
 constructor(){this.children=[];this.scrollTop=0;this.classList={add(){},toggle(){}}}
 append(...nodes){this.children.push(...nodes)}
 replaceChildren(...nodes){this.children=nodes}
 setAttribute(){}
 querySelector(){return null}
 addEventListener(type,fn){this[type]=fn}
 showModal(){this.open=true}
 close(){this.open=false}
}
const main=new Node(),dialog=new Node(),footer=new Node(),header=new Node(),window=new Node();
const document={body:new Node(),createElement:()=>new Node(),createElementNS:()=>new Node(),
 querySelector:q=>({main,dialog,footer,header,'#list':new Node(),'main section':main.children[0]})[q]};
const stack=[];let cursor=0;
const history={
 get state(){return stack[cursor]},
 replaceState(s){stack[cursor]=s},
 pushState(s){stack.splice(++cursor,Infinity,s)},
 go(n){cursor+=n;assert.ok(cursor>=0&&cursor<stack.length);window.popstate({state:this.state})},
 back(){this.go(-1)}
};
const code=fs.readFileSync(__dirname+'/../server/web/app.js','utf8');
const sandbox=vm.createContext({history,document,window,location:{hash:'',pathname:'/mobile/'},crypto:require('node:crypto')});
const run=s=>vm.runInContext(s,sandbox);
run(code.slice(0,code.indexOf('window.visualViewport?.addEventListener')));
run(`directory.rooms={'group:g':'群組測試','direct:d':'蝦米'};
connected=true;resetPages();go('聊天');query='測試';filter='群組';main.scrollTop=235;
openRoom('group:g');details()`);
assert.equal(cursor,2);
let prevented=false;
dialog.cancel({preventDefault(){prevented=true}});
assert.ok(prevented&&!dialog.open);
assert.equal(run('room'),'group:g');
run("details();openRoom('direct:d')");
assert.equal(cursor,2);
run("drafts.set(room,'草稿');files.set(room,{name:'a.txt',data:'!a.txt|YQ=='})");
history.back();
assert.equal(run('room'),'group:g');
run('backPage()');
assert.equal(cursor,0);
assert.equal(main.scrollTop,235);
assert.equal(run('filter'),'群組');
assert.equal(run('query'),'測試');
run("go('住戶');openRoom('direct:d')");
assert.equal(footer.children[1].children[2].value,'草稿');
assert.equal(run('files.get(room).name'),'a.txt');
history.back();assert.equal(run('tab'),'住戶');
history.back();assert.equal(run('tab'),'聊天');
run('newMenu()');history.back();assert.ok(!dialog.open);
run("go('群組');go('我的');go('聊天')");
assert.equal(cursor,0);
assert.ok(stack.every(s=>Object.keys(s).sort().join(',')==='byme,position'));
run(`messages=[{room:'group:g',id:'reply:1',seq:1,body:'hi'},
 {room:'direct:d',id:'reply:2',seq:2,body:'test'}];openRoom('group:g')`);
assert.equal(run("unread('group:g')"),0);
assert.equal(run("unread('direct:d')"),1);
history.back();
run("messages.push({room:'group:g',id:'reply:3',seq:3,body:'new'})");
assert.equal(run("unread('group:g')"),1);
run("openRoom('group:g')");
assert.equal(run("unread('group:g')"),0);
console.log('Mobile Back and read status OK');
