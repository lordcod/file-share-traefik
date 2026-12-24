/* SwimTab athlete search and start lists — production, zero external JS. */
(() => {
  'use strict';

  const data = JSON.parse(document.getElementById('swimtab-data').textContent);
  const athletes = data.meet.athletes;
  const program = data.program;
  const athleteById = new Map(athletes.map(athlete => [athlete.id, athlete]));
  const $ = (selector) => document.querySelector(selector);
  const esc = (value) => String(value ?? '').replace(/[&<>"']/g, char => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[char]);
  const normalize = (value) => String(value ?? '').trim().toLocaleLowerCase('ru').replace(/ё/g, 'е');
  const name = (athlete) => `${athlete.last} ${athlete.first}`.trim();
  const statusLabels = {
    DNS: 'НЕ ЯВИЛСЯ', DNF: 'НЕ ФИНИШИРОВАЛ', DSQ: 'ДИСКВАЛИФИКАЦИЯ',
    WDR: 'СНЯТ', SICK: 'БОЛЕН', EXH: 'ВНЕ КОНКУРСА',
  };
  const timeLabels = {
    heat: 'Время заплыва', event: 'Начало дистанции',
    session: 'Начало сессии', unknown: 'Время не указано',
  };

  let chosen = null;

  function matches(query) {
    const words = normalize(query).split(/\s+/).filter(Boolean);
    if (!words.length) return [];
    return athletes.filter(athlete => {
      const value = normalize(`${name(athlete)} ${athlete.club} ${athlete.year}`);
      return words.every(word => value.includes(word));
    }).sort((a, b) => name(a).localeCompare(name(b), 'ru'));
  }

  function closeSuggestions() {
    $('#suggestions').hidden = true;
    $('#search').setAttribute('aria-expanded', 'false');
  }

  function showSuggestions() {
    const list = $('#suggestions');
    const search = $('#search').value;
    const found = matches(search);
    const visible = found.slice(0, 15);
    $('#clear-search').hidden = !search;
    if (!search.trim()) {
      closeSuggestions();
      return;
    }
    list.innerHTML = visible.length ? visible.map(athlete => `
      <button type="button" class="suggestion" role="option" data-id="${esc(athlete.id)}">
        <span class="suggestion-avatar" aria-hidden="true">${esc((athlete.last || '?').slice(0, 1) + (athlete.first || '?').slice(0, 1))}</span>
        <span class="suggestion-text"><strong>${esc(name(athlete))}</strong>
        <small>${esc(athlete.year)} г. р. · ${esc(athlete.club)}</small></span>
      </button>`).join('') + (found.length > visible.length
        ? `<div class="suggestion-more">Ещё ${found.length - visible.length}. Уточните фамилию или имя.</div>` : '')
      : '<div class="no-match">Нет совпадений. Попробуйте другую часть имени или название команды.</div>';
    list.hidden = false;
    $('#search').setAttribute('aria-expanded', 'true');
  }

  function setTab(tab) {
    const isAthlete = tab === 'athlete';
    $('#athlete-view').hidden = !isAthlete;
    $('#program-view').hidden = isAthlete;
    $('#tab-athlete').classList.toggle('active', isAthlete);
    $('#tab-program').classList.toggle('active', !isAthlete);
    $('#tab-athlete').setAttribute('aria-selected', String(isAthlete));
    $('#tab-program').setAttribute('aria-selected', String(!isAthlete));
    $('#tab-athlete').tabIndex = isAthlete ? 0 : -1;
    $('#tab-program').tabIndex = isAthlete ? -1 : 0;
  }

  function renderRace(race) {
    const completed = Boolean(race.result || race.status);
    const status = race.status
      ? `<span class="state upcoming">${esc(statusLabels[race.status] || race.status)}</span>`
      : completed ? '<span class="state">РЕЗУЛЬТАТ</span>'
        : '<span class="state upcoming">В ПРОГРАММЕ</span>';
    return `<article class="race">
      <div class="race-clock"><strong>${esc(race.time || '—:—')}</strong><small>${esc(timeLabels[race.timeType] || timeLabels.unknown)}</small></div>
      <div class="race-name"><small>ДИСТАНЦИЯ № ${esc(race.num)}</small><h3>${esc(race.name)}</h3>
        <div class="race-pills"><span>${race.heat ? `Заплыв ${esc(race.heat)}` : 'Заплыв не назначен'}</span><span>${race.lane ? `Дорожка ${esc(race.lane)}` : 'Дорожка не назначена'}</span>${race.team ? `<span>${esc(race.team)}</span>` : ''}</div>
      </div>
      <div class="race-result">${status}${race.result ? `<strong>${esc(race.result)}</strong>` : ''}
        ${race.place != null ? `<small>${esc(race.place)} место</small>` : ''}</div>
    </article>`;
  }

  function renderAthlete() {
    const athlete = athleteById.get(chosen);
    const container = $('#athlete-content');
    if (!athlete) {
      container.innerHTML = '<div class="surface empty-view"><h2>Найдите спортсмена</h2><p>Введите фамилию или имя выше, затем выберите спортсмена из списка.</p></div>';
      return;
    }
    const races = athlete.races;
    const completed = races.filter(race => race.result || race.status).length;
    const next = races.find(race => !race.result && !race.status);
    const first = next ? `<section class="next-start" aria-label="Первый старт без опубликованного результата">
      <div class="next-start-head"><span class="next-label">Первый старт без результата</span><span class="next-day">${esc(next.day)}</span></div>
      <div class="next-start-body">
        <div class="next-time"><strong>${esc(next.time || '—:—')}</strong><span>${esc(timeLabels[next.timeType] || timeLabels.unknown)}</span></div>
        <div class="next-details"><h3>${esc(next.name)}</h3>
          <div class="next-meta"><span>Дистанция № ${esc(next.num)}</span><span>${next.heat ? `Заплыв ${esc(next.heat)}` : 'Заплыв уточняется'}</span><span>${next.lane ? `Дорожка ${esc(next.lane)}` : 'Дорожка уточняется'}</span></div>
        </div>
      </div>
      <p class="next-hint">${next.timeType === 'heat' ? 'В LENEX указано время заплыва.' : 'Точное время заплыва не указано. Данные могут измениться при обновлении протокола.'}</p>
    </section>` : '<div class="all-complete">Все старты имеют опубликованные результаты или статусы.</div>';
    const days = [...new Set(races.map(race => race.day))];

    container.innerHTML = `<section class="surface profile-card">
      <div><h2>${esc(name(athlete))}</h2><p>${esc(athlete.year)} г. р. · ${esc(athlete.club)}</p></div>
      <div class="profile-actions"><div><strong>${races.length} <span>старт${races.length % 10 === 1 && races.length % 100 !== 11 ? '' : races.length % 10 >= 2 && races.length % 10 <= 4 && !(races.length % 100 >= 12 && races.length % 100 <= 14) ? 'а' : 'ов'}</span></strong><small>${completed} с результатом или статусом</small></div>
        <button id="copy-athlete" type="button" class="copy-button">Скопировать ссылку</button></div>
    </section>${races.length ? first : '<div class="all-complete">У спортсмена пока нет индивидуальных стартов.</div>'}
    <div class="starts-title"><h2 class="section-title">Все заплывы</h2><span>${races.length} в расписании</span></div>
    ${days.map(day => {
      const rows = races.filter(race => race.day === day);
      return `<div class="day-divider">${esc(day)} <span></span><small>${rows.length} стартов</small></div><div class="races">${rows.map(renderRace).join('')}</div>`;
    }).join('')}`;

    $('#copy-athlete').addEventListener('click', async () => {
      const button = $('#copy-athlete');
      try {
        await navigator.clipboard.writeText(location.href);
        button.textContent = 'Ссылка скопирована';
      } catch {
        button.textContent = 'Ссылка есть в адресной строке';
      }
    });
  }

  function renderProgram() {
    $('#program-view').innerHTML = program.map(section => `
      <h2 class="program-date">${esc(section.day)}</h2>
      <div class="program-day">${section.rows.map(([time, number, title, gender]) => `
        <div class="program-row"><time>${esc(time)}</time><span class="program-num">№ ${esc(number)}</span><strong>${esc(title)}</strong><small>${esc(gender)}</small></div>`).join('')}
      </div>`).join('') || '<div class="surface empty-view">Программа не указана в файле.</div>';
  }

  function choose(id) {
    const athlete = athleteById.get(id);
    if (!athlete) return;
    chosen = id;
    $('#search').value = name(athlete);
    $('#clear-search').hidden = false;
    const url = new URL(location.href);
    url.searchParams.set('athlete', id);
    history.replaceState(null, '', url);
    closeSuggestions();
    setTab('athlete');
    renderAthlete();
  }

  $('#search').addEventListener('input', showSuggestions);
  $('#search').addEventListener('focus', showSuggestions);
  $('#search').addEventListener('keydown', event => {
    if (event.key === 'Escape') closeSuggestions();
    if (event.key === 'Enter') {
      const first = matches($('#search').value)[0];
      if (first) { event.preventDefault(); choose(first.id); }
    }
    if (event.key === 'ArrowDown') {
      const first = $('#suggestions button[data-id]');
      if (first) { event.preventDefault(); first.focus(); }
    }
  });
  $('#suggestions').addEventListener('click', event => {
    const button = event.target.closest('button[data-id]');
    if (button) choose(button.dataset.id);
  });
  $('#suggestions').addEventListener('keydown', event => {
    const options = [...$('#suggestions').querySelectorAll('button[data-id]')];
    const current = options.indexOf(document.activeElement);
    if (event.key === 'Escape') { event.preventDefault(); closeSuggestions(); $('#search').focus(); }
    if (event.key === 'Enter' && current >= 0) { event.preventDefault(); choose(options[current].dataset.id); }
    if (['ArrowDown', 'ArrowUp'].includes(event.key)) {
      event.preventDefault();
      const next = options[current + (event.key === 'ArrowDown' ? 1 : -1)];
      if (next) next.focus();
      else if (event.key === 'ArrowUp' && current === 0) $('#search').focus();
    }
  });
  $('#clear-search').addEventListener('click', () => {
    $('#search').value = '';
    $('#clear-search').hidden = true;
    $('#search').focus();
    closeSuggestions();
  });
  document.addEventListener('click', event => {
    if (!event.target.closest('.search-panel')) closeSuggestions();
  });
  $('#tab-athlete').addEventListener('click', () => setTab('athlete'));
  $('#tab-program').addEventListener('click', () => setTab('program'));
  $('.tabs').addEventListener('keydown', event => {
    if (!['ArrowRight', 'ArrowLeft'].includes(event.key)) return;
    event.preventDefault();
    const next = $('#tab-athlete') === document.activeElement ? $('#tab-program') : $('#tab-athlete');
    next.click(); next.focus();
  });

  const initialId = new URLSearchParams(location.search).get('athlete');
  renderProgram();
  if (initialId && athleteById.has(initialId)) choose(initialId);
  else renderAthlete();
})();
