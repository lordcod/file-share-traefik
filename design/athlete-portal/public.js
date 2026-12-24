import {meet,program} from './sample.js';

const $ = (selector) => document.querySelector(selector);
const esc = (value) => String(value??'').replace(/[&<>"']/g,(char)=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
const normal = (value) => String(value||'').trim().toLowerCase().replace(/ё/g,'е');
const fullName = (a) => `${a.last} ${a.first}`;
const byId = (id) => meet.athletes.find(a=>a.id===id);
let chosen = new URLSearchParams(location.search).get('athlete') || meet.athletes[0].id;
let currentTab='athlete';

function matches(query){
  const words=normal(query).split(/\s+/).filter(Boolean);
  return meet.athletes.filter(a=>words.every(word=>normal(`${a.last} ${a.first} ${a.club} ${a.year}`).includes(word)))
    .sort((a,b)=>fullName(a).localeCompare(fullName(b),'ru'));
}
function closeSuggestions(){ $('#suggestions').hidden=true;$('#search').setAttribute('aria-expanded','false'); }
function updateClearButton(){ $('#clear-search').hidden=!$('#search').value; }
function showSuggestions(){
  const found=matches($('#search').value);
  $('#suggestions').innerHTML=found.length?found.map(a=>`<button class="suggestion" type="button" data-id="${esc(a.id)}" role="option"><span class="suggestion-avatar">${esc(a.last[0]+a.first[0])}</span><span class="suggestion-text"><strong>${esc(fullName(a))}</strong><small>${a.year} г. р. · ${esc(a.club)}</small></span><span class="suggestion-arrow">↗</span></button>`).join(''):'<div class="no-match">Нет совпадений. Попробуйте другую часть имени или название команды.</div>';
  $('#suggestions').hidden=false;
  $('#search').setAttribute('aria-expanded','true');
  updateClearButton();
}
function choose(id){
  const athlete=byId(id);
  if(!athlete)return;
  chosen=id;
  $('#search').value=fullName(athlete);
  const url=new URL(location.href);url.searchParams.set('athlete',id);history.replaceState(null,'',url);
  closeSuggestions();updateClearButton();setTab('athlete');renderAthlete();
}
const timeLabels={heat:'Время заплыва',event:'Начало дистанции',session:'Начало сессии',unknown:'Не указано'};
const statusLabels={DNS:'НЕ ЯВИЛСЯ',DNF:'НЕ ФИНИШИРОВАЛ',DSQ:'ДИСКВАЛИФИКАЦИЯ',WDR:'СНЯТ',SICK:'БОЛЕН',EXH:'ВНЕ КОНКУРСА'};
function renderRace(r){
  const result=r.result;
  const status=r.status?`<span class="state upcoming">${esc(statusLabels[r.status]||r.status)}</span>`:result?'<span class="state">РЕЗУЛЬТАТ</span>':'<span class="state upcoming">В ПРОГРАММЕ</span>';
  const pills=[r.heat?`Заплыв ${r.heat}`:'Заплыв уточняется',r.lane?`Дорожка ${r.lane}`:'Дорожка уточняется'];
  return `<div class="race"><div class="race-clock"><strong>${esc(r.time||'—:—')}</strong><small>${esc(timeLabels[r.timeType]||'Время не указано')}</small></div><div class="race-name"><small>ДИСТАНЦИЯ № ${r.num}</small><h3>${esc(r.name)}</h3><div class="race-pills">${pills.map(p=>`<span>${esc(p)}</span>`).join('')}</div></div><div class="race-result">${status}${result?`<strong>${esc(result)}</strong><small>${r.place?`${r.place} место`:''}</small>`:''}</div></div>`;
}
function renderAthlete(){
  const a=byId(chosen);
  const result=$('#athlete-content');
  if(!a){result.innerHTML='<div class="surface empty-view"><span class="big-symbol">⌕</span><h2>Выберите спортсмена</h2><p>Введите фамилию или имя в поиске.</p></div>';return;}
  const dates=[...new Set(a.races.map(r=>r.day))];
  const completed=a.races.filter(r=>r.result||r.status).length;
  const next=a.races.find(r=>!r.result&&!r.status);
  const nextMarkup=next?`<section class="next-start" aria-label="Следующий старт по опубликованной программе">
    <div class="next-start-head"><span class="next-label">Следующий старт в программе</span><span class="next-day">${esc(next.day)}</span></div>
    <div class="next-start-body"><div class="next-time"><strong>${esc(next.time||'—:—')}</strong><span>${esc(timeLabels[next.timeType]||'Время не указано')}</span></div><div class="next-details"><h3>${esc(next.name)}</h3><div class="next-meta"><span>Дистанция № ${next.num}</span><span>${next.heat?`Заплыв ${next.heat}`:'Заплыв уточняется'}</span><span>${next.lane?`Дорожка ${next.lane}`:'Дорожка уточняется'}</span></div></div></div>
    <p class="next-hint">${next.timeType==='heat'?'В файле указано время этого заплыва.':'В файле нет точного времени этого заплыва; показано время начала дистанции или сессии.'}</p>
  </section>`:`<div class="all-complete">Все старты в демонстрационном файле уже содержат результаты.</div>`;
  result.innerHTML=`<div class="surface profile-card"><div><h2>${esc(fullName(a))}</h2><p>${a.year} г. р. · ${esc(a.club)}</p></div><div class="profile-actions"><div><strong>${a.races.length} <span>старта</span></strong><small>${completed} с результатом</small></div><button class="copy-button" id="copy-athlete" type="button">Скопировать ссылку</button></div></div>${nextMarkup}<div class="starts-title"><h2 class="section-title">Все заплывы</h2><span>${a.races.length} в расписании</span></div>${dates.map(day=>{const races=a.races.filter(r=>r.day===day);return `<div class="day-divider">${esc(day)} <span></span><small>${races.length} старт${races.length===1?'':'а'}</small></div><div class="races">${races.map(renderRace).join('')}</div>`}).join('')}`;
  $('#copy-athlete').addEventListener('click',async()=>{const btn=$('#copy-athlete');try{await navigator.clipboard.writeText(location.href);btn.textContent='Ссылка скопирована';}catch{btn.textContent='Ссылка в адресной строке';}});
}
function renderProgram(){
  $('#program-view').innerHTML=program.map(section=>`<h2 class="program-date">${esc(section.day)}</h2><div class="program-day">${section.rows.map(([time,number,name,gender])=>`<div class="program-row"><time>${esc(time)}</time><span class="program-num">№ ${number}</span><strong>${esc(name)}</strong><small>${esc(gender)}</small></div>`).join('')}</div>`).join('');
}
function setTab(tab){
  currentTab=tab;
  $('#athlete-view').hidden=tab!=='athlete';$('#program-view').hidden=tab!=='program';
  $('#tab-athlete').classList.toggle('active',tab==='athlete');$('#tab-program').classList.toggle('active',tab==='program');
  $('#tab-athlete').setAttribute('aria-selected',String(tab==='athlete'));
  $('#tab-program').setAttribute('aria-selected',String(tab==='program'));
}
$('#search').addEventListener('focus',showSuggestions);
$('#search').addEventListener('input',showSuggestions);
$('#search').addEventListener('keydown',event=>{
  if(event.key==='Escape')closeSuggestions();
  if(event.key==='Enter'){event.preventDefault();const found=matches($('#search').value);if(found.length)choose(found[0].id);}
  if(event.key==='ArrowDown'){const first=$('#suggestions .suggestion');if(first){event.preventDefault();first.focus();}}
});
$('#suggestions').addEventListener('click',event=>{const btn=event.target.closest('button[data-id]');if(btn)choose(btn.dataset.id);});
$('#suggestions').addEventListener('keydown',event=>{
  const options=[...$('#suggestions').querySelectorAll('button')];
  const current=options.indexOf(document.activeElement);
  if(event.key==='Escape'){event.preventDefault();$('#search').focus();closeSuggestions();}
  if(event.key==='Enter'&&current>=0){event.preventDefault();choose(options[current].dataset.id);}
  if(event.key==='ArrowDown'||event.key==='ArrowUp'){
    const next=options[current+(event.key==='ArrowDown'?1:-1)];
    if(next){event.preventDefault();next.focus();}
  }
});
$('#clear-search').addEventListener('click',()=>{$('#search').value='';updateClearButton();$('#search').focus();showSuggestions();});
document.addEventListener('click',event=>{if(!event.target.closest('.search-panel'))closeSuggestions();});
$('#tab-athlete').addEventListener('click',()=>setTab('athlete'));
$('#tab-program').addEventListener('click',()=>setTab('program'));
if(!byId(chosen))chosen=meet.athletes[0].id;
$('#search').value=fullName(byId(chosen));
updateClearButton();
renderAthlete();renderProgram();
