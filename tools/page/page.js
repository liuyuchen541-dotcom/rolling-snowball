'use strict';
const $=(s,el=document)=>el.querySelector(s), all=(s,el=document)=>[...el.querySelectorAll(s)];
const root=document.documentElement;
const pages=all('main'), links=all('nav a'), seen=new Set(), reduced=matchMedia('(prefers-reduced-motion:reduce)');
let current=pages[0], pending;
function enter(page){
 if(!seen.has(page)){
  seen.add(page);page.classList.add('first');
  setTimeout(()=>page.classList.remove('first'),1200);
 }
}
pages.forEach((page,i)=>{
 page.hidden=i!==0;
 all('.card,.tile',page).forEach((el,k)=>el.style.setProperty('--delay',Math.min(k,10)*.05+'s'));
 all('.parts i',page).forEach((el,k)=>el.style.setProperty('--n',k%5));
});
root.classList.add('js');enter(current);
let activePlot;
function dismissTip(){
 if(!activePlot)return;
 $('.tip',activePlot).hidden=$('.cursor',activePlot).hidden=true;
 activePlot=null;
}
document.addEventListener('pointerdown',e=>{
 if(activePlot&&!activePlot.contains(e.target))dismissTip();
});
window.addEventListener('resize',dismissTip);
const picker=$('#picker');
function choose(){
 dismissTip();
 all('[data-group]').forEach(el=>el.hidden=el.dataset.group!==picker.value);
 const plot=$('#overview .series:not([hidden]) .plotgrid:not([hidden])');
 if(plot)redraw(plot);
}
if(picker)picker.onchange=choose;
function redraw(el){
 el.classList.remove('replot');void el.offsetWidth;el.classList.add('replot');
 setTimeout(()=>el.classList.remove('replot'),650);
}
function visit(id){
 dismissTip();
 const dest=document.getElementById(id), page=dest.closest('main'), n=pages.indexOf(page);
 clearTimeout(pending);
 $('nav').style.setProperty('--index',n);
 links.forEach((a,i)=>i===n?a.setAttribute('aria-current','page'):a.removeAttribute('aria-current'));
 const finish=()=>{
  current.classList.remove('leaving','entering');current.hidden=true;
  current=page;page.hidden=false;page.classList.add('entering');enter(page);
  if(dest.classList.contains('firm')){
   dest.dispatchEvent(new Event('chooseFirm'));window.scrollTo(0,0);
  }else if(dest===page)window.scrollTo(0,0);
  else dest.scrollIntoView({block:'start'});
  if(dest!==page){
   const heading=$('h1',dest)||dest;
   heading.tabIndex=-1;heading.focus({preventScroll:true});
  }
 };
 if(page===current||reduced.matches)finish();
 else{current.classList.add('leaving');pending=setTimeout(finish,150)}
}
all('a[href^="#"]').forEach(a=>a.onclick=e=>{e.preventDefault();visit(a.hash.slice(1))});
$('nav').onkeydown=e=>{
 if(['ArrowLeft','ArrowRight'].includes(e.key)){
  e.preventDefault();const a=links[(links.indexOf(e.target)+(e.key==='ArrowLeft'?2:1))%links.length];a.focus();a.click();
 }
};
$('#theme').onclick=()=>$('#theme').setAttribute('aria-label',root.classList.toggle('light')?'切换到深色':'切换到浅色');

all('.chart').forEach(chart=>{
 const buttons=all('.switch button',chart);
 buttons.forEach((b,k)=>b.onclick=()=>{
  if(b.getAttribute('aria-pressed')==='true')return;
  dismissTip();
  buttons.forEach((a,j)=>a.setAttribute('aria-pressed',j===k));
  all('.series',chart).forEach(g=>all('.plotgrid',g).forEach((p,j)=>p.hidden=k!==j));
  const plot=$('.series:not([hidden]) .plotgrid:not([hidden])',chart);
  if(plot)redraw(plot);
 });
});
all('.plot').forEach(plot=>{
 const points=JSON.parse(plot.dataset.points),tip=$('.tip',plot),cursor=$('.cursor',plot);
 let index=points.length-1;
 function display(j){
  if(activePlot!==plot)dismissTip();
  activePlot=plot;
  index=Math.max(0,Math.min(j,points.length-1));
  const [d,v,t]=points[index], x=index/Math.max(points.length-1,1)*plot.clientWidth;
  tip.hidden=cursor.hidden=false;cursor.style.left=x+'px';
  tip.textContent=d+' · 低 '+v.toFixed(1)+'% · '+(t?'第 '+t+' 档':'未到档');
  tip.style.left=Math.max(0,Math.min(plot.clientWidth-tip.offsetWidth,x+(x>plot.clientWidth/2?-tip.offsetWidth-12:12)))+'px';
  tip.style.top=v<12?'58%':'8%';
 }
 function move(e){display(Math.round((e.clientX-plot.getBoundingClientRect().left)/plot.clientWidth*(points.length-1)))}
 plot.onpointerdown=plot.onpointermove=move;
 function hide(){if(activePlot===plot)dismissTip()}
 plot.onblur=plot.onpointercancel=hide;
 plot.onpointerleave=e=>{if(e.pointerType!=='touch')hide()};
 plot.onkeydown=e=>{
  if(e.key==='Escape')hide();
  if(['ArrowRight','ArrowLeft','Home','End'].includes(e.key)){
   e.preventDefault();display(e.key==='Home'?0:e.key==='End'?points.length-1:index+(e.key==='ArrowRight'?1:-1));
  }
 };
});
