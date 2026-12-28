'use strict';
// 与 valuation.py 的 parts、expected、implied_return、shifted 同步。
// 先生成逐年的现金路径，折现率二分时只重复折现，不改变输入。
function forecast(c,s){
 const at=(x,i)=>Array.isArray(x)?x[i]:x;
 const flows=[], g=s.terminal_growth/100;
 let residual,assets=0;
 if(c.model==='bank'){
  let book=c.bvps;
  for(let i=0;i<c.years;i++){
   const eps=book*at(s.roe,i)/100,div=eps*at(s.payout,i)/100;
   flows.push(div);book+=eps-div;
  }
  residual=book*(s.terminal_roe/100-g);
 }else{
  let revenue=c.last_year.revenue,profit;
  for(let i=0;i<c.years;i++){
   revenue*=1+at(s.revenue_growth,i)/100;
   profit=revenue*at(s.net_margin,i)/100;
   flows.push(profit*at(s.cash_conversion,i)/100*(i===0?c.first_year_share/100:1));
  }
  const last=at(s.revenue_growth,c.years-1);
  for(let j=1;j<=s.fade_years;j++){
   const growth=last+(s.terminal_growth-last)*j/s.fade_years;
   profit*=1+growth/100;
   flows.push(profit*(1-Math.max(growth,0)/s.fade_return));
  }
  residual=profit*(1+g)*(1-Math.max(s.terminal_growth,0)/s.terminal_return);
  assets=c.net_financial_assets/c.shares;
 }
 return rate=>{
  const r=rate/100,n=c.model==='bank'?1:c.shares;
  if(r<=g)return null;
  let pv=0,fade=0,t=c.first_cash_in_years;
  for(let i=0;i<c.years;i++)pv+=flows[i]/(1+r)**(t+i);
  t+=c.years-1;
  for(let i=c.years;i<flows.length;i++)fade+=flows[i]/(1+r)**(++t);
  return pv/n+fade/n+residual/(r-g)/(1+r)**t/n+assets;
 };
}
function calculate(c,price=c.price){
 const paths=c.scenarios.map(s=>forecast(c,s));
 const average=rate=>{
  let total=0;
  for(const [i,path] of paths.entries()){
   const v=path(rate);
   if(v===null)return null;
   total+=v*c.scenarios[i].probability/100;
  }
  return total;
 };
 let low=Math.max(...c.scenarios.map(s=>s.terminal_growth))+.05,high=60,annual=null;
 if(average(low)>=price&&average(high)<=price){
  for(let i=0;i<80;i++){
   const mid=(low+high)/2;
   if(average(mid)>price)low=mid;else high=mid;
  }
  annual=(low+high)/2;
 }
 return [average(c.required_return),annual,...paths.map(f=>f(c.required_return))];
}
function shifted(c,changes){
 const scenarios=c.scenarios.map(source=>{
  const s={...source};
  for(const [key,d] of Object.entries(changes)){
   if(key!=='required_return')s[key]=Array.isArray(s[key])?s[key].map(x=>x+d):s[key]+d;
  }
  return s;
 });
 return {...c,scenarios,required_return:c.required_return+(changes.required_return||0)};
}
function matches(actual,expected){
 return actual.length===expected.length&&actual.every((v,i)=>{
  const x=expected[i];
  return x===null?v===null:Number.isFinite(v)&&Math.abs(x-v)<=1e-9*(Math.abs(x)||1);
 });
}
