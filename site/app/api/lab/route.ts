import { env } from 'cloudflare:workers';
import { isRecord } from '../../../lib/workspace-contract';
import { dates, definition, replay, defaultName, defaultHypothesis } from '../../research';
export const dynamic='force-dynamic';
const reply=(data:unknown,status=200)=>Response.json(data,{status,headers:{'Cache-Control':'private, no-store'}});
function database(){if(!env.DB)throw Error('Missing DB');return env.DB;}
async function state(){
 const db=database();
 const [f,r]=await db.batch<Record<string,unknown>>([
   db.prepare('SELECT id,name,hypothesis,percentile,definition,created_at FROM factors ORDER BY id DESC'),
   db.prepare('SELECT factor_id,day,result,created_at FROM replays ORDER BY factor_id DESC,day'),
 ]);
 return {factors:f.results,runs:r.results.map(row=>({...row,result:JSON.parse(String(row.result))}))};
}
export async function GET(){try{return reply(await state());}catch{return reply({error:'云端记录暂时无法读取，请重试。'},503);}}
export async function POST(req:Request){
 const origin=req.headers.get('origin');
 if(origin && origin!==new URL(req.url).origin)return reply({error:'请求来源无效。'},403);
 if(!req.headers.get('content-type')?.includes('application/json'))return reply({error:'需提供 JSON。'},415);
 let body;
 try{body=await req.json();}catch{return reply({error:'无效输入。'},400);}
 if(!isRecord(body))return reply({error:'无效输入。'},400);
 const db=database();
 try{
  if(body.action==='initialize'){
   const identity=JSON.stringify([definition,defaultName,defaultHypothesis,20]);
   const timestamp=new Date().toISOString();
   const insert=db.prepare('INSERT INTO factors(identity,name,hypothesis,percentile,definition,created_at) SELECT ?,?,?,?,?,? WHERE NOT EXISTS (SELECT 1 FROM factors WHERE identity=?)')
    .bind(identity,defaultName,defaultHypothesis,20,definition,timestamp,identity);
   const records=([0,1] as const).map(index=>{
    const data=replay(index,20);
    return db.prepare('INSERT INTO replays(factor_id,day,result,created_at) SELECT id,?,?,? FROM factors WHERE identity=? ON CONFLICT(factor_id,day) DO NOTHING')
     .bind(data.date,JSON.stringify(data),timestamp,identity);
   });
   await db.batch([insert,...records]);
   return reply(await state());
  }
  if(body.action==='save'){
   const name=typeof body.name==='string'?body.name.trim():'';
   const hypothesis=typeof body.hypothesis==='string'?body.hypothesis.trim():'';
   const percentile=body.percentile;
   if(!name||name.length>70||!hypothesis||hypothesis.length>600||typeof percentile!=='number'||![10,20,30].includes(percentile))
      return reply({error:'请填写因子名称、假设并选择有效分位。'},400);
   const identity=JSON.stringify([definition,name,hypothesis,percentile]);
   await db.prepare('INSERT INTO factors(identity,name,hypothesis,percentile,definition,created_at) VALUES (?,?,?,?,?,?) ON CONFLICT(identity) DO NOTHING')
    .bind(identity,name,hypothesis,percentile,definition,new Date().toISOString()).run();
   const row=await db.prepare('SELECT id FROM factors WHERE identity=?').bind(identity).first<{id:number}>();
   return reply({id:row?.id,...await state()});
  }
  if(body.action==='replay'){
   if(!Number.isSafeInteger(body.factorId)||!dates.some(day=>day===body.date))return reply({error:'无效的版本或交易日。'},400);
   const f=await db.prepare('SELECT id,percentile,definition FROM factors WHERE id=?').bind(body.factorId).first<{id:number,percentile:number,definition:string}>();
   if(!f)return reply({error:'找不到已保存的版本。'},404);
   if(f.definition!==definition)return reply({error:'此规则版本需要对应版本的回放引擎。'},409);
   const index=body.date===dates[0]?0:1;
   if(index===1 && !(await db.prepare('SELECT id FROM replays WHERE factor_id=? AND day=?').bind(f.id,dates[0]).first()))return reply({error:'请先完成首个交易日。'},409);
   const data=replay(index,f.percentile);
   await db.prepare('INSERT INTO replays(factor_id,day,result,created_at) VALUES(?,?,?,?) ON CONFLICT(factor_id,day) DO NOTHING')
    .bind(f.id,data.date,JSON.stringify(data),new Date().toISOString()).run();
   return reply({id:f.id,...await state()});
  }
  return reply({error:'无法识别的操作。'},400);
 }catch{return reply({error:'云端操作暂未确认，请重新读取记录后重试。'},503);}
}
