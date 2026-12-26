/* Governor charts (Chart.js). Shared by Money This Week and the Dashboard.
   Every color on a chart has a legend entry that says what it means. */
const GC = {green:'#16a34a', red:'#dc2626', grey:'#cbd5e1', blue:'#2563eb', lightblue:'#60a5fa', dark:'#1f2937',
            amber:'#d97706', purple:'#7c3aed', teal:'#0d9488', pink:'#db2777', slate:'#64748b', lime:'#65a30d'};
/* 10 clearly different hues (Tableau 10): no two greens, no two blues. Used for charts with many series. */
const CAT = ['#4e79a7','#f28e2b','#59a14f','#e15759','#b07aa1','#edc948','#76b7b2','#ff9da7','#9c755f','#17becf'];
const OTHER_GREY = '#bab0ac';
const _charts = {};
function _mk(id, cfg){ const c=document.getElementById(id); if(!c||typeof Chart==='undefined') return null;
  if(_charts[id]) _charts[id].destroy(); _charts[id]=new Chart(c,cfg); return _charts[id]; }
function _legend(items){ return {position:'bottom', onClick:null,
  labels:{generateLabels:()=>items.map(([t,c,dash])=>({text:t,fillStyle:c,strokeStyle:c,lineDash:dash||[],lineWidth:2}))}}; }
const _money = v => (v<0?'-$':'$')+Math.abs(Math.round(v)).toLocaleString();

/* Monthly: bars = profit after ads (green/red, grey for Nov-Dec), line = ad spend. */
function chartMonthly(id, m){
  if(!m||!m.length) return;
  const peak=r=>['11','12'].includes(r.month.slice(5,7));
  _mk(id,{data:{labels:m.map(r=>r.month),datasets:[
    {type:'bar',order:2,label:'Profit after ads',data:m.map(r=>r.profit_after_ads),
     backgroundColor:m.map(r=>peak(r)?GC.grey:(r.profit_after_ads>=0?GC.green:GC.red))},
    {type:'line',order:1,label:'Ad spend',data:m.map(r=>r.spend),borderColor:GC.blue,backgroundColor:GC.blue,tension:0}]},
    options:{maintainAspectRatio:false,interaction:{mode:'index',intersect:false},
      plugins:{legend:_legend([['Profit after ads (money left after paying for ads)',GC.green],
        ['Loss after ads (ads cost more than the margin they brought)',GC.red],
        ['Nov-Dec gift peak (profit after ads, not comparable)',GC.grey],['Ad spend',GC.blue]]),
        tooltip:{callbacks:{label:c=>c.dataset.label+': '+_money(c.parsed.y)}}},
      scales:{y:{title:{display:true,text:'$ per month'}}}}});
}

/* Spend test tracker: weekly bars (blue baseline, green test), baseline pace and stop line. */
function chartTest(id, t){
  if(!t||!(t.weekly||{}).weeks||!t.weekly.weeks.length) return;
  const w=t.weekly.weeks, n=w.length, flat=v=>Array(n).fill(v);
  _mk(id,{data:{labels:w.map(x=>x.from+(x.days<7?' (part week)':'')),datasets:[
    {type:'bar',order:2,label:'Week',data:w.map(x=>x.net),backgroundColor:w.map(x=>x.phase==='test'?GC.green:GC.lightblue)},
    {type:'line',order:1,label:'Baseline pace',data:flat(t.weekly.baseline_pace),borderColor:GC.dark,borderDash:[6,4],pointRadius:0},
    {type:'line',order:1,label:'Stop line',data:flat(t.weekly.stop_line),borderColor:GC.red,pointRadius:0}]},
    options:{maintainAspectRatio:false,
      plugins:{title:{display:true,text:t.campaign+': $'+t.budget_before+' to $'+t.budget_test+' a day'},
        legend:_legend([['Baseline week (old budget)',GC.lightblue],['Test week (new budget)',GC.green],
          ['Baseline pace (average baseline week)',GC.dark,[6,4]],['Stop line (two test weeks below it: go back)',GC.red]]),
        tooltip:{callbacks:{label:c=>c.dataset.label+': '+_money(c.parsed.y)}}},
      scales:{y:{title:{display:true,text:'Profit after ads, $ per week'}}}}});
}

