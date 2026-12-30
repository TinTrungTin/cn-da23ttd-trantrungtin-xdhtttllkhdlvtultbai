// Run from backend after validate_national34.py. No remote map requests here.
import { readFileSync, readdirSync, writeFileSync } from 'node:fs'
import { mapScope, groupMarkers } from '../frontend/src/components/mapData.js'
import { describeBudget } from '../frontend/src/components/budgetDisplay.js'
const folder = '__pycache__/vn34/'
const results = {}
for (const file of readdirSync(folder).filter(x => /^(off[01]|live)\d\d\.json$/.test(x))) {
  const {result} = JSON.parse(readFileSync(folder+file,'utf8'))
  if (!result.itinerary) continue
  const {days,trip_route:r,budget_summary:s} = result.itinerary
  const all = mapScope(r,days,'all',true)
  let ok = all.points.every(p => Number.isFinite(p.lat) && Number.isFinite(p.lng))
  for (const day of days) {
    const scope = mapScope(r,days,String(day.day),true)
    ok &&= scope.legs.length === r.legs.filter(l => l.day === day.day).length &&
      scope.paths.every(l => l.day===day.day && ['osrm','estimate'].includes(l.source)) &&
      all.points.filter(p=>p.day===day.day).every(p=>scope.points.some(a=>a.id===p.id))
  }
  const groups = groupMarkers(all.points,p=>[p.lng*10000,p.lat*10000])
  const grouped = groups.flatMap(g=>g.points)
  ok &&= grouped.length===all.points.length && all.points.every(p=>grouped.includes(p))
  const b = describeBudget(s,days)
  const budgetOK = b.total===s.estimated_total && b.over===(s.estimated_total>s.budget)
    && b.complete===s.is_complete && Math.abs(b.utilization-100*s.estimated_total/s.budget)<1e-6
  results[file.slice(0,-5)]={ok,budgetOK,markers:all.points.length,groups:groups.length,
    missing:all.missing,paths:all.paths.length,real:all.paths.filter(l=>l.source==='osrm').length,
    estimated:all.paths.filter(l=>l.source==='estimate').length}
}
writeFileSync(folder+'ui.json',JSON.stringify(results))
console.log('Plans checked',Object.keys(results).length)
