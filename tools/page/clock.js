// 先判时再解析正文。系统休眠恢复时不能只依赖定时器。
(()=>{
 const root=document.documentElement, created=root.dataset.generated;
 const start=Date.now(), base=Date.parse(created+'+08:00');
 let timer;
 function check(){
  clearTimeout(timer);
  const time=root.hasAttribute('data-demo')?base+Date.now()-start:Date.now();
  const now=new Date(time+8*3600000).toISOString().slice(0,16);
  const early=created.slice(11)<'15:00';
  if(now.slice(0,10)!==created.slice(0,10)||(early&&now.slice(11)>='15:00')){
   root.classList.add('expired');
   root.classList.remove('fresh');
   return;
  }
  if(root.classList.contains('expired'))return;
  root.classList.add('fresh');
  const day=created.slice(0,10);
  const next=early?Date.parse(day+'T15:00+08:00'):Date.parse(day+'T00:00+08:00')+86400000;
  timer=setTimeout(check,Math.max(1,Math.min(30000,next-time)));
 }
 check();
 document.addEventListener('visibilitychange',check);
 window.addEventListener('focus',check);
 window.addEventListener('pageshow',check);
})();
