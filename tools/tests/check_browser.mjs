// 只打开已生成的虚构演示，使用独立临时配置。Node 18+，传入 Chrome 或 Edge 的可执行文件。
import {spawn} from 'node:child_process';
import {pathToFileURL} from 'node:url';
import {mkdtempSync, readFileSync, writeFileSync, rmSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {once} from 'node:events';
import assert from 'node:assert/strict';

const demo = new URL('../../我的/看板_演示.html', import.meta.url);
assert.ok(process.argv[2], '请传入 Chrome 或 Edge 的路径');
const html=readFileSync(demo,'utf8');
assert.ok(/<html [^>]* data-demo>/.test(html), '请先生成演示页');
const profile = mkdtempSync(join(tmpdir(), 'dashboard-test-'));
const child = spawn(process.argv[2], [
  '--headless=new', '--no-first-run', '--disable-background-networking', '--disable-extensions',
  '--disable-sync', '--no-default-browser-check', '--remote-debugging-pipe', '--user-data-dir='+profile
], {windowsHide:true, stdio:['ignore','ignore','ignore','pipe','pipe']});

// 浏览器的调试管道以空字节分隔 JSON 消息。不接触正在使用的窗口，也不开放端口。
let id=0, loads=0, sessionId, buffer='';
const pending=new Map(), errors=[];
function call(method, params={}) {
  return new Promise((resolve,reject)=>{
    pending.set(++id, {resolve,reject});
    child.stdio[3].write(JSON.stringify({id,method,params,sessionId})+'\0');
  });
}
function fail(err) {
  for(const {reject} of pending.values()) reject(err);
  pending.clear();
}
child.on('error',fail);
child.on('exit',()=>fail(Error('浏览器已退出')));
child.stdio[4].setEncoding('utf8').on('data', chunk=>{
  const parts=(buffer+chunk).split('\0');
  buffer=parts.pop();
  for(const part of parts) {
    const m=JSON.parse(part);
    if(m.method==='Page.loadEventFired') loads++;
    if(m.method==='Runtime.exceptionThrown') errors.push(m.params.exceptionDetails.text);
    if(m.method==='Network.requestWillBeSent' && !m.params.request.url.startsWith('file:'))
      errors.push('演示页发起了外部请求');
    const job=pending.get(m.id);
    if(!job) continue;
    pending.delete(m.id);
    if(m.error) job.reject(Error(m.error.message));
    else job.resolve(m.result);
  }
});
async function run(fn) {
  const result=await call('Runtime.evaluate', {expression:'('+fn+')()',returnByValue:true,awaitPromise:true});
  if(result.exceptionDetails) throw Error(result.exceptionDetails.exception.description);
  return result.result.value;
}
async function navigate(url) {
  const before=loads;
  await call('Page.navigate',{url});
  for(let i=0;i<200 && loads===before;i++) await new Promise(resolve=>setTimeout(resolve,50));
  assert.ok(loads>before,'本地页面未加载完成');
}
async function size(width) {
  await call('Emulation.setDeviceMetricsOverride',{width,height:980,deviceScaleFactor:1,mobile:false});
}

const timer=setTimeout(()=>child.kill(),45000);
try {
  const {targetId}=await call('Target.createTarget',{url:'about:blank'});
  ({sessionId}=await call('Target.attachToTarget',{targetId,flatten:true}));
  for(const domain of ['Runtime','Page','Network']) await call(domain+'.enable');
  await call('Emulation.setEmulatedMedia',{features:[{name:'prefers-reduced-motion',value:'reduce'}]});
  await navigate(demo.href);
  assert.equal(await run(()=>document.querySelectorAll('nav a').length),3);
  for(const width of [360,768,1280,1920]) {
    await size(width);
    for(const light of [false,true]) {
      if(await run(()=>document.documentElement.classList.contains('light'))!==light)
        await run(()=>document.querySelector('#theme').click());
      const label=width+(light?' 浅色':' 深色');
      assert.deepEqual(await run(()=>{
        return [...document.querySelectorAll('nav a')].map(link=>{
          link.click();
          return document.documentElement.scrollWidth<=innerWidth;
        });
      }),[true,true,true],label+' 页面横向溢出');
      assert.ok(await run(()=>{
        const chart=document.querySelector('.return'), h=chart.querySelector('.hurdle').getBoundingClientRect();
        return h.width>0 && h.left>=0 && h.right<chart.getBoundingClientRect().left &&
          [...chart.querySelectorAll('.yaxis')].every(el=>{
            const r=el.getBoundingClientRect();
            return r.bottom<=h.top || r.top>=h.bottom;
          });
      }),label+' 门槛遮住刻度或曲线');
      if(width===768) assert.ok(await run(()=>{
        const target=document.querySelector('.target');
        const price=target.querySelector('.big').getBoundingClientRect();
        const range=target.querySelector('.footline').getBoundingClientRect();
        return target.querySelector('.symbol').clientWidth>0 && price.right<=range.left && price.bottom>range.top;
      }),'平板上价格和情景区间应并排');
    }
  }
  // 档位带小数、份数很长时，标签的三列也要分得开，不伸出卡片。
  for(const width of [360,768,1280]) {
    await size(width);
    assert.ok(await run(()=>{
      document.querySelector('nav a').click();
      const card=document.querySelector('#overview .chart');
      const rows=[...card.querySelectorAll('.series:not([hidden]) .plotgrid:not([hidden]) .level:not(.top)')];
      const saved=rows[0].innerHTML;
      rows[0].innerHTML='<b>跌 12.5%</b><span>12,345 点</span><em>还差 1234.5678 份</em>';
      const fits=rows.every(row=>{
        const [tier,level,state]=[...row.children].map(el=>{
          const range=document.createRange();
          range.selectNodeContents(el);
          return range.getBoundingClientRect();
        });
        return tier.right<=level.left && level.right<=state.left && state.right<card.getBoundingClientRect().right;
      });
      rows[0].innerHTML=saved;
      return fits;
    }),width+' 档位标签叠字或出界');
  }
  assert.ok(await run(()=>{
    const slider=document.querySelector('.price input');
    slider.value=slider.min;
    slider.dispatchEvent(new Event('input'));
    const [trial,original]=document.querySelectorAll('.price .pin');
    return trial.style.cssText!==original.style.cssText && !original.getClientRects().length;
  }),'试算点应独立于原价');
  await call('Emulation.setEmulatedMedia',{media:'print'});
  assert.ok(await run(()=>{
    const [trial,original]=document.querySelectorAll('.price .pin');
    return !trial.getClientRects().length && original.getClientRects().length &&
      Math.abs(original.getBoundingClientRect().left+original.offsetWidth/2 -
               document.querySelector('.spotline').getBoundingClientRect().left)<1;
  }),'打印显示原价，不能混入试算点');
  await call('Emulation.setEmulatedMedia',{media:'screen',features:[{name:'prefers-reduced-motion',value:'reduce'}]});
  await size(360);
  const checks=await run(()=>{
    const results={};
    const click=el=>el.click(), pick=(el,i)=>{el.selectedIndex=i;el.dispatchEvent(new Event('change'))};
    const fill=(el,x)=>{el.value=x;el.dispatchEvent(new Event('input'))};
    const nav=document.querySelectorAll('nav a');
    click(nav[0]);
    const plot=document.querySelector('#overview .series:not([hidden]) .plotgrid:not([hidden]) .plot');
    const tip=plot.querySelector('.tip');
    const key=k=>plot.dispatchEvent(new KeyboardEvent('keydown',{key:k}));
    const touch=(type)=>plot.dispatchEvent(new PointerEvent(type,{pointerType:'touch',clientX:plot.getBoundingClientRect().left+20,bubbles:true}));
    plot.focus();key('Home');
    const first=tip.textContent;
    key('End');results['键盘切换日期']=!tip.hidden && first!==tip.textContent;
    key('Escape');results['退出读数']=tip.hidden;
    touch('pointerdown');touch('pointerleave');
    results['触屏抬手保留读数']=!tip.hidden;
    document.body.dispatchEvent(new PointerEvent('pointerdown',{bubbles:true}));
    results['点图外收起读数']=tip.hidden;
    touch('pointerdown');
    click(nav[1]);click(nav[0]);
    results['换页清空提示']=tip.hidden;
    for(const cls of ['indexgroup','firm']){
      const dest=document.querySelector('.'+cls);
      const link=document.querySelector('#overview a[href="#'+dest.id+'"]');
      link.focus();click(link);
      results[cls+' 详情键盘焦点']=dest.contains(document.activeElement);
      click(nav[0]);
    }
    click(nav[2]);
    const panel=document.querySelector('.manuscript'), trial=panel.querySelector('.trial');
    const num=trial.querySelector('input[type=number]'), msg=trial.querySelector('[role=status]');
    const price=panel.querySelector('.price input[type=number]'), pin=panel.querySelector('.pin');
    const values=()=>[...trial.querySelectorAll('tbody td:last-child')].map(cell=>cell.textContent).join('|');
    const original=values();
    fill(num,0.135);
    const changed=values();
    fill(num,'');
    results['清空变化量不沿用上次结果']=/^—(\|—)+$/.test(values()) && !!msg.textContent;
    num.dispatchEvent(new Event('blur'));
    results['离开空输入后恢复上次有效值']=values()===changed && num.value==="0.135" && changed!==original && !msg.textContent;
    fill(num,'');
    click(trial.querySelector('button'));
    results['空值时恢复原样']=values()===original && !msg.textContent && num.value==='0';
    fill(price,'');
    results['清空买价隐藏试算点']=pin.hidden && panel.querySelector('output').textContent.includes('买价');
    fill(price,15);
    results['新买价恢复试算点']=!pin.hidden && panel.querySelector('output').textContent.includes('%');
    click(trial.querySelector('button'));
    results['恢复原样']=values()===original && price.value===price.defaultValue;
    const drafts=document.querySelectorAll('.firm .draftHead button');
    fill(num,1);click(drafts[1]);click(drafts[0]);
    results['切换稿件恢复原稿']=values()===original;
    click(drafts[1]);
    const picker=document.querySelector('#firms');
    pick(picker,1);pick(picker,0);
    results['返回公司先显示甲稿']=drafts[0].getAttribute('aria-pressed')==='true' && !panel.closest('.draft').hidden;
    return results;
  });
  assert.deepEqual(Object.keys(checks).filter(k=>!checks[k]),[],'操作检查未通过');
  // 模拟开着页面跨过北京时间 15:00。只改这个测试页里的时钟。
  assert.ok(await run(()=>{
    document.querySelector('nav a').click();
    if(!document.body.innerText.includes('买 20 份')) return false;
    const start=Date.now();
    Date.now=()=>start+5*3600000;
    window.dispatchEvent(new Event('focus'));
    return document.body.innerText.includes('过期了') && !/买 20 份|今天最多/.test(document.body.innerText);
  }),'跨过截止时间后仍显示操作提示');

  await call('Emulation.setScriptExecutionDisabled',{value:true});
  await navigate(demo.href);
  await call('Emulation.setScriptExecutionDisabled',{value:false});
  assert.ok(await run(()=>!document.documentElement.classList.contains('js') &&
    [...document.querySelectorAll('main')].every(el=>el.clientHeight>0) &&
    document.body.innerText.includes('无法检查过期时间') &&
    !document.querySelector('.trial .interactive').getClientRects().length),'关闭脚本时应保留三个页面、日期提示，隐藏试算');

  // 用真实的页面时钟逻辑打开过期样本。逐帧检查，不能只看最终画面。
  const stale=join(profile,'expired.html');
  writeFileSync(stale,html.replace(/data-generated="[^"]+" data-demo/, 'data-generated="2001-01-01T10:00"'));
  await call('Emulation.setCPUThrottlingRate',{rate:6});
  await call('Emulation.setEmulatedMedia',{features:[]});
  await call('Page.addScriptToEvaluateOnNewDocument',{source:'('+function(){
    window.exposed=false;
    window.framesChecked=0;
    function frame(){
      if(document.body){
        window.framesChecked++;
        if(/买 20 份|今天最多/.test(document.body.innerText)) window.exposed=true;
      }
      requestAnimationFrame(frame);
    }
    requestAnimationFrame(frame);
  }+')()'});
  await navigate(pathToFileURL(stale).href);
  await new Promise(resolve=>setTimeout(resolve,1500));
  assert.ok(await run(()=>window.framesChecked>0 && !window.exposed &&
    document.body.innerText.includes('过期了')),'慢速加载时误显示了已过期的操作');
  assert.deepEqual(errors,[]);
  console.log('浏览器检查通过');
} finally {
  if(child.pid && child.exitCode===null && child.signalCode===null) {
    const closed=once(child,'exit');
    await call('Browser.close').catch(()=>child.kill());
    await closed;
  }
  clearTimeout(timer);
  rmSync(profile,{recursive:true,force:true,maxRetries:5});
}
