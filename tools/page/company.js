'use strict';
(()=>{
 const firms=all('.firm'),picker=$('#firms');
 const fmt=(n,digits)=>n===null?'算不出':n.toLocaleString('zh-CN',{minimumFractionDigits:digits,maximumFractionDigits:digits});
 const rate=n=>n===null?'算不出':fmt(n,1)+'%';
 function setup(panel){
  const c=JSON.parse(panel.dataset.case);
  const trial=$('.trial',panel),message=$('[role=status]',trial),controls=all('.adjust',trial);
  const cells=all('tbody td:last-child',trial),plot=$('.return',panel),pin=$('.pin',plot);
  const [lo,hi,bottom,top]=JSON.parse(plot.dataset.scale);
  const [slider,input]=all('.price input',panel),output=$('output',panel);
  const noRate=$('.price',panel).dataset.noRate;
  const digits=Math.max(0,-Math.ceil(Math.log10((hi-lo)/1000)));
  const original=cells.map(cell=>cell.textContent),initial=output.textContent,style=pin.style.cssText,hidden=pin.hidden;
  const tests=JSON.parse(panel.dataset.tests);
  if(!tests.every(([move,price,expected])=>matches(calculate(shifted(c,move),price),expected))){
   throw Error('试算核对未通过');
  }
  const bases=controls.map(el=>$('span',el).textContent);
  function reset(){
   all('input',panel).forEach(el=>{
    el.value=el.defaultValue;
    delete el.dataset.last;
   });
   controls.forEach((el,i)=>$('span',el).textContent=bases[i]);
   cells.forEach((cell,i)=>cell.textContent=original[i]);
   output.classList.remove('explainRate');
   output.textContent=initial;pin.style.cssText=style;pin.hidden=hidden;
   message.textContent='';
  }
  panel.addEventListener('restore',reset);
  $('button',trial).onclick=reset;
  function priceUpdate(el){
   output.classList.add('explainRate');
   if(el.value===''||!el.validity.valid){output.textContent='请填图中范围内的买价';pin.hidden=true;return}
   // 拖出来的价取整，填的价照原样算。
   const price=el===slider?Math.max(+el.min,Math.min(+el.max,+(+el.value).toFixed(digits))):Number(el.value);
   slider.value=price;
   if(el===slider)input.value=price;
   const annual=calculate(c,price)[1];
   output.textContent=annual===null?'算不出。'+noRate:rate(annual);
   output.classList.toggle('explainRate',annual===null);
   pin.hidden=annual===null;
   pin.style.setProperty('--x',100*(price-lo)/(hi-lo)+'%');
   if(annual!==null)pin.style.setProperty('--y',100*(top-annual)/(top-bottom)+'%');
  }
  slider.oninput=()=>priceUpdate(slider);
  input.oninput=()=>priceUpdate(input);
  function update(note){
   const moves={};
   for(const row of controls){
    const num=$('[type=number]',row);
    if(num.value===''||!num.validity.valid){
     $('span',row).textContent='—';
     message.textContent='请填好变化量，离开输入框会恢复上次有效值。';
     cells.forEach(cell=>cell.textContent='—');
     return;
    }
    const delta=+num.value;
    moves[row.dataset.key]=delta;
    $('span',row).textContent=String(+(+row.dataset.base+delta).toFixed(6));
   }
   const changed=shifted(c,moves);
   if(changed.scenarios.some(s=>s.terminal_growth>=changed.required_return)){
    message.textContent='算不出。要求回报要比每个情景的永续增速高。';
    cells.forEach(cell=>cell.textContent='—');return;
   }
   const values=calculate(changed);
   cells.forEach((cell,i)=>cell.textContent=i===1?rate(values[i]):fmt(values[i],2));
   message.textContent=note+(values[1]===null?noRate:'');
  }
  controls.forEach(row=>{
   const [range,num]=all('input',row);
   function change(el){
    if(el.value===''){update('');return}
    const key=row.dataset.key,raw=Number(el.value),min=+num.min,max=+num.max,width=+row.dataset.width;
    const v=Math.max(min,Math.min(max,key==='fade_years'?Math.round(raw):raw));
    range.value=v;
    if(el!==num||raw!==v)num.value=v;
    num.dataset.last=num.value;
    let note='';
    if(v<=+range.min&&min>-width||v>=+range.max&&max<width){
     note=({payout:'所有情景分红率须在 0% 到 100% 之间。',fade_years:'过渡期须为 0 到 60 整年。',
       required_return:'要求回报不能低于 1%。',terminal_growth:'永续增速须大于 −100% 且不高于 20%。',
       revenue_growth:'每年收入增速须大于 −100%。'})[key];
    }else if(raw!==v)note='变化量限原表幅度的三倍，过渡期只取整数年。';
    update(note);
   }
   range.oninput=()=>change(range);num.oninput=()=>change(num);
   num.onblur=()=>{
    if(num.value===''){
     num.value=num.dataset.last??num.defaultValue;
     change(num);
    }
   };
  });
 }
 for(const panel of all('.manuscript')){
  try{setup(panel)}catch(err){
   $('.mismatch',panel).hidden=false;
   all('input,button',panel).forEach(el=>el.disabled=true);
  }
 }
 function restore(firm){
  all('.manuscript',firm).forEach(el=>el.dispatchEvent(new Event('restore')));
 }
 const drafts=new Map();
 function choose(firm){
  for(const f of firms){
   if(!f.hidden||f===firm)drafts.get(f)(0);
   f.hidden=f!==firm;
  }
  if(picker)picker.value=firm.id;
 }
 for(const firm of firms){
  const buttons=all('.draftHead button',firm);
  function show(i){
   restore(firm);
   buttons.forEach((btn,j)=>btn.setAttribute('aria-pressed',i===j));
   all('.draft',firm).forEach((d,j)=>d.hidden=i!==j);
  }
  drafts.set(firm,show);
  buttons.forEach((button,i)=>button.onclick=()=>show(i));
  firm.addEventListener('chooseFirm',()=>choose(firm));
 }
 if(picker)picker.onchange=()=>choose(document.getElementById(picker.value));
 if(firms.length)choose(firms[0]);
})();