/* This year vs last year, week by week (profit after ads). */
function chartYoY(id, rows){
  if(!rows||!rows.length) return;
  _mk(id,{type:'line',data:{labels:rows.map(r=>r.week),datasets:[
    {label:'This year',data:rows.map(r=>r.profit_after_ads),borderColor:GC.green,backgroundColor:GC.green,tension:0},
    {label:'Same week last year',data:rows.map(r=>r.ly_profit_after_ads),borderColor:GC.slate,borderDash:[6,4],
     backgroundColor:GC.slate,tension:0}]},
    options:{maintainAspectRatio:false,interaction:{mode:'index',intersect:false},
      plugins:{legend:_legend([['This year: profit after ads per week',GC.green],['Same week last year',GC.slate,[6,4]]]),
        tooltip:{callbacks:{label:c=>c.dataset.label+': '+_money(c.parsed.y)+' ('+
          (c.datasetIndex? rows[c.dataIndex].ly_orders : rows[c.dataIndex].orders)+' orders)'}}},
      scales:{y:{title:{display:true,text:'Profit after ads, $ per week'}},x:{title:{display:true,text:'Week starting (Monday)'}}}}});
}

/* Profit by product line, month by month (stacked, before ads). */
function chartLines(id, byMonth){
  const months=Object.keys(byMonth||{}).sort().slice(-12);
  if(!months.length) return;
  const tot={}; months.forEach(m=>Object.entries(byMonth[m]).forEach(([l,v])=>tot[l]=(tot[l]||0)+v));
  const lines=Object.keys(tot).sort((a,b)=>tot[b]-tot[a]);
  const top=lines.slice(0,9), rest=lines.slice(9);
  const series=top.map((l,i)=>({label:l,data:months.map(m=>Math.round(byMonth[m][l]||0)),backgroundColor:CAT[i]}));
  if(rest.length) series.push({label:'All other lines',data:months.map(m=>Math.round(rest.reduce((s,l)=>s+(byMonth[m][l]||0),0))),backgroundColor:OTHER_GREY});
  _mk(id,{type:'bar',data:{labels:months,datasets:series},
    options:{maintainAspectRatio:false,interaction:{mode:'index',intersect:false},
      plugins:{legend:{position:'bottom'},tooltip:{callbacks:{label:c=>c.dataset.label+': '+_money(c.parsed.y)}}},
      scales:{x:{stacked:true},y:{stacked:true,title:{display:true,text:'Profit before ads, $ per month'}}}}});
}

/* Google position by week per money search; 1 is the top. Triangles = Governor changed that page. */
function chartPositions(id, qs){
  qs=(qs||[]).filter(q=>(q.weeks||[]).length);
  if(!qs.length) return;
  const weeks=[...new Set(qs.flatMap(q=>q.weeks.map(w=>w.week)))].sort();
  const pal=CAT;
  const ws=d=>{const x=new Date(d+'T00:00:00Z');x.setUTCDate(x.getUTCDate()-((x.getUTCDay()+6)%7));return x.toISOString().slice(0,10);};
  const ds=[];
  qs.forEach((q,i)=>{const by=Object.fromEntries(q.weeks.map(w=>[w.week,w.position]));
    const marks=new Set((q.changes||[]).filter(c=>!c.undone).map(c=>ws(c.date)));
    ds.push({label:'"'+q.query+'"',data:weeks.map(w=>by[w]??null),borderColor:pal[i%pal.length],
      backgroundColor:pal[i%pal.length],spanGaps:true,tension:0,borderWidth:2,
      pointStyle:weeks.map(w=>marks.has(w)?'triangle':'circle'),pointRadius:weeks.map(w=>marks.has(w)?7:0)});});
  _mk(id,{type:'line',data:{labels:weeks,datasets:ds},
    options:{maintainAspectRatio:false,interaction:{mode:'nearest',intersect:false},
      plugins:{legend:{position:'bottom'},tooltip:{callbacks:{label:c=>c.dataset.label+': position '+c.parsed.y}}},
      scales:{y:{reverse:true,min:1,title:{display:true,text:'Google position (1 = top)'}},
              x:{title:{display:true,text:'Week starting (Monday)'}}}}});
}
