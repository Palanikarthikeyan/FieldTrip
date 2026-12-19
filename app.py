from flask import Flask, request, jsonify, render_template_string
import sqlite3, datetime as dt, math, time, csv, io
from pathlib import Path
app=Flask(__name__)
DB=Path(__file__).with_name('tracking.db')
NAMES=['BU','SU','YS','DK','Kiran','Ravi']
COLORS={'Travelling':'#16a34a','Waiting':'#f59e0b','Offline':'#dc2626','Reached':'#2563eb','Service':'#9333ea','Completed':'#0891b2','Off duty':'#64748b'}
def now(): return dt.datetime.now().isoformat(timespec='seconds')
def db():
 c=sqlite3.connect(DB); c.row_factory=sqlite3.Row; return c
def add(c,i,lat,lon,status,source,t=None):
 c.execute('insert into points(engineer,lat,lon,status,source,ts) values(?,?,?,?,?,?)',(i,lat,lon,status,source,t or now()))
def init():
 with db() as c:
  c.execute('create table if not exists points(id integer primary key, engineer integer, lat real, lon real, status text, source text, ts text)')
  if not c.execute('select count(*) from points').fetchone()[0]:
   for day in range(7,-1,-1):
    for i in range(6):
     for k in range(24 if day else 8):
      t=(dt.datetime.now()-dt.timedelta(days=day,minutes=(24-k)*5 if day else (8-k)*2)).isoformat(timespec='seconds')
      lat,lon=position(i,k); add(c,i,lat,lon,phase(k+i*3),'demo',t)
def position(i,k):
 a=k*.13+i*1.05; return 12.9716+.025*math.sin(a)+i*.006,77.5946+.035*math.cos(a)+i*.004
def phase(k): return ['Travelling']*5+['Waiting']*2+['Travelling']*3+['Reached']+['Service']*5+['Completed']+['Travelling']*4+['Offline']*2+['Travelling'] if False else (['Travelling']*5+['Waiting']*2+['Travelling']*3+['Reached']+['Service']*5+['Completed']+['Travelling']*4+['Offline']*2+['Travelling'])[k%24]
init()
@app.get('/api/data')
def data():
 day=request.args.get('day',dt.date.today().isoformat()); source=request.args.get('source','demo')
 with db() as c: rows=[dict(r) for r in c.execute('select * from points where substr(ts,1,10)=? and source=? order by ts,id',(day,source))]
 engineer_ids=request.args.getlist('engineer')
 if engineer_ids:
  try: allowed={int(value) for value in engineer_ids}
  except ValueError: return jsonify(error='Invalid engineer filter'),400
  rows=[row for row in rows if row['engineer'] in allowed]
 return jsonify(rows)
@app.post('/api/step')
def step():
 with db() as c:
  for i in range(6):
   r=c.execute('select count(*) from points where engineer=? and source="demo"',(i,)).fetchone()[0]; s=phase(r+i*3); prev=c.execute('select * from points where engineer=? and source="demo" order by id desc limit 1',(i,)).fetchone(); lat,lon=position(i,r)
   if s!='Travelling' and prev: lat,lon=prev['lat'],prev['lon']
   add(c,i,lat,lon,s,'demo')
 return jsonify(ok=True)
@app.post('/api/point')
def point():
 d=request.get_json(); i=int(d['engineer']); lat=float(d['lat']); lon=float(d['lon']); s=d['status']
 if i not in range(6) or not -90<=lat<=90 or not -180<=lon<=180 or s not in COLORS: return jsonify(error='Invalid data'),400
 with db() as c: add(c,i,lat,lon,s,'device')
 return jsonify(ok=True)
