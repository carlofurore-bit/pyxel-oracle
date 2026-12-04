import { useState, useRef, useEffect, useMemo } from "react";
import { motion, AnimatePresence } from "framer-motion";
import { Card, Spinner } from "./ui";
import { AGENT_COLORS, DISPLAY_SPEED_OPTIONS, btnStyle } from "../constants";

function MLC({ series, height=50, label }) {
  if (!series?.length) return null;
  const av = series.flatMap(s => s.data.map(d => d.value));
  if (av.length < 2) return null;
  const mn=Math.min(...av),mx=Math.max(...av),rg=mx-mn||1;
  const mt=Math.max(...series.flatMap(s=>s.data.map(d=>d.tick)))||1;
  const w=300,h=height,p=3;
  return (<div style={{marginBottom:2}}>
    {label&&<div style={{fontSize:9,color:"#6b7280",marginBottom:1}}>{label}</div>}
    <svg viewBox={`0 0 ${w} ${h}`} style={{width:"100%",height,display:"block"}}>
      <line x1={p} y1={h-p-((0-mn)/rg)*(h-2*p)} x2={w-p} y2={h-p-((0-mn)/rg)*(h-2*p)} stroke="#1e1e32" strokeWidth="0.5" strokeDasharray="4"/>
      {series.map((s,si)=>s.data.length<2?null:(
        <polyline key={si} points={s.data.map(d=>`${p+(d.tick/mt)*(w-2*p)},${h-p-((d.value-mn)/rg)*(h-2*p)}`).join(" ")}
          fill="none" stroke={s.color} strokeWidth="1.5" strokeLinejoin="round" opacity="0.85"/>
      ))}
    </svg>
    <div style={{display:"flex",gap:5,flexWrap:"wrap"}}>
      {series.map((s,i)=>(<div key={i} style={{display:"flex",alignItems:"center",gap:2,fontSize:7}}>
        <div style={{width:4,height:4,borderRadius:1,background:s.color}}/><span style={{color:"#6b7280"}}>{s.name}:</span>
        <span style={{color:s.color,fontWeight:600}}>{s.data.length?Number(s.data[s.data.length-1].value).toLocaleString(undefined,{maximumFractionDigits:0}):"–"}</span>
      </div>))}
    </div>
  </div>);
}

