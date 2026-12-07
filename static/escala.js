/* Escala de Trabalho — lógica única da escala (origem: protótipo escala_trabalho.html).
   O estado vem de GET /api/escala e é gravado com PUT /api/escala. */
(function(){
'use strict';
const NAVEGADOR=typeof document!=='undefined'&&!!document.getElementById&&!!document.getElementById('app');
const DIAS=['Dom','Seg','Ter','Qua','Qui','Sex','Sáb'];
const DIASX=['domingo','segunda-feira','terça-feira','quarta-feira','quinta-feira','sexta-feira','sábado'];
const MESES=['jan','fev','mar','abr','mai','jun','jul','ago','set','out','nov','dez'];
const MESESX=['Janeiro','Fevereiro','Março','Abril','Maio','Junho','Julho','Agosto','Setembro','Outubro','Novembro','Dezembro'];
const VIEWS=[['calendario','🗓️ Calendário'],['colaboradores','👥 Por colaborador'],['dia','📍 Quem trabalha'],['feriados','📌 Feriados e eventos'],['ajustes','⚙️ Ajustes']];
const TIPOS={nacional:['Feriado nacional','#dc2626'],estadual:['Feriado estadual','#ea580c'],municipal:['Feriado municipal','#7c3aed'],facultativo:['Ponto facultativo','#64748b'],outro:['Outro feriado','#0891b2'],evento:['Evento','#2563eb']};
const UFS='AC AL AP AM BA CE DF ES GO MA MT MS MG PA PB PR PE PI RJ RN RS RO RR SC SP SE TO'.split(' ');
const API='/api/escala';
const $=s=>document.querySelector(s);
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const pad=n=>String(n).padStart(2,'0');
const fmt=d=>d.getFullYear()+'-'+pad(d.getMonth()+1)+'-'+pad(d.getDate());
const parse=s=>{const m=/^(\d{4})-(\d{2})-(\d{2})$/.exec(s||'');return m?new Date(+m[1],m[2]-1,+m[3]):null};
const add=(d,n)=>new Date(d.getFullYear(),d.getMonth(),d.getDate()+n);
const br=d=>pad(d.getDate())+'/'+pad(d.getMonth()+1);
const brA=d=>br(d)+'/'+d.getFullYear();
const longa=d=>DIASX[d.getDay()]+', '+d.getDate()+' de '+MESESX[d.getMonth()].toLowerCase()+' de '+d.getFullYear();
const hoje=()=>{const t=new Date();return new Date(t.getFullYear(),t.getMonth(),t.getDate())};
const outra=t=>t==='verde'?'amarela':'verde';
const has=(o,k)=>Object.prototype.hasOwnProperty.call(o,k);
const norm=s=>String(s||'').normalize('NFD').replace(/[̀-ͯ]/g,'').trim().toLowerCase();
const uid=()=>Date.now().toString(36)+Math.random().toString(36).slice(2,7);
function dataBR(s){s=String(s||'').trim();let m=/^(\d{4})-(\d{2})-(\d{2})/.exec(s);if(m)return m[1]+'-'+m[2]+'-'+m[3];m=/^(\d{1,2})\/(\d{1,2})\/(\d{4})$/.exec(s);if(m)return m[3]+'-'+pad(m[2])+'-'+pad(m[1]);return null}
function tipoDe(s,nome){const t=norm(s);if(/carnaval|corpus/i.test(nome||'')&&(t==='national'||t==='nacional'||!t))return 'facultativo';if(/^(nac|national)/.test(t))return 'nacional';if(/^(est|state)/.test(t))return 'estadual';if(/^(mun|munic|city)/.test(t))return 'municipal';if(/facult|ponto|optional/.test(t))return 'facultativo';if(/^even/.test(t))return 'evento';return t?'outro':'nacional'}

const lerPadrao=()=>JSON.parse(document.getElementById('estado').textContent);
let est=NAVEGADOR?migrar(lerPadrao()):null;
let carregando=NAVEGADOR,erroStatus='',salvando=false,rev=0,sujo=false,hist=[],busca='',S=[],FER=new Map(),EVT=new Map(),somenteLeitura=false,msgStatus='',diaSel=null,filtroFer='todos',msgFer='';

function migrar(o){
  if(!Array.isArray(o.feriados)){o.feriados=[];for(const l of String(o.feriadosExtras||'').split('\n')){const r=/^(\S+)\s+(.+)$/.exec(l.trim());const d=r&&dataBR(r[1]);if(d)o.feriados.push({id:uid(),data:d,nome:r[2],tipo:'outro',origem:'manual'})}}
  if(o.usarNacionais===undefined)o.usarNacionais=o.feriadosNacionais!==false;
  delete o.feriadosExtras;delete o.feriadosNacionais;
  o.eventos=Array.isArray(o.eventos)?o.eventos:[];o.ignorados=Array.isArray(o.ignorados)?o.ignorados:[];
  o.local=o.local||{uf:'CE',municipio:'Fortaleza'};o.folgas=o.folgas||{};o.sabados=o.sabados||{};o.v=2;return o}

function nomeEq(t){return t==='nenhuma'?'Ninguém':(est.equipes[t]?.nome||t)}
function sab0(){const d=parse(est.inicio)||new Date(2026,11,19);return add(d,(6-d.getDay()+7)%7)}
function baseTeam(w){return w%2===0?est.equipeInicio:outra(est.equipeInicio)}
function teamSab(w){return est.sabados[fmt(add(sab0(),7*w))]||baseTeam(w)}
function semFolgaInicial(w){return w===0&&est.semanaInicialSemFolga}
function kFor(T,w){let k=0;for(let i=0;i<w;i++)if(baseTeam(i)===T&&!semFolgaInicial(i))k++;return k}
function baseFolgas(w){const T=teamSab(w),r=[[],[],[],[],[]];if(T==='nenhuma'||semFolgaInicial(w))return r;const m=est.equipes[T].membros,k=kFor(T,w);m.forEach((n,i)=>r[(i+k)%5].push(n));return r}

/* ---------- feriados ---------- */
function pascoa(y){const a=y%19,b=Math.floor(y/100),c=y%100,d=Math.floor(b/4),e=b%4,f=Math.floor((b+8)/25),g=Math.floor((b-f+1)/3),h=(19*a+b-d-g+15)%30,i=Math.floor(c/4),k=c%4,l=(32+2*e+2*i-h-k)%7,m=Math.floor((a+11*h+22*l)/451),x=h+l-7*m+114;return new Date(y,Math.floor(x/31)-1,(x%31)+1)}
function nacionaisOffline(y){
  const r=[['01-01','Confraternização mundial'],['04-21','Tiradentes'],['05-01','Dia do trabalho'],['09-07','Independência do Brasil'],['10-12','Nossa Senhora Aparecida'],['11-02','Finados'],['11-15','Proclamação da República'],['12-25','Natal']].map(([md,n])=>({data:y+'-'+md,nome:n,tipo:'nacional'}));
  if(y>=2024)r.push({data:y+'-11-20',nome:'Dia da consciência negra',tipo:'nacional'});
  const p=pascoa(y);r.push({data:fmt(add(p,-48)),nome:'Carnaval',tipo:'facultativo'},{data:fmt(add(p,-47)),nome:'Carnaval',tipo:'facultativo'},{data:fmt(add(p,-2)),nome:'Sexta-feira Santa',tipo:'nacional'},{data:fmt(add(p,60)),nome:'Corpus Christi',tipo:'facultativo'});
  return r.map(f=>Object.assign(f,{id:'nac|'+f.data+'|'+f.nome,origem:'offline'}))}
function anos(){const s=sab0(),a=add(s,-6).getFullYear(),b=add(s,7*(est.semanas-1)).getFullYear(),r=[];for(let y=a;y<=b;y++)r.push(y);return r}
function visivel(f){const L=est.local||{};
  if(f.tipo==='estadual')return !f.uf||!L.uf||f.uf===L.uf;
  if(f.tipo==='municipal')return (!f.municipio||!L.municipio||norm(f.municipio)===norm(L.municipio))&&(!f.uf||!L.uf||f.uf===L.uf);
  return true}
function listaFeriados(){ // feriados com data concreta nos anos do período
  const out=[],ys=anos();
  ys.forEach(y=>{
    const api=est.feriados.filter(f=>f.origem==='brasilapi'&&f.data.startsWith(y+'-'));
    if(est.usarNacionais)(api.length?api:nacionaisOffline(y)).forEach(f=>out.push(f));
    est.feriados.filter(f=>f.origem!=='brasilapi').forEach(f=>{if(f.anual){out.push(Object.assign({},f,{data:y+f.data.slice(4)}))}else if(f.data.startsWith(y+'-'))out.push(f)});
  });
  return out.filter(f=>!est.ignorados.includes(f.id)).sort((a,b)=>a.data.localeCompare(b.data))}
function montaMapas(){FER=new Map();EVT=new Map();
  listaFeriados().filter(visivel).forEach(f=>{if(!FER.has(f.data))FER.set(f.data,[]);const l=FER.get(f.data);if(!l.some(z=>norm(z.nome)===norm(f.nome)))l.push(f)});
  est.eventos.forEach(e=>{if(!EVT.has(e.data))EVT.set(e.data,[]);EVT.get(e.data).push(e)})}
const ferNomes=k=>(FER.get(k)||[]).map(f=>f.nome).join(', ');

function calc(){
  montaMapas();const out=[],s0=sab0();
  for(let w=0;w<est.semanas;w++){
    const sab=add(s0,7*w),dom=add(sab,-6),T=teamSab(w),b=baseFolgas(w),dias=[];
    for(let d=0;d<5;d++){const dt=add(dom,d+1),k=fmt(dt),man=has(est.folgas,k);dias.push({dt,k,folgas:man?est.folgas[k]:b[d],man})}
    const al=[];
    if(T!=='nenhuma'&&!semFolgaInicial(w)){
      const cnt={};est.equipes[T].membros.forEach(n=>cnt[n]=0);
      dias.forEach(x=>x.folgas.forEach(n=>{if(has(cnt,n))cnt[n]++;else al.push(n+' tem folga em '+br(x.dt)+', mas a equipe dele(a) não trabalha neste sábado')}));
      for(const n in cnt){if(cnt[n]===0)al.push(n+' está sem folga na semana');else if(cnt[n]>1)al.push(n+' está com '+cnt[n]+' folgas na semana')}
    }
    dias.forEach(x=>{const f=FER.get(x.k);if(f&&x.folgas.length)al.push('Folga de '+x.folgas.join(', ')+' cai em '+f.map(z=>z.nome+' ('+TIPOS[z.tipo][0].toLowerCase()+')').join(', ')+' — '+br(x.dt))});
    out.push({w,dom,sab,T,dias,al,sabMan:has(est.sabados,fmt(sab))});
  }
  return out}
function marca(n){const t=esc(n);return busca&&n.toLowerCase().includes(busca)?'<span class="marca">'+t+'</span>':t}
function semanaDe(dt){return S.find(s=>dt>=s.dom&&dt<=s.sab)}
function totalAlertas(){return S.reduce((a,s)=>a+s.al.length,0)}
function chips(k){return (FER.get(k)||[]).map(f=>`<span class="chip${f.tipo==='facultativo'?' fac':''}" style="--c:${TIPOS[f.tipo][1]}" title="${esc(TIPOS[f.tipo][0]+': '+f.nome)}">${esc(f.nome)}</span>`).join('')+(EVT.get(k)||[]).map(e=>`<span class="chip" style="--c:${TIPOS.evento[1]}" title="${esc('Evento: '+e.titulo)}">📌 ${esc(e.titulo)}</span>`).join('')}
function pillTipo(t){return `<span class="pill pill-t${t==='facultativo'?' fac':''}" style="--c:${TIPOS[t][1]}">${TIPOS[t][0]}</span>`}

function infoDia(dt){
  const s=semanaDe(dt);if(!s)return null;
  const dow=dt.getDay(),sup=[...est.equipes.verde.membros,...est.equipes.amarela.membros];
  const r={dt,s,trab:[],folga:[],sob:[],outrosTrab:[],outrosFolga:[]};
  if(dow===0){r.folga=sup;est.setores.forEach(x=>r.outrosFolga.push([x.nome,x.pessoas]));return r}
  if(dow===6){if(s.T!=='nenhuma'){r.trab=est.equipes[s.T].membros;r.folga=est.equipes[outra(s.T)].membros;r.sob=[est.equipes[s.T].sobreaviso].filter(Boolean)}else r.folga=sup;est.setores.forEach(x=>r.outrosFolga.push([x.nome,x.pessoas]));return r}
  const f=s.dias[dow-1].folgas;r.folga=f;r.trab=sup.filter(n=>!f.includes(n));est.setores.forEach(x=>r.outrosTrab.push([x.nome,x.pessoas]));return r}

/* ---------- render ---------- */
function visoesDisponiveis(){return somenteLeitura?VIEWS.filter(([id])=>id!=='ajustes'):VIEWS}
function view(){const h=location.hash.slice(1);return visoesDisponiveis().some(v=>v[0]===h)?h:'calendario'}
function render(){S=calc();
  const v=view(),hj=hoje(),inf=infoDia(hj),hk=fmt(hj);
  const prox=S.find(s=>s.sab>=hj);
  const proxFer=[...FER.entries()].filter(([k,l])=>k>=hk&&l.some(f=>f.tipo!=='facultativo')).sort()[0];
  let resumoHoje;
  if(!inf)resumoHoje='fora do período da escala (início '+brA(S[0].dom)+')';
  else if(hj.getDay()===0)resumoHoje='domingo, folga geral';
  else if(hj.getDay()===6)resumoHoje='sábado da equipe '+esc(nomeEq(inf.s.T));
  else resumoHoje=inf.folga.length?'folga de '+inf.folga.map(esc).join(', '):'ninguém de folga';
  if(FER.has(hk))resumoHoje+=' · '+esc(ferNomes(hk));
  const nAl=totalAlertas();
  const status=erroStatus?'<button class="box box-critico" data-a="recarregar" title="Recarregar a página">⚠️ '+esc(erroStatus)+'</button>':carregando?'<span class="box box-info">⏳ Carregando do servidor…</span>':somenteLeitura?'<span class="box box-atencao">🔒 Somente leitura</span>':salvando?'<span class="box box-info">⏳ Salvando…</span>':sujo?'<span class="box box-atencao">● Alterações não salvas</span>':'<span class="box box-ok">✔ '+esc(msgStatus||'Salvo no servidor')+'</span>';
  $('#app').innerHTML=`
  <div class="topo-fixo" id="painelTopo">
    <div class="linha-cabecalho"><h2>Escala de Trabalho — Suporte</h2>
      <div class="search-box"><input type="search" id="busca" class="search-input" placeholder="Destacar colaborador..." value="${esc(busca)}" aria-label="Destacar colaborador"></div></div>
    <nav class="botoes" aria-label="Navegação da escala">
      ${visoesDisponiveis().map(([id,t])=>`<a href="#${id}" class="btn${v===id?' ativo':''}">${t}</a>`).join('')}
      <span class="separador-menu"></span>
      <button class="btn" data-a="desfazer" ${hist.length?'':'disabled'} title="Desfazer última alteração">↶ Desfazer</button>
      <button class="btn btn-primario" data-a="salvar" ${sujo&&!somenteLeitura&&!salvando?'':'disabled'}>💾 Salvar alterações</button>
      <button class="btn" data-a="excel" title="Copia a escala para colar no Excel">📋 Copiar para Excel</button>
      <button class="btn" data-a="backup">💽 Backup</button>
      <button class="btn" data-a="imprimir">🖨️ Imprimir</button>
    </nav>
    <div class="header-info">
      <h3>Hoje (${DIAS[hj.getDay()].toLowerCase()} ${br(hj)}): <span style="font-weight:500">${resumoHoje}</span></h3>
      <div class="resumo-boxes">
        ${prox?`<span class="box ${prox.T==='verde'?'box-ok':prox.T==='amarela'?'box-atencao':'box-info'}">📅 Próx. sábado ${br(prox.sab)}: ${esc(nomeEq(prox.T))}${prox.T!=='nenhuma'&&est.equipes[prox.T].sobreaviso?' · sobreaviso '+esc(est.equipes[prox.T].sobreaviso):''}</span>`:''}
        ${proxFer?`<span class="box box-info">📌 Próx. feriado ${br(parse(proxFer[0]))}: ${esc(proxFer[1].filter(f=>f.tipo!=='facultativo').map(f=>f.nome).join(', '))}</span>`:''}
        ${nAl?`<button class="box box-critico" data-a="ver-alertas">⚠️ ${nAl} alerta${nAl>1?'s':''}</button>`:'<span class="box box-ok">✔ Sem conflitos</span>'}
        ${status}
      </div>
    </div>
  </div>
  <main class="container" id="conteudo"></main>`;
  renderConteudo();
}
function renderConteudo(){const v=view(),c=$('#conteudo');if(!c)return;
  const ro=somenteLeitura?'<div class="aviso-ro">Você está vendo esta escala em modo somente leitura. Para editar, entre com um usuário que tenha a permissão de Horários.</div>':'';
  c.innerHTML=ro+({calendario:vCal,colaboradores:vColab,dia:vDia,feriados:vFer,ajustes:vAjustes}[v])()}

function dataCel(d){return `<div class="num"><b>${d.getDate()}</b>${MESES[d.getMonth()]}</div>`}
function faixaMes(s){
  const dias=[s.dom,...s.dias.map(x=>x.dt),s.sab],i1=dias.findIndex(d=>d.getDate()===1);
  const nome=d=>MESESX[d.getMonth()]+' de '+d.getFullYear();
  if(s.w===0)return i1>0?nome(s.dom)+' → '+nome(dias[i1]):nome(s.dom);
  return i1>=0?nome(dias[i1]):''}
function vCal(){const hj=fmt(hoje());
  const linhas=S.map(s=>{
    const fm=faixaMes(s);
    const cls=(d,k)=>(d.getDate()===1?' ini-mes':'')+(k===hj?' hoje':'');
    const dk=fmt(s.dom);
    const dom=`<td class="dom clic${cls(s.dom,dk)}" tabindex="0" data-a="cel" data-k="${dk}" title="${esc(longa(s.dom))}">${dataCel(s.dom)}<span class="nm">Folga</span>${chips(dk)}</td>`;
    const dias=s.dias.map(x=>{
      const clicavel=!somenteLeitura||x.folgas.length>0;
      return `<td class="dia${clicavel?' clic':''}${x.man?' man':''}${cls(x.dt,x.k)}" ${clicavel?`tabindex="0" data-a="cel" data-k="${x.k}"`:''} title="${esc(longa(x.dt))}${somenteLeitura?'':' — clique para editar'}">${dataCel(x.dt)}${x.folgas.map(n=>`<span class="nm">${marca(n)}${FER.has(x.k)?' ⚠️':''}</span>`).join('')}${chips(x.k)}</td>`;
    }).join('');
    const sb=s.T!=='nenhuma'?est.equipes[s.T].sobreaviso:'',sk=fmt(s.sab);
    const sab=`<td class="sab-${s.T} clic${s.sabMan?' man':''}${cls(s.sab,sk)}" tabindex="0" data-a="cel" data-k="${sk}" title="${esc(longa(s.sab))}${somenteLeitura?'':' — clique para editar'}">${dataCel(s.sab)}<span class="equipe">${esc(nomeEq(s.T))}</span>${sb?`<span class="sob">Sobreaviso: ${marca(sb)}</span>`:''}${chips(sk)}</td>`;
    return (fm?`<tr class="mes"><td colspan="8">${fm}</td></tr>`:'')+`<tr class="t-${s.T}"><td class="sem">${s.w+1}${s.al.length?`<br><span class="alerta-sem" title="${esc(s.al.join('\n'))}">⚠️</span>`:''}</td>${dom}${dias}${sab}</tr>`}).join('');
  const al=S.filter(s=>s.al.length);
  return `<div class="card"><h3>Rodízio de folgas — ${brA(S[0].dom)} a ${brA(S[S.length-1].sab)}</h3>
  <p class="dica">O nome no dia útil é quem está de folga. No sábado aparecem a equipe que trabalha e o supervisor de sobreaviso. ${somenteLeitura?'Clique em um dia com folgas para consultar quem folga.':'Clique em qualquer dia para editar a folga ou incluir feriados e eventos.'}</p>
  <div class="scroll"><table class="cal"><thead><tr><th>Sem.</th>${DIAS.map(d=>`<th>${d}</th>`).join('')}</tr></thead><tbody>${linhas}</tbody></table></div>
  <div class="legenda"><span><i class="sw" style="background:var(--sab-verde-bg);border-bottom:3px solid var(--verde)"></i>Sábado ${esc(est.equipes.verde.nome)}</span><span><i class="sw" style="background:var(--sab-amarela-bg);border-bottom:3px solid var(--amarela)"></i>Sábado ${esc(est.equipes.amarela.nome)}</span><span><i class="sw" style="background:var(--domingo)"></i>Domingo</span>${['nacional','estadual','municipal','outro','evento'].map(t=>`<span><i class="sw" style="background:${TIPOS[t][1]}"></i>${TIPOS[t][0]}</span>`).join('')}<span><i class="sw" style="border:1px dashed ${TIPOS.facultativo[1]}"></i>Ponto facultativo</span><span><i class="sw" style="background:#4f46e5"></i>Início do mês</span><span><i class="sw" style="background:var(--cor-primaria);border-radius:50%"></i>Ajustado manualmente</span></div></div>
  <div class="card" id="alertas"><h3>Alertas da escala</h3>${al.length?'<ul class="lista-alertas">'+al.map(s=>s.al.map(a=>`<li><strong>Semana ${s.w+1} (${br(s.dom)}–${br(s.sab)}):</strong> ${esc(a)}</li>`).join('')).join('')+'</ul>':'<p class="dica" style="margin:0">Nenhum conflito: cada técnico da equipe do sábado tem exatamente uma folga na semana.</p>'}</div>
  <div class="card"><h3>Escala fixa (segunda a sexta, folga sábado e domingo)</h3><table><thead><tr><th>Setor</th><th>Pessoas</th></tr></thead><tbody>${est.setores.map(x=>`<tr><td>${esc(x.nome)}</td><td>${x.pessoas.map(marca).join(', ')}</td></tr>`).join('')}<tr><td>Sobreaviso de sábado</td><td>Equipe ${esc(est.equipes.verde.nome)}: ${marca(est.equipes.verde.sobreaviso)} · Equipe ${esc(est.equipes.amarela.nome)}: ${marca(est.equipes.amarela.sobreaviso)}</td></tr></tbody></table></div>`}

function vColab(){
  const linhas=[];
  ['verde','amarela'].forEach(t=>est.equipes[t].membros.filter(n=>!busca||n.toLowerCase().includes(busca)).forEach(n=>{
    let sabs=0,folgas=0;
    const cel=S.map(s=>{const ds=s.dias.filter(x=>x.folgas.includes(n));folgas+=ds.length;const trab=s.T===t;if(trab)sabs++;
      return `<td class="f">${ds.map(x=>DIAS[x.dt.getDay()]+' '+br(x.dt)+(FER.has(x.k)?' ⚠️':'')).join(', ')||(trab?'':'<span style="color:var(--cor-texto-suave)">—</span>')}${trab?'<span class="tag-sab">Sáb</span>':''}</td>`}).join('');
    linhas.push(`<tr><td><strong>${marca(n)}</strong></td><td><span class="pill pill-${t}">${esc(est.equipes[t].nome)}</span></td>${cel}<td class="n">${sabs}</td><td class="n">${folgas}</td></tr>`)}));
  const sup=['verde','amarela'].map(t=>{const n=est.equipes[t].sobreaviso;return n?`<tr><td><strong>${marca(n)}</strong></td><td>Supervisão (sobreaviso ${esc(est.equipes[t].nome)})</td><td class="n">${S.filter(s=>s.T===t).length}</td></tr>`:''}).join('');
  return `<div class="card"><h3>Folgas por colaborador</h3><p class="dica">Cada coluna é uma semana, identificada pelo sábado. “Sáb” indica que o técnico trabalha naquele sábado.</p>
  <div class="scroll"><table class="colab"><thead><tr><th>Colaborador</th><th>Equipe</th>${S.map(s=>`<th class="w-${s.T}">Sáb ${br(s.sab)}</th>`).join('')}<th>Sábados</th><th>Folgas</th></tr></thead><tbody>${linhas.join('')||`<tr><td colspan="${S.length+4}">Nenhum colaborador encontrado.</td></tr>`}</tbody></table></div></div>
  <div class="card"><h3>Sobreaviso aos sábados</h3><table><thead><tr><th>Supervisor</th><th>Função</th><th class="n">Sábados no período</th></tr></thead><tbody>${sup}</tbody></table></div>`}

function vDia(){
  if(!diaSel){const h=hoje();diaSel=h<S[0].dom||h>S[S.length-1].sab?add(S[0].dom,1):h}
  const inf=infoDia(diaSel),k=fmt(diaSel);
  const acaoDia=!somenteLeitura||inf?.folga.length?`<button class="btn" data-a="cel" data-k="${k}">${somenteLeitura?'Ver folgas':'✏️ Editar dia'}</button>`:'';
  const nav=`<div class="nav-dia"><button class="btn" data-a="dia-mov" data-n="-1">◀ Anterior</button><input type="date" id="dia-input" value="${k}" aria-label="Data"><button class="btn" data-a="dia-mov" data-n="1">Próximo ▶</button><button class="btn" data-a="dia-hoje">Hoje</button>${acaoDia}</div>`;
  const extras=(FER.get(k)||[]).map(f=>pillTipo(f.tipo)+' '+esc(f.nome)).concat((EVT.get(k)||[]).map(e=>pillTipo('evento')+' '+esc(e.titulo))).join('<br>');
  if(!inf)return `<div class="card"><h3>Quem trabalha — ${esc(longa(diaSel))}</h3>${nav}${extras?`<p>${extras}</p>`:''}<p class="dica">Esta data está fora do período da escala (${brA(S[0].dom)} a ${brA(S[S.length-1].sab)}).${somenteLeitura?'':' Aumente a quantidade de semanas em Ajustes.'}</p></div>`;
  const li=a=>a.length?'<ul>'+a.map(n=>`<li>${marca(n)}</li>`).join('')+'</ul>':'<p class="dica" style="margin:0">Ninguém</p>';
  const gr=a=>a.length?a.map(([s,p])=>`<p style="margin:0 0 4px"><strong>${esc(s)}:</strong> ${p.map(marca).join(', ')}</p>`).join(''):'<p class="dica" style="margin:0">Ninguém</p>';
  const dow=diaSel.getDay();
  return `<div class="card"><h3>Quem trabalha — ${esc(longa(diaSel))}</h3>${nav}
  ${extras?`<p style="line-height:2">${extras}</p>`:''}
  ${dow===6&&inf.s.T!=='nenhuma'?`<p><span class="pill pill-${inf.s.T}">Sábado da equipe ${esc(nomeEq(inf.s.T))}</span></p>`:''}
  <div class="grid-dia">
    <div class="card"><h3>✅ Suporte trabalhando (${inf.trab.length})</h3>${li(inf.trab)}</div>
    <div class="card"><h3>🏖️ Suporte de folga (${inf.folga.length})</h3>${li(inf.folga)}</div>
    ${dow===6?`<div class="card"><h3>📞 Sobreaviso</h3>${li(inf.sob)}</div>`:''}
    <div class="card"><h3>🏢 Demais setores</h3>${inf.outrosTrab.length?'<p class="dica">Trabalhando</p>'+gr(inf.outrosTrab):'<p class="dica">De folga</p>'+gr(inf.outrosFolga)}</div>
  </div></div>`}

function vFer(){
  const L=est.local,ys=anos();
  const todos=listaFeriados().map(f=>({...f,vis:visivel(f)}));
  const ev=est.eventos.slice().sort((a,b)=>a.data.localeCompare(b.data)).map(e=>({id:e.id,data:e.data,nome:e.titulo,tipo:'evento',vis:true,origem:'manual'}));
  let lista=todos.concat(ev).sort((a,b)=>a.data.localeCompare(b.data));
  if(filtroFer!=='todos')lista=lista.filter(f=>f.tipo===filtroFer);
  const api=ys.map(y=>`${y}: ${est.feriados.some(f=>f.origem==='brasilapi'&&f.data.startsWith(y+'-'))?'BrasilAPI':'calendário offline'}`).join(' · ');
  const ign=est.ignorados;
  const origem=f=>f.origem==='brasilapi'?'BrasilAPI':f.origem==='offline'?'Calendário nacional (offline)':f.origem==='importado'?'Importado':f.origem==='modelo'?'Modelo local':'Manual';
  return `<div class="card"><h3>Localidade da escala</h3>
  <p class="dica">Os feriados estaduais e municipais só aparecem na escala quando são da UF e do município escolhidos aqui.</p>
  <div class="linha-form">
    <div class="campo"><label for="l-uf">UF</label><select id="l-uf"><option value="">Todas</option>${UFS.map(u=>`<option${L.uf===u?' selected':''}>${u}</option>`).join('')}</select></div>
    <div class="campo"><label for="l-mun">Município</label><input id="l-mun" value="${esc(L.municipio)}" placeholder="Fortaleza"></div>
    <button class="btn btn-primario" data-a="local-ok">Aplicar localidade</button>
    <button class="btn" data-a="modelo-for" title="Inclui feriados estaduais do Ceará e municipais de Fortaleza, repetindo todo ano">Incluir modelo Fortaleza/CE</button>
  </div></div>

  <div class="card"><h3>Feriados nacionais</h3>
  <label class="chk"><input type="checkbox" id="f-usanac" ${est.usarNacionais?'checked':''} data-a="usanac"> Mostrar feriados nacionais na escala</label>
  <p class="dica">Fonte por ano: ${esc(api)}. Sem internet, a página usa o calendário nacional calculado (datas fixas + Páscoa, com Carnaval e Corpus Christi como ponto facultativo).</p>
  <div class="linha-form"><button class="btn btn-primario" data-a="brasilapi">⬇️ Importar da BrasilAPI (${ys.join(', ')})</button><button class="btn" data-a="offline-nac">Voltar ao calendário offline</button></div>
  <p class="msg" id="msg-api">${esc(msgFer)}</p></div>

  <div class="card"><h3>Novo feriado ou evento</h3>
  <div class="linha-form">
    <div class="campo"><label for="n-data">Data</label><input type="date" id="n-data" value="${fmt(add(S[0].dom,1))}"></div>
    <div class="campo"><label for="n-tipo">Tipo</label><select id="n-tipo">${Object.entries(TIPOS).map(([k,[t]])=>`<option value="${k}"${k==='municipal'?' selected':''}>${t}</option>`).join('')}</select></div>
    <div class="campo" style="flex:2 1 220px"><label for="n-nome">Nome / descrição</label><input id="n-nome" placeholder="Ex.: Aniversário da cidade, Treinamento da equipe"></div>
  </div>
  <label class="chk"><input type="checkbox" id="n-anual"> Repetir todo ano (só feriados)</label>
  <div class="linha-form"><button class="btn btn-primario" data-a="novo-item">Adicionar</button></div><p class="msg" id="msg-novo"></p></div>

  <div class="card"><h3>Importar feriados ou eventos (CSV ou JSON)</h3>
  <p class="dica">CSV com uma linha por item: <code>data;nome;tipo;UF;município</code> (data em DD/MM/AAAA ou AAAA-MM-DD; tipo: nacional, estadual, municipal, facultativo, outro ou evento). JSON: lista no formato da BrasilAPI (<code>date, name, type</code>) ou com <code>data, nome, tipo, uf, municipio</code>.</p>
  <input type="file" id="imp-arq" accept=".csv,.json,.txt" style="margin-bottom:8px">
  <textarea id="imp-txt" class="cod" placeholder="25/03/2027;Data Magna do Ceará;estadual;CE;&#10;15/08/2027;Nossa Senhora da Assunção;municipal;CE;Fortaleza"></textarea>
  <div class="linha-form" style="margin-top:8px"><button class="btn btn-primario" data-a="importar-fer">Importar</button><button class="btn" data-a="exportar-fer">📋 Copiar lista em CSV</button></div><p class="msg" id="msg-imp"></p></div>

  <div class="card"><h3>Feriados e eventos (${ys.join(', ')})</h3>
  <div class="linha-form" style="margin-bottom:10px"><div class="campo" style="flex:0 1 240px"><label for="flt">Filtrar</label><select id="flt"><option value="todos">Todos</option>${Object.entries(TIPOS).map(([k,[t]])=>`<option value="${k}"${filtroFer===k?' selected':''}>${t}</option>`).join('')}</select></div></div>
  <div class="scroll"><table class="lista-fer"><thead><tr><th>Data</th><th>Dia</th><th>Nome</th><th>Tipo</th><th>Local</th><th>Origem</th><th></th></tr></thead><tbody>
  ${lista.map(f=>{const d=parse(f.data);return `<tr style="${f.vis?'':'opacity:.5'}"><td>${brA(d)}</td><td>${DIAS[d.getDay()]}</td><td>${esc(f.nome)}${f.anual?' <small>(todo ano)</small>':''}</td><td>${pillTipo(f.tipo)}</td><td>${esc([f.municipio,f.uf].filter(Boolean).join('/'))||'—'}${f.vis?'':' <small>(outra localidade)</small>'}</td><td>${origem(f)}</td><td><button class="btn btn-mini btn-perigo" data-a="rm-item" data-id="${esc(f.id)}" data-t="${f.tipo==='evento'?'ev':'fer'}">Remover</button></td></tr>`}).join('')||'<tr><td colspan="7">Nada cadastrado para este filtro.</td></tr>'}
  </tbody></table></div>
  ${ign.length?`<p class="dica" style="margin-top:10px">${ign.length} feriado(s) nacional(is) removido(s) da escala. <button class="btn btn-mini" data-a="restaurar-ign">Restaurar</button></p>`:''}
  </div>`}

function vAjustes(){const e=est.equipes;
  return `<form id="form-ajustes" class="card"><h3>Ajustes da escala</h3>
  <p class="dica">A ordem dos nomes de cada equipe define o rodízio: na primeira semana de folgas o 1º folga na segunda, o 2º na terça, e assim por diante. A cada nova semana da equipe, todos avançam um dia. Feriados e eventos ficam na aba “Feriados e eventos”.</p>
  <div class="form-grid">
    <div>
      <div class="campo"><label for="f-inicio">Sábado de referência</label><input type="date" id="f-inicio" value="${esc(est.inicio)}" required></div>
      <div class="campo"><label for="f-eq">Equipe que trabalha nesse sábado</label><select id="f-eq"><option value="verde"${est.equipeInicio==='verde'?' selected':''}>${esc(e.verde.nome)}</option><option value="amarela"${est.equipeInicio==='amarela'?' selected':''}>${esc(e.amarela.nome)}</option></select></div>
      <div class="campo"><label for="f-sem">Quantidade de semanas</label><input type="number" id="f-sem" min="2" max="104" value="${est.semanas}"></div>
      <label class="chk"><input type="checkbox" id="f-ini" ${est.semanaInicialSemFolga?'checked':''}> Semana do sábado de referência sem folgas (transição)</label>
    </div>
    ${['verde','amarela'].map(t=>`<div>
      <div class="campo"><label for="f-n-${t}">Nome da equipe</label><input id="f-n-${t}" value="${esc(e[t].nome)}"></div>
      <div class="campo"><label for="f-m-${t}">Membros (um por linha, na ordem do rodízio)</label><textarea id="f-m-${t}">${esc(e[t].membros.join('\n'))}</textarea></div>
      <div class="campo"><label for="f-s-${t}">Supervisão de sobreaviso</label><input id="f-s-${t}" value="${esc(e[t].sobreaviso)}"></div>
    </div>`).join('')}
    <div><div class="campo"><label for="f-set">Setores com escala fixa seg–sex (Setor: Nome, Nome)</label><textarea id="f-set">${esc(est.setores.map(s=>s.nome+': '+s.pessoas.join(', ')).join('\n'))}</textarea></div></div>
  </div>
  <div class="acoes-modal" style="justify-content:flex-start">
    <button type="submit" class="btn btn-primario">Aplicar ajustes</button>
    <button type="button" class="btn" data-a="limpar-manuais">Limpar edições manuais de folga (${Object.keys(est.folgas).length+Object.keys(est.sabados).length})</button>
    <button type="button" class="btn btn-perigo" data-a="restaurar">Restaurar escala padrão</button>
  </div><p class="dica" id="msg-ajustes" style="margin-top:10px"></p></form>`}

/* ---------- edição ---------- */
function mudar(fn){if(somenteLeitura||carregando)return false;hist.push(JSON.stringify(est));if(hist.length>60)hist.shift();fn();rev++;sujo=true;msgStatus='';render();return true}
// Desfazer mantém a versão do servidor já confirmada (evita 409 falso depois de salvar).
function desfazer(){if(!hist.length||somenteLeitura||carregando)return;const a=est.atualizado;est=JSON.parse(hist.pop());est.atualizado=a;rev++;sujo=true;render()}
function modal(html){$('#modal-corpo').innerHTML=html;$('#modal').hidden=false;const f=$('#modal-corpo').querySelector('input,textarea,button');f&&f.focus()}
function fechar(){$('#modal').hidden=true}

function abrirFolgas(dt){
  const nomes=infoDia(dt)?.folga||[];
  if(!nomes.length)return;
  const fotos=JSON.parse($('#fotos-escala').textContent);
  const cards=nomes.map(nome=>{
    const chave=nome.normalize('NFC').trim().toLowerCase().replace(/\s+/g,' ');
    const foto=has(fotos,chave)?fotos[chave]:'/static/avatar-padrao.svg';
    return `<li><img src="${esc(foto)}" alt="" width="56" height="56"><span>${esc(nome)}</span></li>`;
  });
  modal(`<h3>Folgas de ${esc(longa(dt))}</h3><ul class="folgas-consulta">${cards.join('')}</ul>
    <div class="acoes-modal"><button class="btn" data-a="fechar">Fechar</button></div>`);
}

function abrirData(k){
  const dt=parse(k);if(!dt)return;const s=semanaDe(dt),dow=dt.getDay();
  if(somenteLeitura)return abrirFolgas(dt);
  let sec='';
  if(s&&dow>=1&&dow<=5){const d=dow-1,x=s.dias[d];
    const nomes=(s.T==='nenhuma'?['verde','amarela']:[s.T]).flatMap(t=>est.equipes[t].membros);
    const extra=s.T==='nenhuma'?[]:est.equipes[outra(s.T)].membros;
    const outroDia=n=>{const o=s.dias.find((y,i)=>i!==d&&y.folgas.includes(n));return o?'folga '+DIAS[o.dt.getDay()]+' '+br(o.dt):''};
    const op=n=>`<label><input type="checkbox" name="p" value="${esc(n)}" ${x.folgas.includes(n)?'checked':''}> ${esc(n)} <small>${outroDia(n)}</small></label>`;
    sec=`<h4 style="margin:0 0 8px">Folga do dia <small class="dica">· semana ${s.w+1}, sábado da equipe ${esc(nomeEq(s.T))}</small></h4><div class="opcoes">${nomes.map(op).join('')}</div>
    ${extra.length?`<details><summary class="dica" style="cursor:pointer">Mostrar equipe ${esc(nomeEq(outra(s.T)))}</summary><div class="opcoes" style="margin-top:8px">${extra.map(op).join('')}</div></details>`:''}
    <label class="chk"><input type="checkbox" id="m-troca" checked> Trocar dias automaticamente (quem sai deste dia assume o dia de quem entrou)</label>
    <div class="acoes-modal"><button class="btn" data-a="dia-auto" data-k="${k}" ${x.man?'':'disabled'}>Voltar ao automático</button><button class="btn btn-primario" data-a="dia-ok" data-k="${k}">Aplicar folga</button></div>`}
  else if(s&&dow===6){const cur=est.sabados[k]||'',base=baseTeam(s.w);
    const op=(v,t)=>`<label><input type="radio" name="sab" value="${v}" ${cur===v?'checked':''}> ${t}</label>`;
    sec=`<h4 style="margin:0 0 8px">Equipe do sábado</h4><p class="dica">Ao mudar a equipe, as folgas da semana passam a seguir a equipe escolhida (exceto dias editados manualmente).</p>
    <div class="opcoes">${op('','Automático ('+esc(nomeEq(base))+')')}${op('verde','Equipe '+esc(est.equipes.verde.nome))}${op('amarela','Equipe '+esc(est.equipes.amarela.nome))}${op('nenhuma','Ninguém trabalha')}</div>
    <div class="acoes-modal"><button class="btn btn-primario" data-a="sab-ok" data-k="${k}">Aplicar equipe</button></div>`}
  else if(dow===0)sec='<p class="dica" style="margin:0">Domingo: folga fixa de todos.</p>';
  const fer=FER.get(k)||[],evs=EVT.get(k)||[];
  const itens=fer.map(f=>`<li>${pillTipo(f.tipo)}<span class="t">${esc(f.nome)}${f.anual?' <small>(todo ano)</small>':''}</span><button class="btn btn-mini btn-perigo" data-a="rm-item" data-id="${esc(f.id)}" data-t="fer" data-k="${k}">Remover</button></li>`).concat(evs.map(e=>`<li>${pillTipo('evento')}<span class="t">${esc(e.titulo)}</span><button class="btn btn-mini btn-perigo" data-a="rm-item" data-id="${esc(e.id)}" data-t="ev" data-k="${k}">Remover</button></li>`)).join('');
  modal(`<h3>${esc(longa(dt).replace(/^./,c=>c.toUpperCase()))}</h3>${sec}
  <div class="secao"><h4 style="margin:0 0 8px">Feriados e eventos</h4>${itens?`<ul class="itens">${itens}</ul>`:'<p class="dica">Nenhum feriado ou evento neste dia.</p>'}
  <div class="linha-form"><div class="campo"><label for="m-tipo">Tipo</label><select id="m-tipo">${Object.entries(TIPOS).map(([t,[n]])=>`<option value="${t}"${t==='evento'?' selected':''}>${n}</option>`).join('')}</select></div>
  <div class="campo" style="flex:2 1 200px"><label for="m-nome">Nome / descrição</label><input id="m-nome" placeholder="Ex.: Reunião geral"></div></div>
  <label class="chk"><input type="checkbox" id="m-anual"> Repetir todo ano (só feriados)</label>
  <p class="msg" id="m-msg"></p>
  <div class="acoes-modal"><button class="btn" data-a="fechar">Fechar</button><button class="btn btn-primario" data-a="add-item" data-k="${k}">Adicionar</button></div></div>`)}
function aplicarDia(k){const dt=parse(k),s=semanaDe(dt),d=dt.getDay()-1;
  const novos=[...$('#modal-corpo').querySelectorAll('input[name=p]:checked')].map(i=>i.value);
  const troca=$('#m-troca').checked;
  mudar(()=>{
    const atual=s.dias.map(y=>[...y.folgas]);
    const saiu=atual[d].filter(n=>!novos.includes(n)),entrou=novos.filter(n=>!atual[d].includes(n));
    atual[d]=novos;
    if(troca)entrou.forEach(n=>{const i=atual.findIndex((f,j)=>j!==d&&f.includes(n));if(i>=0){atual[i]=atual[i].filter(z=>z!==n);const r=saiu.shift();if(r)atual[i].push(r)}});
    atual.forEach((f,j)=>{if(j===d||JSON.stringify(f)!==JSON.stringify(s.dias[j].folgas))est.folgas[s.dias[j].k]=f});
  });fechar()}
function novoItem(data,tipo,nome,anual){
  nome=String(nome||'').trim();if(!data||!nome)return 'Informe a data e o nome.';
  mudar(()=>{if(tipo==='evento')est.eventos.push({id:uid(),data,titulo:nome});
    else{const L=est.local||{};est.feriados.push({id:uid(),data,nome,tipo,anual:!!anual,uf:tipo==='estadual'||tipo==='municipal'?L.uf||'':'',municipio:tipo==='municipal'?L.municipio||'':'',origem:'manual'})}});
  return ''}
function removerItem(id,t){mudar(()=>{
  if(t==='ev')est.eventos=est.eventos.filter(e=>e.id!==id);
  else if(id.startsWith('nac|')||est.feriados.some(f=>f.id===id&&f.origem==='brasilapi'))est.ignorados.push(id);
  else est.feriados=est.feriados.filter(f=>f.id!==id)})}
function parseImport(txt){
  txt=String(txt||'').trim();const out=[];if(!txt)return out;
  if(/^[\[{]/.test(txt)){let j=JSON.parse(txt);if(!Array.isArray(j))j=j.feriados||j.eventos||[j];
    j.forEach(o=>{const data=dataBR(o.data||o.date),nome=o.nome||o.name||o.titulo||o.title;if(data&&nome)out.push({data,nome:String(nome),tipo:tipoDe(o.tipo||o.type,nome),uf:o.uf||'',municipio:o.municipio||o.cidade||''})});return out}
  for(const l of txt.split(/\r?\n/)){if(!l.trim())continue;const c=l.split(/[;\t]|,(?=\s*[^\s])/).map(s=>s.trim().replace(/^"|"$/g,''));const data=dataBR(c[0]);if(!data||!c[1])continue;
    out.push({data,nome:c[1],tipo:tipoDe(c[2]||'outro',c[1]),uf:(c[3]||'').toUpperCase(),municipio:c[4]||''})}
  return out}
async function importarBrasilAPI(){
  const ys=anos(),ok=[],falha=[],lista=[];msgFer='Consultando a BrasilAPI…';renderConteudo();
  for(const y of ys){try{const r=await fetch('/api/feriados/'+y,{headers:{Accept:'application/json'}});if(!r.ok)throw new Error(r.status);const j=await r.json();if(!Array.isArray(j))throw new Error('formato');
    j.forEach(o=>lista.push({id:'api|'+o.date+'|'+o.name,data:o.date,nome:o.name,tipo:tipoDe(o.type,o.name),origem:'brasilapi'}));ok.push(y)}catch(e){falha.push(y)}}
  if(ok.length)mudar(()=>{est.feriados=est.feriados.filter(f=>!(f.origem==='brasilapi'&&ok.some(y=>f.data.startsWith(y+'-'))));est.feriados.push(...lista)});
  msgFer=(ok.length?'Importado da BrasilAPI: '+ok.join(', ')+'. ':'')+(falha.length?'O servidor não conseguiu consultar a BrasilAPI para '+falha.join(', ')+' — mantido o calendário offline. Tente de novo mais tarde ou cole a lista em “Importar”.':'');
  render()}
const MODELO_FOR=[['03-19','São José','municipal'],['03-25','Data Magna do Ceará','estadual'],['04-13','Aniversário de Fortaleza','facultativo'],['08-15','Nossa Senhora da Assunção','municipal']];

function tsv(){const L=[['Sem.',...DIAS].join('\t')];
  S.forEach(s=>{const fm=faixaMes(s);if(fm)L.push(fm);L.push(['',brA(s.dom),...s.dias.map(x=>brA(x.dt)),brA(s.sab)].join('\t'));L.push([s.w+1,'Folga',...s.dias.map(x=>x.folgas.join(' / ')+(FER.has(x.k)?' ('+ferNomes(x.k)+')':'')),nomeEq(s.T)].join('\t'))});return L.join('\n')}
async function copiar(txt,ok){try{await navigator.clipboard.writeText(txt);toast(ok)}catch(e){modal(`<h3>Copie o conteúdo</h3><p class="dica">A cópia automática foi bloqueada. Selecione o texto abaixo e use Ctrl+C.</p><textarea class="cod" readonly>${esc(txt)}</textarea><div class="acoes-modal"><button class="btn" data-a="fechar">Fechar</button></div>`);const t=$('#modal-corpo textarea');t.select()}}
function toast(t){msgStatus=t;render();setTimeout(()=>{if(msgStatus===t){msgStatus='';render()}},3000)}
async function salvar(){if(somenteLeitura||carregando||salvando||!sujo)return;
  salvando=true;const revEnviada=rev;render();
  let r;
  try{r=await csrfFetch(API,{method:'PUT',headers:{'Content-Type':'application/json',Accept:'application/json'},body:JSON.stringify(est)})}
  catch(e){salvando=false;toast('Sem conexão com o servidor. As alterações continuam nesta tela.');return}
  salvando=false;
  // Alterações feitas durante o PUT continuam pendentes (sujo) e serão enviadas no próximo salvar.
  if(r.ok){const o=await r.json();est.atualizado=o.atualizado;sujo=rev!==revEnviada;toast(sujo?'Salvo no servidor; há alterações novas a salvar':'Salvo no servidor');return}
  if(r.status===409){erroStatus='Outra pessoa salvou antes, recarregue';render();return}
  if(r.status===401||r.status===403){somenteLeitura=true;erroStatus='Sem permissão para salvar. Entre novamente';render();return}
  let m='';try{m=(await r.json()).erro||''}catch(e){}
  toast('Erro ao salvar: '+(m||'HTTP '+r.status))}
async function carregar(){
  try{const r=await fetch(API,{headers:{Accept:'application/json'},cache:'no-store'});if(!r.ok)throw new Error('HTTP '+r.status);
    est=normalizar(await r.json());carregando=false}
  catch(e){carregando=false;somenteLeitura=true;erroStatus='Não foi possível carregar a escala do servidor. Recarregue'}
  render()}
function normalizar(o){const p=JSON.parse(document.getElementById('estado').textContent);
  const r=Object.assign({},p,o);r.equipes=Object.assign({},p.equipes,o.equipes||{});r.setores=Array.isArray(o.setores)?o.setores:p.setores;return migrar(r)}
const PADRAO_ESCALA={inicio:'2026-12-19',equipeInicio:'amarela',semanas:13,semanaInicialSemFolga:true,equipes:{verde:{nome:'Verde',membros:['Bruno','Carol','Davi','Germano','Wendel'],sobreaviso:'Thiago'},amarela:{nome:'Amarela',membros:['Anndro','Alisson','Darkison','Murilo','Igor'],sobreaviso:'Lili'}},setores:[{nome:'Supervisão',pessoas:['Thiago','Lili']},{nome:'Comercial e Financeiro',pessoas:['Ana','Eduardo']},{nome:'Desenvolvimento',pessoas:['Cristino','Gabriel','Armando']}]};

function iniciar(){
somenteLeitura=$('#app').dataset.podeEditar!=='1';
document.addEventListener('click',async ev=>{const b=ev.target.closest('[data-a]');if(!b)return;const a=b.dataset.a,k=b.dataset.k;
  if(a==='cel')return abrirData(k);
  if(a==='fechar')return fechar();
  if(a==='dia-ok')return somenteLeitura?null:aplicarDia(k);
  if(a==='dia-auto'){mudar(()=>{delete est.folgas[k]});return fechar()}
  if(a==='sab-ok'){const v=($('#modal-corpo input[name=sab]:checked')||{}).value||'';mudar(()=>{if(v)est.sabados[k]=v;else delete est.sabados[k]});return fechar()}
  if(a==='add-item'){const m=novoItem(k,$('#m-tipo').value,$('#m-nome').value,$('#m-anual').checked);if(m){$('#m-msg').textContent=m;return}return abrirData(k)}
  if(a==='rm-item'){removerItem(b.dataset.id,b.dataset.t);if(k&&!$('#modal').hidden)abrirData(k);return}
  if(a==='novo-item'){const d=$('#n-data').value,m=novoItem(d,$('#n-tipo').value,$('#n-nome').value,$('#n-anual').checked);const el=$('#msg-novo');if(el)el.textContent=m||'Adicionado em '+brA(parse(d))+'.';return}
  if(a==='local-ok'){const uf=$('#l-uf').value,mun=$('#l-mun').value.trim();return mudar(()=>{est.local={uf,municipio:mun}})}
  if(a==='modelo-for'){return mudar(()=>{const y=anos()[0];MODELO_FOR.forEach(([md,n,t])=>{if(!est.feriados.some(f=>f.anual&&f.data.slice(5)===md&&f.nome===n))est.feriados.push({id:uid(),data:y+'-'+md,nome:n,tipo:t,anual:true,uf:'CE',municipio:t==='municipal'||t==='facultativo'?'Fortaleza':'',origem:'modelo'})});est.local={uf:'CE',municipio:'Fortaleza'}})}
  if(a==='usanac'){const c=b.checked;return mudar(()=>{est.usarNacionais=c})}
  if(a==='brasilapi')return importarBrasilAPI();
  if(a==='offline-nac'){msgFer='Usando o calendário nacional offline.';return mudar(()=>{est.feriados=est.feriados.filter(f=>f.origem!=='brasilapi')})}
  if(a==='restaurar-ign')return mudar(()=>{est.ignorados=[]});
  if(a==='importar-fer'){const el=$('#msg-imp');let l;try{l=parseImport($('#imp-txt').value)}catch(e){el.textContent='Não consegui ler o conteúdo: '+e.message;return}
    if(!l.length){el.textContent='Nenhuma linha válida encontrada.';return}
    const nf=l.filter(x=>x.tipo!=='evento').length,ne=l.length-nf;
    mudar(()=>l.forEach(x=>{if(x.tipo==='evento')est.eventos.push({id:uid(),data:x.data,titulo:x.nome});else if(!est.feriados.some(f=>f.data===x.data&&f.nome===x.nome))est.feriados.push({id:uid(),...x,origem:'importado'})}));
    const e2=$('#msg-imp');if(e2)e2.textContent='Importados '+nf+' feriado(s) e '+ne+' evento(s).';return}
  if(a==='exportar-fer'){const rows=['data;nome;tipo;uf;municipio'].concat(listaFeriados().map(f=>[brA(parse(f.data)),f.nome,f.tipo,f.uf||'',f.municipio||''].join(';'))).concat(est.eventos.map(e=>[brA(parse(e.data)),e.titulo,'evento','',''].join(';')));return copiar(rows.join('\n'),'Lista copiada')}
  if(a==='desfazer')return desfazer();
  if(a==='salvar')return salvar();
  if(a==='recarregar'){location.reload();return}
  if(a==='excel')return copiar(tsv(),'Escala copiada — cole no Excel');
  if(a==='imprimir'){try{window.print()}catch(e){}return}
  if(a==='ver-alertas'){if(view()!=='calendario'){location.hash='calendario';await new Promise(r=>setTimeout(r,50))}const el=$('#alertas');el&&el.scrollIntoView({behavior:'smooth'});return}
  if(a==='backup')return modal(`<h3>Backup da escala</h3><p class="dica">Copie o texto para guardar um backup, ou cole um backup e clique em Importar.</p><textarea id="bk" class="cod" style="min-height:220px">${esc(JSON.stringify(est,null,1))}</textarea><p class="dica" id="bk-msg"></p><div class="acoes-modal"><button class="btn" data-a="fechar">Fechar</button><button class="btn" data-a="bk-copiar">Copiar</button><button class="btn btn-primario" data-a="bk-importar" ${somenteLeitura?'disabled':''}>Importar</button></div>`);
  if(a==='bk-copiar'){try{await navigator.clipboard.writeText($('#bk').value);$('#bk-msg').textContent='Copiado.'}catch(e){$('#bk').select();$('#bk-msg').textContent='Use Ctrl+C para copiar.'}return}
  if(a==='bk-importar'){try{const o=JSON.parse($('#bk').value);if(!o.equipes||!o.inicio)throw 0;mudar(()=>{const a=est.atualizado;est=normalizar(o);est.atualizado=a});fechar()}catch(e){$('#bk-msg').textContent='Texto inválido: cole um backup gerado por esta página.'}return}
  if(a==='dia-mov'){diaSel=add(diaSel,+b.dataset.n);return renderConteudo()}
  if(a==='dia-hoje'){diaSel=hoje();return renderConteudo()}
  if(a==='limpar-manuais')return mudar(()=>{est.folgas={};est.sabados={}});
  if(a==='restaurar')return modal(`<h3>Restaurar escala padrão?</h3><p>Volta para as equipes, datas e rodízio originais e apaga as edições manuais de folga. Feriados e eventos cadastrados são mantidos. Dá para desfazer antes de salvar.</p><div class="acoes-modal"><button class="btn" data-a="fechar">Cancelar</button><button class="btn btn-primario" data-a="restaurar-ok" style="background:var(--cor-perigo);border-color:var(--cor-perigo)">Restaurar</button></div>`);
  if(a==='restaurar-ok'){mudar(()=>{Object.assign(est,JSON.parse(JSON.stringify(PADRAO_ESCALA)));est.folgas={};est.sabados={}});return fechar()}
});
document.addEventListener('keydown',ev=>{if(ev.key==='Escape'&&!$('#modal').hidden)return fechar();
  if((ev.key==='Enter'||ev.key===' ')&&ev.target.matches&&ev.target.matches('td.clic')){ev.preventDefault();ev.target.click()}
  if(ev.key==='Enter'&&ev.target.id==='m-nome'){ev.preventDefault();$('[data-a=add-item]').click()}
  if((ev.ctrlKey||ev.metaKey)&&ev.key.toLowerCase()==='z'&&!ev.target.matches('input,textarea')&&hist.length){ev.preventDefault();desfazer()}
  if((ev.ctrlKey||ev.metaKey)&&ev.key.toLowerCase()==='s'){ev.preventDefault();salvar()}});
document.addEventListener('input',ev=>{if(ev.target.id==='busca'){busca=ev.target.value.trim().toLowerCase();renderConteudo()}});
document.addEventListener('change',async ev=>{const t=ev.target;
  if(t.id==='dia-input'){const d=parse(t.value);if(d){diaSel=d;renderConteudo()}}
  if(t.id==='flt'){filtroFer=t.value;renderConteudo()}
  if(t.id==='imp-arq'&&t.files[0]){try{$('#imp-txt').value=await t.files[0].text()}catch(e){$('#msg-imp').textContent='Não foi possível ler o arquivo.'}}});
document.addEventListener('submit',ev=>{if(ev.target.id!=='form-ajustes')return;ev.preventDefault();
  const v=id=>$('#'+id).value,lin=id=>v(id).split('\n').map(s=>s.trim()).filter(Boolean);
  const msg=$('#msg-ajustes'),ini=parse(v('f-inicio')),sem=Math.round(+v('f-sem'));
  if(!ini){msg.textContent='Informe uma data válida.';return}
  if(!(sem>=2&&sem<=104)){msg.textContent='A quantidade de semanas deve ficar entre 2 e 104.';return}
  const mv=lin('f-m-verde'),ma=lin('f-m-amarela');
  if(!mv.length||!ma.length){msg.textContent='Cada equipe precisa de pelo menos um membro.';return}
  const dup=mv.filter(n=>ma.includes(n));if(dup.length){msg.textContent='Nome repetido nas duas equipes: '+dup.join(', ');return}
  const desloc=(6-ini.getDay()+7)%7;
  mudar(()=>{est.inicio=fmt(add(ini,desloc));est.equipeInicio=v('f-eq');est.semanas=sem;est.semanaInicialSemFolga=$('#f-ini').checked;
    ['verde','amarela'].forEach(t=>{est.equipes[t]={nome:v('f-n-'+t).trim()||t,membros:t==='verde'?mv:ma,sobreaviso:v('f-s-'+t).trim()}});
    est.setores=lin('f-set').map(l=>{const i=l.indexOf(':');return i<0?{nome:l,pessoas:[]}:{nome:l.slice(0,i).trim(),pessoas:l.slice(i+1).split(',').map(s=>s.trim()).filter(Boolean)}})});
  const m2=$('#msg-ajustes');if(m2)m2.textContent='Ajustes aplicados. Clique em “Salvar alterações” para manter.'+(desloc?' A data foi ajustada para o sábado seguinte.':'')});
window.addEventListener('hashchange',render);
window.addEventListener('beforeunload',ev=>{if(sujo){ev.preventDefault();ev.returnValue=''}});
$('#modal').addEventListener('click',ev=>{if(ev.target.id==='modal')fechar()});

render();
carregar();
}

if(NAVEGADOR)iniciar();
// Uso em testes (Node): a mesma lógica, sem DOM.
if(typeof module!=='undefined'&&module.exports){
  module.exports={
    definirEstado(o){est=migrar(JSON.parse(JSON.stringify(o)))},
    calc,baseFolgas,teamSab,nacionaisOffline,fmt,parse,add,
  };
}
})();
