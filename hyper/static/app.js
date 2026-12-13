'use strict'
const $=id=>document.getElementById(id)
const fmt=n=>n.toLocaleString('pt-BR',{maximumFractionDigits:1})
function bytes(n){
  let i=0
  while(n>=1024 && i<4){n/=1024;i++}
  return fmt(n)+' '+['B','KiB','MiB','GiB','TiB'][i]
}
const date=t=>new Date(t*1000).toLocaleString('pt-BR')
let token='',timer,toastTimer,initialized=false,samples=[]
function toast(msg){
  $('toast').textContent=msg
  $('toast').hidden=false
  clearTimeout(toastTimer)
  toastTimer=setTimeout(()=>$('toast').hidden=true,4500)
}
function el(tag,text,parent,cls){
  const node=document.createElement(tag)
  if(text!==null)node.textContent=text
  if(cls)node.className=cls
  parent.append(node)
  return node
}
function canvas(id){
  const c=$(id),ratio=Math.min(devicePixelRatio,2),w=c.clientWidth,h=c.clientHeight
  c.width=w*ratio;c.height=h*ratio
  const ctx=c.getContext('2d')
  ctx.scale(ratio,ratio)
  return [ctx,w,h]
}
function waves(){
  const [c,w,h]=canvas('waves')
  for(let i=0;i<68;i++){
    c.beginPath()
    for(let x=0;x<=w;x+=2){
      const t=x/w
      const y=h*(.48+.21*Math.sin(t*5.4-.75+i*.012)+.15*Math.sin(t*8.3+1.1+i*.032))+(i-30)*1.6
      c.lineTo(x,y)
    }
    c.strokeStyle='rgba(38,115,255,'+(.035+.43*Math.pow(Math.sin(i/68*Math.PI),6))+')'
    c.lineWidth=.9;c.stroke()
  }
}
function chart(){
  const [c,w,h]=canvas('chart')
  const max=Math.max(1024,...samples.flatMap(s=>[s.up,s.down]))
  c.font='11px monospace';c.fillStyle='#8798af'
  for(let n=0;n<=4;n++){
    const y=9+(h-20)*n/4
    c.fillText(bytes(max*(1-n/4)),0,y+3)
    c.fillRect(77,y,w-77,.2)
  }
  for(const [k,color] of [['down','#408aff'],['up','#64e8d6']]){
    let first
    c.beginPath()
    for(const s of samples){
      const x=w-(w-77)*(Date.now()-s.t)/120000
      first??=x
      c.lineTo(x,h-11-(h-20)*s[k]/max)
    }
    c.strokeStyle=color;c.lineWidth=2;c.stroke()
    c.lineTo(w,h-11);c.lineTo(first,h-11)
    const grad=c.createLinearGradient(0,0,0,h)
    grad.addColorStop(0,color+'66');grad.addColorStop(1,color+'05')
    c.fillStyle=grad;c.fill()
  }
}
const icons=['M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z','M12 3v12m-5-5 5 5 5-5M4 16v4h16v-4','M3 12a9 9 0 1 0 3-6L3 9m0-5v5h5m4-2v6l3 2','M14 12a5 5 0 1 0-2-2l-9 9v3h4v-3h3z','M4 6h16M4 12h16M4 18h16M8 4v4m8 2v4M9 16v4','M2 12h5l3-8 4 16 3-8h5']
document.querySelectorAll('nav button').forEach((b,i)=>{
  const svg=document.createElementNS('http://www.w3.org/2000/svg','svg')
  svg.setAttribute('viewBox','0 0 24 24')
  const path=document.createElementNS(svg.namespaceURI,'path')
  path.setAttribute('d',icons[i]);svg.append(path);b.prepend(svg)
  b.onclick=()=>{
    document.querySelector('.selected').classList.remove('selected')
    b.classList.add('selected')
    $('title').textContent=b.textContent
    document.querySelectorAll('main section').forEach(s=>s.hidden=s.id!==b.dataset.page)
    if(b.dataset.page==='overview')chart()
  }
})
$('more').onclick=()=>document.querySelector('[data-page="library"]').click()
$('logout').onclick=()=>location.replace('/')
async function api(path,method='GET',data){
  const r=await fetch(path,{method,headers:{Authorization:'Bearer '+token,'Content-Type':'application/json'},body:JSON.stringify(data)})
  if(!r.ok)throw Error((await r.json()).error?.message||'Falha na solicitação')
  return r.json()
}
function row(parent,title,detail='',right=''){
  const r=el('div',null,parent,'row'),body=el('div',title,r)
  if(detail)el('p',detail,body)
  if(right)el('span',right,r)
  return r
}
function list(id,items,empty,build){
  const target=$(id);target.replaceChildren()
  if(!items.length)el('div',empty,target,'empty')
  for(const item of items)build(target,item)
}
function action(parent,label,path){
  el('button',label,parent).onclick=async()=>{
    if(!confirm(label+' este item? A ação é permanente.'))return
    try{await api(path,'DELETE');await refresh()}catch(e){toast(e.message)}
  }
}
const states={cached:'Em cache',processing:'Metadados',queued:'Na fila',downloading:'Baixando',failed:'Falha'}
function job(p,j){
  const r=row(p,j.name,[states[j.status],j.reason,j.size?bytes(j.bytes)+' de '+bytes(j.size):'',j.speed?bytes(j.speed)+'/s':''].filter(Boolean).join(' • '))
  if(j.size && j.status!=='cached')el('progress',null,r.firstChild).value=j.bytes/j.size
  if(p.id==='jobs')action(r,'Remover','/admin/jobs/'+j.id)
}
$('power').onclick=async()=>{
  const mode=$('power').dataset.mode
  try{
    $('power').disabled=true
    await api('/admin/power/'+mode,'POST',{})
    await refresh()
  }catch(e){toast(e.message)}finally{$('power').disabled=false}
}
$('purge').onclick=async()=>{
  if(!confirm('Apagar torrents completos fora de reprodução para todos os usuários?'))return
  try{
    const result=await api('/admin/cache','DELETE')
    toast(result.removed+' torrents removidos')
    await refresh()
  }catch(e){toast(e.message)}
}
function render(data){
  const cloud=data.cloud
  $('server').textContent='HyperDebrid '+(cloud.enabled?'ligado':'desligado')
  $('mode').textContent=cloud.platform+' / 1080p'
  $('power').dataset.mode=cloud.enabled?'off':'on'
  $('power').textContent=cloud.enabled?'Desligar servidor':'Ligar servidor'
  $('address').textContent=cloud.local?'Acesso local • Execute scripts/lan.sh para usar a TV':data.base
  $('signals').replaceChildren()
  el('span',cloud.peers+' peers • '+cloud.limit+' vagas de download',$('signals'))
  cloud.checks.forEach((v,i)=>el('span','Comet '+(i+1)+' • '+(!v?'Desativado':v.ok?'Online · '+v.ms+' ms':'Sem resposta'),$('signals'),v&&!v.ok?'warn':''))
  $('budget').textContent='Limite efetivo de '+bytes(cloud.capacity)+' conforme a cota e o espaço livre.'

  const sum=k=>data.jobs.reduce((a,j)=>a+j[k],0)
  const down=sum('speed'),up=sum('upload')
  const active=data.jobs.filter(j=>['processing','downloading'].includes(j.status))
  const cached=data.jobs.filter(j=>j.status==='cached')
  samples=samples.filter(s=>s.t>Date.now()-120000)
  samples.push({t:Date.now(),down,up})
  $('live').textContent='Conectado';$('live').className='ok'
  $('stats').replaceChildren()
  for(const [text,value,unit,icon] of [['Download',bytes(down),'/s','↓'],['Upload',bytes(up),'/s','↑'],['Downloads ativos',active.length,'','↓'],['Arquivos em cache',cached.reduce((n,j)=>n+j.files.length,0),'','≡']]){
    const card=el('article',null,$('stats'))
    el('b',icon,el('div',text,card,'line'))
    el('strong',value,card);el('em',unit,card)
  }
  chart()
  $('resources').replaceChildren()
  for(const [name,n] of [['CPU',data.cpu],['RAM',data.ram]]){
    if(n===null){row($('resources'),name,'','Sem leitura');continue}
    el('progress',null,row($('resources'),name,'',fmt(n)+'%').firstChild).value=n/100
  }
  row($('resources'),'Conexões','Limite atual',String(cloud.connections))
  row($('resources'),'CPU / SoC','Temperatura',cloud.temperature==null?'Sem leitura':fmt(cloud.temperature)+' °C')
  if(data.start_ms!=null)row($('resources'),'Último início','Primeiro bloco no servidor',fmt(data.start_ms)+' ms')
  const rec=cloud.recovery
  for(const [name,v] of Object.entries(rec.services||{})){
    row($('resources'),name,(v.rss?bytes(v.rss)+' • ':'')+v.recoveries+' recuperações',v.status)
  }
  if(rec.dns)row($('resources'),'DuckDNS','',rec.dns)
  if(rec.expiry)row($('resources'),'HTTPS',[rec.tls,rec.renewal].filter(Boolean).join(' • '),date(rec.expiry))
  row($('resources'),'Espaço livre','',bytes(data.free))
  list('active',data.streams,'Nenhuma reprodução em andamento.',(p,s)=>row(p,s.name,bytes(s.bytes)+' • '+bytes(s.buffer||0)+' à frente'+(s.start_ms!=null?' • '+fmt(s.start_ms)+' ms':''),bytes(s.speed)+'/s'))
  list('queue',data.jobs.filter(j=>j.status!=='cached').slice(0,4),'Fila vazia.',job)
  list('jobs',data.jobs,'Nenhum download registrado.',job)
  list('plays',data.history,'Sem transferências recentes.',(p,h)=>row(p,h.name,date(h.ts),h.failed?'Falha':bytes(h.bytes)))
  list('events',data.events,'Sem eventos.',(p,e)=>row(p,e.message,date(e.time)))
  list('users',data.users,'Nenhuma chave criada.',(p,u)=>action(row(p,u.name,u.profile==='universal'?'Todos os formatos':'Preferir H.264'), 'Revogar','/admin/keys/'+u.uid))
  const net=data.network
  $('network').replaceChildren()
  row($('network'),'Porta de escuta',net.listening?'Aberta no dispositivo':'Indisponível',String(net.port))
  row($('network'),'DHT',net.dht?'Em execução':'Desativada',net.nodes===null?'Aguardando':net.nodes+' nós')
  list('libtorrent',data.jobs,'Sem torrents.',(p,j)=>{
    const d=j.diagnostics
    const parts=[states[j.status],d.metadata?'Com metadados':'Aguardando metadados',
      j.peers+' peers conectados',d.seeds+' seeds',d.known+' peers conhecidos',d.candidates+' candidatos',
      d.trackers+' trackers',d.announces+' anúncios',d.tracker_peers+' peers reportados pelos trackers',d.dht_peers+' reportados pela DHT',
      d.tracker_errors+' falhas de tracker',d.tracker_error?'Último código '+d.tracker_error+' • '+d.tracker_message:'',
      d.archive?'Archive • '+d.archive+' • '+bytes(d.web_bytes)+' • '+bytes(d.web_rate)+'/s':'',
      d.web,d.playback,d.last_error,j.reason]
    row(p,j.name,parts.filter(Boolean).join(' · '))
  })
  $('health').replaceChildren()
  data.providers.forEach((v,i)=>row($('health'),'Comet '+(i+1),v.ts?date(v.ts):'Sem consulta',v.ok?v.count+' resultados • '+v.ms+' ms':v.ts?'Indisponível':''))
  if(!initialized){
    const opts=data.options
    for(const key of ['days','quota','ttl','timeout'])$('settings').elements[key].value=opts[key]
    data.providers.forEach((_,i)=>{
      const l=el('label',null,$('providers')),box=el('input',null,l)
      box.type='checkbox';box.value=i;box.checked=opts.enabled.includes(i)
      l.append('Comet '+(i+1))
    })
    initialized=true
  }
}
async function refresh(){
  clearTimeout(timer)
  try{
    const data=await api('/admin/status')
    $('gate').hidden=true;$('dashboard').hidden=false
    render(data)
  }catch(e){
    $('live').textContent='Desconectado';$('live').className=''
    if(!initialized){toast(e.message);return}
  }
  timer=setTimeout(refresh,3000)
}
function install(key,url){
  $('generated').value=key;$('manifest').value=url
  $('launch').href=url.replace(/^https?:/,'stremio:')
  $('install').showModal()
}
$('close').onclick=()=>$('install').close()
$('install').onclose=()=>{$('generated').value=$('manifest').value='';$('launch').removeAttribute('href')}
$('copy').onclick=async()=>{
  $('manifest').select()
  try{await navigator.clipboard.writeText($('manifest').value);$('copy').textContent='Copiado!'}catch{$('copy').textContent='Selecione e copie'}
  setTimeout(()=>$('copy').textContent='Copiar URL',1800)
}
$('newKey').onsubmit=async e=>{
  e.preventDefault()
  try{
    const data=await api('/admin/keys','POST',Object.fromEntries(new FormData(e.target)))
    e.target.reset();install(data.key,data.manifest);await refresh()
  }catch(e){toast(e.message)}
}
$('settings').onsubmit=async e=>{
  e.preventDefault()
  const data=Object.fromEntries([...new FormData(e.target)].map(([k,v])=>[k,Number(v)]))
  data.enabled=[...document.querySelectorAll('#providers input:checked')].map(b=>Number(b.value))
  try{await api('/admin/settings','PUT',data);toast('Configurações salvas')}catch(e){toast(e.message)}
}
const configure=location.pathname.endsWith('/configure')
if(configure){
  $('intro').textContent='Instalar no Stremio'
  $('prompt').textContent='Use a chave individual criada no painel. Instale uma vez e sincronize os dispositivos pela conta do Stremio.'
  $('label').textContent='Chave individual'
  $('submit').textContent='Gerar link de instalação'
  $('switch').href='/';$('switch').textContent='Voltar ao painel'
  if(location.pathname.startsWith('/addon/'))$('secret').value=location.pathname.split('/')[2]
}
$('login').onsubmit=async e=>{
  e.preventDefault()
  const key=$('secret').value.trim()
  $('secret').value=''
  if(configure){
    if(!/^[a-zA-Z0-9_-]{43}$/.test(key))return toast('Chave individual inválida')
    const url=location.origin+'/addon/'+key+'/manifest.json'
    try{await api(url);install(key,url)}catch(e){toast(e.message)}
  }else{token=key;await refresh()}
}
window.onresize=()=>{if(!$('gate').hidden)waves();else chart()}
waves()