export default function SimulationView({ agents, params, simRunning, simPaused, setSimPaused, simTick, simLogs, simMetrics, simError, onBack }) {
  const [expCo,setExpCo]=useState(null);
  const [spd,setSpd]=useState(parseInt(params.displaySpeed)||3);
  const [vlc,setVlc]=useState(0);
  const [expLog,setExpLog]=useState(null);
  const logEnd=useRef(null);

  useEffect(()=>{if(!simLogs.length){setVlc(0);return}if(vlc>=simLogs.length)return;const t=setTimeout(()=>setVlc(p=>Math.min(p+1,simLogs.length)),spd*1000);return()=>clearTimeout(t)},[simLogs.length,vlc,spd]);
  useEffect(()=>{logEnd.current?.scrollIntoView({behavior:"smooth"})},[vlc]);

  const mt=parseInt(params.maxTicks||52);
  const vl=simLogs.slice(0,vlc), pend=simLogs.length-vlc;

  const cos=useMemo(()=>{const m={};agents.forEach(a=>{const c=a.company||a.name;if(!m[c])m[c]=[];m[c].push(a)});return m},[agents]);
  const cn=Object.keys(cos);
  const cc=useMemo(()=>{const m={};cn.forEach((c,i)=>{m[c]=AGENT_COLORS[i*2]||AGENT_COLORS[i]});return m},[cn]);

  const snap=useMemo(()=>{for(let i=vl.length-1;i>=0;i--){const s=vl[i].capital_snapshot;if(s&&Object.keys(s).length)return s}return{}},[vl]);
  const vt=vl.length>0?(vl[vl.length-1].tick||0):0;

  // ═══ Build 4 chart data series from logs ═══
  const {capS,revS,netS,eqS}=useMemo(()=>{
    const ch={},rh={},nh={},eh={};
    cn.forEach(c=>{ch[c]=[];rh[c]=[];nh[c]=[];eh[c]=[]});
    for(const l of vl){
      if(!l.capital_snapshot)continue;
      if(l.type==="tick_start"||l.type==="revenue"){
        cn.forEach(c=>{if(l.capital_snapshot[c]!=null)ch[c].push({tick:l.tick,value:l.capital_snapshot[c]})});
      }
      if(l.type==="revenue"){
        const co=l.agent, msg=l.message;
        const rm=msg.match(/Rev:\+([\d,]+)/);
        const nm=msg.match(/Net:([+-]?[\d,]+)/);
        const am=msg.match(/Assets:([\d,]+)/);
        if(rm&&rh[co])rh[co].push({tick:l.tick,value:parseFloat(rm[1].replace(/,/g,""))});
        if(nm&&nh[co])nh[co].push({tick:l.tick,value:parseFloat(nm[1].replace(/,/g,""))});
        if(am&&l.capital_snapshot[co]!=null){
          const assets=parseFloat(am[1].replace(/,/g,""));
          eh[co].push({tick:l.tick,value:l.capital_snapshot[co]+assets*0.5}); // equity = cash + 50% asset book value
        }
      }
    }
    return {
      capS:cn.map(c=>({name:c,color:cc[c],data:ch[c]||[]})),
      revS:cn.map(c=>({name:c,color:cc[c],data:rh[c]||[]})).filter(s=>s.data.length>0),
      netS:cn.map(c=>({name:c,color:cc[c],data:nh[c]||[]})).filter(s=>s.data.length>0),
      eqS:cn.map(c=>({name:c,color:cc[c],data:eh[c]||[]})).filter(s=>s.data.length>0),
    };
  },[vl,cn]);

  return (
    <div style={{display:"grid",gridTemplateColumns:"1fr 340px",gap:12}}>
      <div>
        {/* Status bar */}
        <Card style={{marginBottom:6,padding:8}}>
          <div style={{display:"flex",alignItems:"center",gap:8,flexWrap:"wrap"}}>
            {simRunning?<motion.div animate={{opacity:[1,0.3,1]}} transition={{duration:1.5,repeat:Infinity}} style={{width:6,height:6,borderRadius:"50%",background:"#00C853"}}/>
            :<div style={{width:6,height:6,borderRadius:"50%",background:simError?"#FF6B6B":"#6b7280"}}/>}
            <span style={{fontSize:10,fontWeight:700,color:simRunning?"#00C853":simError?"#FF6B6B":"#6b7280"}}>{simRunning?"RUNNING":simError?"FAIL":"DONE"}</span>
            <span style={{fontSize:9,color:"#6b7280"}}>T<strong style={{color:"#e8e8f0"}}>{vt}</strong>/{mt}</span>
            {pend>0&&<span style={{fontSize:8,color:"#F59E0B"}}>{pend}q</span>}
            <div style={{flex:1}}/>
            {DISPLAY_SPEED_OPTIONS.slice(0,4).map(o=>{const a=spd===parseInt(o.value);return<motion.button key={o.value} whileHover={{scale:1.1}} onClick={()=>setSpd(parseInt(o.value))}
              style={{width:18,height:14,borderRadius:2,fontSize:7,fontWeight:700,background:a?"#6C63FF":"#1e1e32",border:"none",color:a?"#000":"#6b7280",cursor:"pointer"}}>{o.value}s</motion.button>})}
            {pend>5&&<motion.button whileHover={{scale:1.05}} onClick={()=>setVlc(simLogs.length)} style={{...btnStyle,fontSize:7,padding:"1px 3px"}}>Skip▶▶</motion.button>}
            {simRunning&&<motion.button whileHover={{scale:1.05}} onClick={()=>setSimPaused(p=>!p)} style={{...btnStyle,fontSize:9,padding:"2px 5px"}}>{simPaused?"▶":"⏸"}</motion.button>}
          </div>
          <div style={{height:2,background:"#1e1e32",borderRadius:2,marginTop:4,overflow:"hidden"}}>
            <motion.div animate={{width:`${mt>0?(vt/mt)*100:0}%`}} transition={{duration:0.5}} style={{height:"100%",background:"linear-gradient(90deg,#6C63FF,#00E5FF)",borderRadius:2}}/>
          </div>
        </Card>

        {/* 4 Charts */}
        <div style={{display:"grid",gridTemplateColumns:"1fr 1fr",gap:6,marginBottom:6}}>
          <Card style={{padding:6}}><MLC series={capS} height={45} label="💵 Capital (Cash)"/></Card>
          <Card style={{padding:6}}>{revS.length?<MLC series={revS} height={45} label="📈 Revenue/Tick"/>
            :<div style={{height:45,display:"flex",alignItems:"center",justifyContent:"center",color:"#3a3a50",fontSize:8}}>Awaiting revenue</div>}</Card>
          <Card style={{padding:6}}>{netS.length?<MLC series={netS} height={45} label="📊 Net Income (Profit/Loss)"/>
            :<div style={{height:45,display:"flex",alignItems:"center",justifyContent:"center",color:"#3a3a50",fontSize:8}}>Awaiting data</div>}</Card>
          <Card style={{padding:6}}>{eqS.length?<MLC series={eqS} height={45} label="🏭 Equity (Cash + 50% Assets)"/>
            :<div style={{height:45,display:"flex",alignItems:"center",justifyContent:"center",color:"#3a3a50",fontSize:8}}>Awaiting data</div>}</Card>
        </div>

        {/* Log */}
        <Card style={{padding:0}}>
          <div style={{padding:"8px 10px",borderBottom:"1px solid #1e1e32",fontSize:11,fontWeight:700,color:"#e8e8f0"}}>Activity Log</div>
          <div style={{height:280,overflowY:"auto",padding:"3px 10px"}}>
            {vl.length===0&&simRunning&&<div style={{display:"flex",alignItems:"center",justifyContent:"center",height:"100%",gap:6}}><Spinner size={18}/><span style={{fontSize:9,color:"#6b7280"}}>Init...</span></div>}
            <AnimatePresence>
              {vl.map((log,i)=>{
                const ai=agents.findIndex(a=>a.name===log.agent);
                const isCo=cn.includes(log.agent);
                const col=ai>=0?AGENT_COLORS[ai]:isCo?(cc[log.agent]||"#6b7280"):"#6b7280";
                const tp=log.type;
                const tags={decision:{t:"analysis",c:"#6C63FF"},revenue:{t:"rev",c:"#00C853"},social:{t:"🧠social",c:"#E040FB"},
                  demand_event:{t:"🏭RFQ",c:"#F59E0B"},contract_award:{t:"🏆WON",c:"#00C853"},contract_lost:{t:"❌LOST",c:"#FF6B6B"},
                  crisis:{t:"🚨CRISIS",c:"#FF6B6B"}};
                const tag=tags[tp];
                const borders={social:"#E040FB",demand_event:"#F59E0B",contract_award:"#00C853",contract_lost:"#FF6B6B",crisis:"#FF6B6B"};
                const bgs={contract_award:"rgba(0,200,83,0.04)",crisis:"rgba(255,107,107,0.05)",demand_event:"rgba(245,158,11,0.03)"};
                const txtColors={social:"#d4a0f0",demand_event:"#fbbf24",contract_award:"#7dcea0",crisis:"#FF6B6B",contract_lost:"#FF6B6B",decision:"#c8c8d8",revenue:"#7dcea0"};
                const isX=expLog===i;
                const lines=log.message.split("\n");
                const isLong=lines.length>3||log.message.length>180;
                const preview=isLong&&!isX?lines.slice(0,2).join("\n")+"...":log.message;
                const bl=borders[tp]; const bg=bgs[tp]||"transparent";
                return(<motion.div key={i} initial={{opacity:0,y:4}} animate={{opacity:1,y:0}} transition={{duration:0.2}}
                  onClick={isLong?()=>setExpLog(isX?null:i):undefined}
                  style={{padding:"5px 0",borderBottom:"1px solid #080812",fontSize:9,lineHeight:1.5,cursor:isLong?"pointer":"default",
                    borderLeft:bl?`3px solid ${bl}`:"none",paddingLeft:bl?5:0,background:bg}}>
                  <div style={{display:"flex",alignItems:"center",gap:3,marginBottom:1}}>
                    <span style={{fontSize:7,color:"#3a3a50",fontFamily:"monospace",minWidth:16}}>T{log.tick??""}</span>
                    <span style={{background:`${col}20`,color:col,borderRadius:2,padding:"0 3px",fontSize:7,fontWeight:700}}>{log.agent||"Sys"}</span>
                    {tag&&<span style={{fontSize:6,color:tag.c,background:`${tag.c}18`,borderRadius:2,padding:"0 2px"}}>{tag.t}</span>}
                    {isLong&&<span style={{fontSize:7,color:"#3a3a50",marginLeft:"auto"}}>{isX?"▲":"▼"}</span>}
                  </div>
                  <div style={{color:txtColors[tp]||"#9ca3af",paddingLeft:1,whiteSpace:"pre-wrap",fontSize:tp==="decision"?9:8}}>{preview}</div>
                </motion.div>);
              })}
            </AnimatePresence>
            <div ref={logEnd}/>
          </div>
        </Card>
        {simError&&<div style={{marginTop:6,padding:"5px 8px",background:"rgba(255,107,107,0.08)",border:"1px solid #FF6B6B",borderRadius:4,fontSize:9,color:"#FF6B6B"}}>{simError}</div>}
      </div>

      {/* ═══ SIDEBAR ═══ */}
      <div>
        <Card style={{marginBottom:6,padding:8}}>
          <div style={{fontSize:9,fontWeight:700,color:"#e8e8f0",marginBottom:5,textTransform:"uppercase",letterSpacing:"0.08em"}}>Companies (T{vt})</div>
          {cn.map((co,ci)=>{
            const cap=snap[co]??parseFloat(params.startingCapital)/cn.length;
            const start=parseFloat(params.startingCapital)/cn.length;
            const d=cap-start; const pc=start>0?((d/start)*100).toFixed(1):"0";
            const isE=expCo===co; const coAgs=cos[co]||[];
            const cpD=capS.find(s=>s.name===co)?.data||[];
            // Count investments from revenue logs
            const lastRevLog=vl.filter(l=>l.type==="revenue"&&l.agent===co).slice(-1)[0];
            const assetMatch=lastRevLog?.message?.match(/Assets:([\d,]+)/);
            const assetVal=assetMatch?parseFloat(assetMatch[1].replace(/,/g,"")):0;
            return(<motion.div key={co} whileHover={{x:1}} onClick={()=>setExpCo(isE?null:co)}
              style={{padding:"5px 7px",marginBottom:4,background:"#0a0a14",border:`1px solid ${isE?cc[co]:"#1e1e32"}`,borderRadius:5,cursor:"pointer"}}>
              <div style={{display:"flex",alignItems:"center",gap:5}}>
                <div style={{width:16,height:16,borderRadius:3,background:cc[co]||"#6C63FF",display:"flex",alignItems:"center",justifyContent:"center",fontSize:8,fontWeight:900,color:"#000"}}>{co[0]}</div>
                <div style={{flex:1,minWidth:0}}>
                  <div style={{fontSize:9,fontWeight:700,color:"#e8e8f0"}}>{co}</div>
                  <div style={{fontSize:7,color:"#6b7280"}}>{coAgs.length} agents</div>
                </div>
                <div style={{textAlign:"right"}}>
                  <div style={{fontSize:10,fontWeight:700,color:cap>start?"#00C853":cap>start*0.9?"#F59E0B":"#FF6B6B"}}>{Number(cap).toLocaleString(undefined,{maximumFractionDigits:0})}</div>
                  <div style={{fontSize:7,color:d>=0?"#00C853":"#FF6B6B"}}>{d>=0?"+":""}{pc}%</div>
                </div>
              </div>
              {isE&&<motion.div initial={{height:0,opacity:0}} animate={{height:"auto",opacity:1}} style={{marginTop:4,paddingTop:4,borderTop:"1px solid #1e1e32"}}>
                {/* Agent list */}
                {coAgs.map(ag=><div key={ag.name} style={{fontSize:7,color:"#6b7280",marginBottom:1}}>
                  <span style={{color:"#e8e8f0",fontWeight:600}}>{ag.name}</span> <span style={{color:"#3a3a50"}}>({ag.role?.split("—")[0]?.trim()})</span>
                  {ag.personality&&<span style={{color:"#E040FB",marginLeft:2}}>[{ag.personality.split(" ")[0]}]</span>}
                  {ag.gender&&<span style={{marginLeft:2}}>{ag.gender}</span>}
                  {ag.charisma>0&&<span style={{color:"#F59E0B",marginLeft:2}}>✦{ag.charisma}</span>}
                </div>)}
                {/* Asset summary */}
                {assetVal>0&&<div style={{marginTop:3,padding:"3px 5px",background:"#0d0d18",borderRadius:3,fontSize:7}}>
                  <div style={{color:"#6b7280",marginBottom:1}}>Assets (book value)</div>
                  <div style={{color:"#F59E0B",fontWeight:700}}>${Number(assetVal).toLocaleString(undefined,{maximumFractionDigits:0})}</div>
                  <div style={{color:"#00E5FF",fontSize:6}}>Equity ≈ ${Number(cap+assetVal*0.5).toLocaleString(undefined,{maximumFractionDigits:0})}</div>
                </div>}
                {cpD.length>1&&<MLC series={[{name:co,color:cc[co],data:cpD}]} height={25} label="Trend"/>}
              </motion.div>}
            </motion.div>);
          })}
        </Card>

        <Card style={{padding:8}}>
          <div style={{fontSize:9,fontWeight:700,color:"#e8e8f0",marginBottom:4,textTransform:"uppercase",letterSpacing:"0.08em"}}>Economy</div>
          {[["Total Cash",Object.values(snap).reduce((s,v)=>s+v,0).toLocaleString(undefined,{maximumFractionDigits:0})],
            ["Active",cn.filter(c=>(snap[c]??1)>0).length+"/"+cn.length],
            ["Tick",`${vt}/${mt}`],
            ["Status",simRunning?`T${simTick}...`:"Done"]].map(([k,v])=>(
            <div key={k} style={{display:"flex",justifyContent:"space-between",padding:"1px 0",borderBottom:"1px solid #080812",fontSize:8}}>
              <span style={{color:"#6b7280"}}>{k}</span><span style={{color:"#e8e8f0",fontWeight:600}}>{v}</span>
            </div>))}
        </Card>

        {!simRunning&&simLogs.length>0&&<motion.button whileHover={{scale:1.02}} onClick={onBack}
          style={{width:"100%",marginTop:6,background:"#1e1e32",border:"1px solid #2a2a40",borderRadius:4,padding:"5px 10px",color:"#e8e8f0",cursor:"pointer",fontSize:9,fontWeight:600,textAlign:"center"}}>← Back</motion.button>}
      </div>
    </div>
  );
}
