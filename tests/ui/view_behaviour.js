// Drives app/ui/search.html in a stub DOM (node tests/ui/view_behaviour.js FILE);
// prints one JSON line per case. Run by tests/test_search_view.py when node exists.
const fs=require('node:fs'),vm=require('node:vm');
const html=fs.readFileSync(process.argv[2],'utf8');
class E{
 constructor(tag){this.tagName=tag;this.children=[];this.events={};this.className='';this.textContent='';this.hidden=false;this.disabled=false;this.dataset={};this.style={setProperty(){}};this.scrollWidth=600;this.classList={contains:k=>this.className.split(' ').includes(k),toggle:(k,b)=>{let s=new Set(this.className.split(' ').filter(Boolean));b=b===undefined?!s.has(k):b;b?s.add(k):s.delete(k);this.className=[...s].join(' ');return b;}};}
 appendChild(e){this.children.push(e);return e;}replaceChildren(...es){this.children=es;}addEventListener(k,f){(this.events[k]??=[]).push(f);}setAttribute(k,v){this[k]=v;}remove(){}getBoundingClientRect(){return {height:100};}click(){if(!this.disabled)for(let f of this.events.click??[])f();}
}
function setup(){const ids=Object.fromEntries(['heading','sub','status','clear','list','more'].map(k=>[k,new E(k)]));ids.clear.hidden=ids.more.hidden=true;const out=[];let listen;const host={postMessage:(m,t)=>out.push(m)};vm.runInNewContext(html.match(/<script>([\s\S]*)<\/script>/)[1],{document:{getElementById:k=>ids[k],createElement:k=>new E(k),documentElement:new E('html'),head:new E('head')},window:{parent:host,addEventListener:(k,f)=>{listen=f;}},ResizeObserver:class{constructor(f){}observe(){}}});return {ids,out,send:m=>listen({source:host,data:{jsonrpc:'2.0',...m}})};}
const tick=async()=>{for(let i=0;i<5;i++)await Promise.resolve();};
const hit=(id,d)=>({id,title:id,text:id,metadata:{domain:d}});
const result=(hits,cursor=null,d)=>({content:[],structuredContent:{query:'q',results:hits,nextCursor:cursor,...(d?{filters:{domain:d}}:{})}});
const calls=v=>v.out.filter(m=>m.method==='tools/call');
const chips=v=>v.ids.list.children.map(e=>e.children.find(n=>n.className==='chips').children[0]);
async function start(){let v=setup();v.send({id:1,result:{protocolVersion:'2026-01-26',hostContext:{},hostCapabilities:{},hostInfo:{name:'h',version:'1'}}});await tick();v.send({method:'ui/notifications/tool-input',params:{arguments:{query:'q',limit:2}}});v.send({method:'ui/notifications/tool-result',params:result([hit('A','alpha'),hit('B','beta')],'2')});return v;}
(async()=>{
 let v=setup();console.log(JSON.stringify({case:'initialize',params:v.out[0].params}));
 v=await start();chips(v)[0].click();chips(v)[1].click();let [a,b]=calls(v);v.send({id:b.id,result:result([hit('B-current','beta')],'2','beta')});await tick();v.send({id:a.id,result:result([hit('A-stale','alpha')],'2','alpha')});await tick();console.log(JSON.stringify({case:'out_of_order_filter',shown:v.ids.list.children.map(e=>e.children[0].children[0].textContent),sub:v.ids.sub.textContent}));
 v=await start();chips(v)[0].click();v.send({id:calls(v)[0].id,result:{isError:true,content:[{type:'text',text:'rate limited'}]}});await tick();console.log(JSON.stringify({case:'filter_error',cards:v.ids.list.children.length,clearHidden:v.ids.clear.hidden,sub:v.ids.sub.textContent}));
 v=await start();v.ids.more.click();const page=calls(v)[0];chips(v)[0].click();const filter=calls(v)[1];v.send({id:filter.id,result:result([hit('Filtered','alpha')],'2','alpha')});await tick();v.send({id:page.id,result:result([hit('Old-page','beta')],null)});await tick();console.log(JSON.stringify({case:'old_page_after_filter',shown:v.ids.list.children.map(e=>e.children[0].children[0].textContent),moreDisabled:v.ids.more.disabled}));
 v=await start();v.ids.more.click();v.send({id:calls(v)[0].id,result:result([hit('C','alpha')],null)});await tick();console.log(JSON.stringify({case:'append',cards:v.ids.list.children.length,moreHidden:v.ids.more.hidden}));
 v=await start();v.ids.more.click();v.send({id:calls(v)[0].id,result:{isError:true,content:[{type:'text',text:'busy'}]}});await tick();console.log(JSON.stringify({case:'append_error',cards:v.ids.list.children.length,moreHidden:v.ids.more.hidden}));
 v=setup();const pre=v.ids.status.textContent;v.send({method:'ui/notifications/tool-result',params:result([hit('Z','alpha')])});console.log(JSON.stringify({case:'result_before_init',cards:v.ids.list.children.length,pre}));
})();