@app.get('/api/export.csv')
def export_csv():
 day=request.args.get('day',dt.date.today().isoformat()); source=request.args.get('source','demo')
 try: engineers={int(value) for value in request.args.getlist('engineer')}
 except ValueError: return jsonify(error='Invalid engineer filter'),400
 with db() as c: rows=[dict(r) for r in c.execute('select * from points where substr(ts,1,10)=? and source=? order by ts,id',(day,source))]
 if request.args.get('filtered') == '1' or request.args.getlist('engineer'): rows=[row for row in rows if row['engineer'] in engineers]
 output=io.StringIO(newline=''); writer=csv.writer(output)
 writer.writerow(['engineer','time','latitude','longitude','status','source'])
 for row in rows: writer.writerow([NAMES[row['engineer']],row['ts'],row['lat'],row['lon'],row['status'],row['source']])
 return app.response_class(output.getvalue(),mimetype='text/csv',headers={'Content-Disposition':'attachment; filename=tracking.csv'})
@app.get('/')
def home(): return render_template_string(HTML,names=NAMES,colors=COLORS)
HTML='''<!doctype html><html><head><meta name="viewport" content="width=device-width, initial-scale=1"><title>FieldTrack</title><link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css"><script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script><style>*{box-sizing:border-box}body{margin:0;background:#eef2f7;font:15px system-ui;color:#17243b}header{background:#14263d;color:white;padding:20px 4%;display:flex;justify-content:space-between;align-items:center}main{padding:20px 4%}button,select,input{padding:10px;border:1px solid #cbd5e1;border-radius:7px;background:white;font:inherit}button{cursor:pointer}button.primary{background:#1766bd;color:white;border:0} .panel{background:white;border-radius:12px;padding:16px;margin-bottom:15px} .layout{display:grid;grid-template-columns: minmax(0,2fr) minmax(260px,1fr);gap:16px}#map{height:480px;background:#e2e8f0}.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(120px,1fr));gap:10px}.metric{background:white;padding:14px;border-radius:10px}.metric b{font-size:25px;display:block}.person{padding:12px 0;border-bottom:1px solid #eee;cursor:pointer}.dot{display:inline-block;width:12px;height:12px;border-radius:50%;margin-right:6px}small{color:#64748b}#events{max-height:220px;overflow:auto} @media(max-width:760px){.layout{grid-template-columns:1fr}#map{height:350px}}.employee-filter{display:inline-block;position:relative;vertical-align:middle;min-width:160px}.employee-filter summary{cursor:pointer;padding:10px;border:1px solid #cbd5e1;border-radius:7px;background:white;white-space:nowrap}.filter-menu{position:absolute;top:100%;left:0;min-width:210px;background:white;border:1px solid #cbd5e1;border-radius:7px;padding:8px;z-index:2000;box-shadow:0 6px 20px #0002}.filter-menu label{display:flex;align-items:center;gap:8px;padding:8px;cursor:pointer}.filter-menu label:hover{background:#eef2f7}.filter-menu input{accent-color:#1766bd;width:17px;height:17px}.filter-menu button{width:100%;margin-top:5px}</style></head><body><header><strong>FIELDTRACK / Service operations</strong><button onclick="toggle()">Engineer / Admin</button></header><main><section id="admin"><h1>Live engineer monitoring</h1><div class="panel"><select id="source"><option value="demo">Simulation</option><option value="device">Real device</option></select> <input type="date" id="day"> <details id="filter" class="employee-filter"><summary id="filter-title">All engineers</summary><div class="filter-menu"><label><input type="checkbox" id="all-engineers" checked> <b>All engineers</b></label><div id="engineer-options"></div><button type="button" id="clear-engineers">Clear selection</button></div></details> <button class="primary" id="play">Start simulation</button> <button id="today">Today</button> <button id="export">Export CSV</button><p><small>Demo routes are synthetic, not actual road routes. Offline means last known location.</small></p></div><div class="cards" id="metrics"></div><br><div class="layout"><div class="panel"><div id="map"></div><p id="legend"></p></div><div class="panel"><h3>Engineer status</h3><div id="people"></div></div></div><div class="panel"><h3>Activity notifications / history</h3><div id="events"></div></div></section><section id="mobile" hidden class="panel"><h2>Engineer check-in</h2><p>Location is shared only after you start tracking. Stop at end of duty.</p><select id="who"></select><p id="gps">GPS not started</p><button class="primary" onclick="startGPS()">Start GPS</button> <button onclick="stopGPS()">Stop GPS / end duty</button><p id="actions"></p><p><small>Keep this page open. HTTPS is required on mobile. This prototype has no authentication.</small></p></section></main><script>const names={{names|tojson}}, colors={{colors|tojson}}; const $=id=>document.getElementById(id); let map=L.map('map').setView([12.9716,77.5946],11), layer=L.layerGroup().addTo(map); L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png',{attribution:'© OpenStreetMap contributors',maxZoom:19}).addTo(map); let timer=null,rows=[],watch=null,last=null,status='Travelling'; const localDay=()=>new Date(Date.now()-new Date().getTimezoneOffset()*60000).toISOString().slice(0,10); $('day').value=localDay(); const selected=new Set(names.map((n,i)=>i));
const checks=[];
names.forEach((n,i)=>{ $('who').add(new Option(n,i)); const label=document.createElement('label'), cb=document.createElement('input'); cb.type='checkbox'; cb.checked=true; cb.onchange=()=>{if(cb.checked)selected.add(i);else selected.delete(i);syncFilter();refresh();}; checks.push(cb);label.append(cb,document.createTextNode(n));$('engineer-options').append(label); });
function syncFilter(){checks.forEach((cb,i)=>cb.checked=selected.has(i));$('all-engineers').checked=selected.size===names.length;$('all-engineers').indeterminate=selected.size>0&&selected.size<names.length;$('filter-title').textContent=selected.size===names.length?'All engineers':selected.size===0?'Select engineers':selected.size<=2?names.filter((n,i)=>selected.has(i)).join(', '):selected.size+' engineers selected';}
$('all-engineers').onchange=()=>{selected.clear();if($('all-engineers').checked)names.forEach((n,i)=>selected.add(i));syncFilter();refresh();};
$('clear-engineers').onclick=()=>{selected.clear();syncFilter();refresh();};
document.addEventListener('click',e=>{if(!$('filter').contains(e.target))$('filter').open=false;});
document.addEventListener('keydown',e=>{if(e.key==='Escape'&&$('filter').open){$('filter').open=false;$('filter-title').focus();}});syncFilter(); $('legend').innerHTML=Object.entries(colors).map(([s,c])=>`<span class="dot" style="background:${c}"></span>${s} &nbsp;`).join(''); function toggle(){ $('admin').hidden=!$('admin').hidden;$('mobile').hidden=!$('mobile').hidden;if(!$('admin').hidden)setTimeout(()=>map.invalidateSize(),50); } function dist(a,b){let r=Math.PI/180,x=(b.lat-a.lat)*r,y=(b.lon-a.lon)*r;let h=Math.sin(x/2)**2+Math.cos(a.lat*r)*Math.cos(b.lat*r)*Math.sin(y/2)**2;return 6371*2*Math.asin(Math.min(1,Math.sqrt(h)));} async function refresh(){let res=await fetch('/api/data?'+new URLSearchParams({day:$('day').value,source:$('source').value}));rows=await res.json();layer.clearLayers();let people=[],events=[],counts={},total=0;names.forEach((n,i)=>{if(!selected.has(i))return;let p=rows.filter(x=>x.engineer===i);if(!p.length)return;let end=p.at(-1),s=end.status,km=0,travel=0,service=0; if($('source').value==='device'&&$('day').value===localDay()&&s!=='Off duty'&&Date.now()-new Date(end.ts)>60000)s='Offline';counts[s]=(counts[s]||0)+1; p.forEach((x,j)=>{let prev=p[j-1];if(!prev||prev.status!==x.status)events.push({n,...x});if(prev){let mins=Math.max(0,(new Date(x.ts)-new Date(prev.ts))/60000);if(prev.status==='Travelling')travel+=mins;if(prev.status==='Service')service+=mins;if(x.status!=='Offline'&&prev.status!=='Offline'){km+=dist(prev,x);L.polyline([[prev.lat,prev.lon],[x.lat,x.lon]],{color:colors[x.status],weight:4}).addTo(layer);}else L.circleMarker([prev.lat,prev.lon],{color:colors.Offline,radius:5}).addTo(layer);}});total+=km;L.circleMarker([end.lat,end.lon],{radius:10,color:'white',weight:2,fillColor:colors[s],fillOpacity:1}).bindTooltip(n+' · '+s,{permanent:true,direction:'top'}).addTo(layer);people.push(`<div class="person" onclick="map.setView([${end.lat},${end.lon}],14)"><b>${n}</b> <span class="dot" style="background:${colors[s]}"></span>${s}<br><small>${km.toFixed(1)} km · travel ${Math.round(travel)} min · service ${Math.round(service)} min<br>Last update ${end.ts.slice(11)}</small></div>`);});$('people').innerHTML=people.join('')||'No records';$('metrics').innerHTML=[['Engineers',people.length],['Travelling',counts.Travelling||0],['Waiting',counts.Waiting||0],['Offline',counts.Offline||0],['At customer',(counts.Reached||0)+(counts.Service||0)],['Recorded km',total.toFixed(1)]].map(([k,v])=>`<div class="metric"><small>${k}</small><b>${v}</b></div>`).join('');$('events').innerHTML=events.sort((a,b)=>b.ts.localeCompare(a.ts)).map(x=>`<div class="person"><span class="dot" style="background:${colors[x.status]}"></span>${x.ts.replace('T',' ')} · ${x.n} · ${x.status}</div>`).join('')||'No activity';} $('play').onclick=()=>{if(timer){clearInterval(timer);timer=null;$('play').textContent='Start simulation';return;} $('source').value='demo';$('day').value=localDay();const tick=async()=>{await fetch('/api/step',{method:'POST'});refresh()};tick();timer=setInterval(tick,4000);$('play').textContent='Pause simulation';};$('today').onclick=()=>{$('day').value=localDay();refresh()};['source','day'].forEach(k=>$(k).onchange=refresh);$('export').onclick=()=>{let params=new URLSearchParams({day:$('day').value,source:$('source').value,filtered:'1'});selected.forEach(i=>params.append('engineer',i));let a=document.createElement('a');a.href='/api/export.csv?'+params.toString();a.download='tracking.csv';a.click();};async function send(){if(!last)return;try{let r=await fetch('/api/point',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({engineer:+$('who').value,lat:last.latitude,lon:last.longitude,status})});$('gps').textContent=r.ok?'GPS sent · '+status:'Update failed';}catch(e){$('gps').textContent='Connection lost; update not saved';}}function startGPS(){if(!navigator.geolocation){$('gps').textContent='GPS unavailable';return;}if(watch!==null)return;status='Travelling';$('who').disabled=true;watch=navigator.geolocation.watchPosition(p=>{last=p.coords;send()},e=>$('gps').textContent=e.message,{enableHighAccuracy:true});}function stopGPS(){if(watch!==null){navigator.geolocation.clearWatch(watch);watch=null;status='Off duty';send();last=null;}$('who').disabled=false;}Object.keys(colors).filter(s=>!['Offline','Off duty'].includes(s)).forEach(s=>{let b=document.createElement('button');b.textContent=s;b.style.margin='4px';b.onclick=()=>{if(watch===null){$('gps').textContent='Start GPS first';return;}status=s;send()};$('actions').append(b)});setInterval(()=>{if(watch!==null)send();if(!timer)refresh()},15000);refresh();</script></body></html>'''
if __name__=='__main__': app.run(host='127.0.0.1',port=5000)
