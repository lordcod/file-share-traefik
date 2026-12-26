/* SwimTab athlete search and start lists — production, zero external JS. */
(() => {
  'use strict';

  const $ = (selector) => document.querySelector(selector);
  const esc = (value) => String(value ?? '').replace(/[&<>"']/g, char => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[char]);
  const normalize = (value) => String(value ?? '').trim().toLocaleLowerCase('ru').replace(/ё/g, 'е');
  const name = (athlete) => `${athlete.last} ${athlete.first}`.trim();
  // Substring search (not just name prefixes) over a per-snapshot trigram index.
  // One/two-letter queries scan cached strings; indexes rebuild only when data
  // changes, never while typing. Candidate lists follow display order.
  const grams = value => new Set(Array.from({length: Math.max(0, value.length - 2)}, (_, i) => value.slice(i, i + 3)));

  function indexSnapshot(snapshot) {
    if (!snapshot || snapshot.schemaVersion !== 1 || !snapshot.meet ||
        typeof snapshot.meet.name !== 'string' ||
        !['clubs', 'athletes', 'sessions', 'events', 'heats', 'starts']
          .every(key => Array.isArray(snapshot[key]))) {
      throw new Error('Invalid public competition snapshot');
    }
    const clubs = new Map(snapshot.clubs.map(club => [club.id, club.name]));
    const sessionById = new Map(snapshot.sessions.map(session => [session.id, session]));
    const eventById = new Map(snapshot.events.map(event => [event.id, event]));
    const heatById = new Map(snapshot.heats.map(heat => [heat.id, heat]));
    const eventsBySession = new Map(snapshot.sessions.map(session => [session.id, []]));
    const heatsByEvent = new Map(snapshot.events.map(event => [event.id, []]));
    const startsByEvent = new Map(snapshot.events.map(event => [event.id, []]));
    const eventCounts = new Map(snapshot.events.map(event => [event.id, {starts: 0, results: 0}]));
    if (snapshot.athletes.some(athlete => !athlete || !clubs.has(athlete.clubId) ||
        typeof athlete.last !== 'string' || typeof athlete.first !== 'string') ||
        snapshot.events.some(event => !sessionById.has(event.sessionId)) ||
        snapshot.heats.some(heat => !eventById.has(heat.eventId))) {
      throw new Error('Public competition references are incomplete');
    }
    for (const event of snapshot.events) eventsBySession.get(event.sessionId).push(event);
    for (const heat of snapshot.heats) heatsByEvent.get(heat.eventId).push(heat);
    for (const events of eventsBySession.values()) events.sort((a, b) => a.num - b.num);
    for (const heats of heatsByEvent.values()) heats.sort((a, b) => a.num - b.num);
    const indexedAthletes = snapshot.athletes.map(athlete =>
      ({...athlete, club: clubs.get(athlete.clubId) || ''}))
      .sort((a, b) => name(a).localeCompare(name(b), 'ru'));
    const athleteById = new Map(indexedAthletes.map(athlete => [athlete.id, athlete]));
    const rows = indexedAthletes.map(athlete => normalize(`${name(athlete)} ${athlete.club} ${athlete.year ?? ''}`));
    const searchIndex = new Map();
    rows.forEach((value, i) => {
      for (const gram of grams(value)) {
        if (!searchIndex.has(gram)) searchIndex.set(gram, []);
        searchIndex.get(gram).push(i);
      }
    });
    const startsByAthlete = new Map();
    for (const start of snapshot.starts) {
      if (!start || !Array.isArray(start.athleteIds) || !eventById.has(start.eventId) ||
          (start.heatId != null && (!heatById.has(start.heatId) ||
            heatById.get(start.heatId).eventId !== start.eventId))) {
        throw new Error('Public competition start references are incomplete');
      }
      startsByEvent.get(start.eventId).push(start);
      const count = eventCounts.get(start.eventId);
      count.starts++;
      if (start.result || start.status) count.results++;
      for (const id of start.athleteIds) {
        if (!athleteById.has(id)) throw new Error('Public competition athlete is missing');
        if (!startsByAthlete.has(id)) startsByAthlete.set(id, []);
        startsByAthlete.get(id).push(start);
      }
    }
    return {
      snapshot, athletes: indexedAthletes,
      athleteById, eventById, sessionById, heatById,
      eventsBySession, heatsByEvent, startsByEvent, eventCounts,
      startsByAthlete, searchRows: rows, searchIndex,
      surnamePrefixes: indexedAthletes.map(athlete => normalize(athlete.last)),
      allIndices: rows.map((_, i) => i),
    };
  }

  let model = indexSnapshot(JSON.parse($('#swimtab-data').textContent));
  const details = athlete => [athlete.year == null ? '' : `${athlete.year} г. р.`, athlete.club].filter(Boolean).join(', ');
  const rounds = {PRE: 'Предварительные', SEM: 'Полуфинал', FIN: 'Финал', TIM: '', SOP: 'Переплыв'};
  const eventTitle = event => [event.name, rounds[event.round] || ''].filter(Boolean).join(', ');
  function raceView(start) {
    const event = model.eventById.get(start.eventId);
    const session = model.sessionById.get(event.sessionId);
    const heat = model.heatById.get(start.heatId);
    return {...start, date: session.date, day: session.day, sessionNum: session.num,
      num: event.num, name: eventTitle(event), heat: heat?.num ?? null,
      time: heat?.time || event.time || session.time || null,
      timeType: heat?.time ? 'heat' : event.time ? 'event' : session.time ? 'session' : 'unknown'};
  }
  const statusLabels = {
    DNS: 'НЕ ЯВИЛСЯ', DNF: 'НЕ ФИНИШИРОВАЛ', DSQ: 'ДИСКВАЛИФИКАЦИЯ',
    WDR: 'СНЯТ', SICK: 'БОЛЕН', EXH: 'ВНЕ КОНКУРСА', RJC: 'ЗАЯВКА ОТКЛОНЕНА',
  };
  const timeLabels = {
    heat: 'Время заплыва', event: 'Дистанция',
    session: 'Сессия', unknown: 'Время не указано',
  };
  const displayTime = race => race.time
    ? (race.timeType === 'heat' ? race.time : `с ${race.time}`)
    : '—';
  const stageLabels = {
    0: '', 1: 'Заявки', 2: 'Заплывы сформированы',
    3: 'Идёт', 4: 'Предварительные', 5: 'Официальные',
  };
  const isSet = value => value !== null && value !== undefined;
  const stageLabel = code => !isSet(code) ? '' :
    Object.hasOwn(stageLabels, code) ? stageLabels[code] : `Статус: ${code}`;
  const officialLabel = value => value === true ? 'Официально' : value === false ? 'Неофициально' : '';
  const countLabel = (n, one, few, many) =>
    n % 10 === 1 && n % 100 !== 11 ? one :
      n % 10 >= 2 && n % 10 <= 4 && (n % 100 < 12 || n % 100 > 14) ? few : many;

  let chosen = null;
  let chosenPerson = null;
  let activeOption = -1;
  const expandedEvents = new Set();
  const expandedExtras = new Set();

  function matches(query) {
    const words = normalize(query).split(/\s+/).filter(Boolean);
    if (!words.length) return {total: 0, visible: []};
    let candidates = model.allIndices;
    for (const word of words) {
      for (const gram of grams(word)) {
        const found = model.searchIndex.get(gram);
        if (!found) return {total: 0, visible: []};
        if (found.length < candidates.length) candidates = found;
      }
    }
    let total = 0;
    const preferred = [], other = [];
    for (const i of candidates) {
      if (!words.every(word => model.searchRows[i].includes(word))) continue;
      total++;
      const bucket = model.surnamePrefixes[i].startsWith(words[0]) ? preferred : other;
      if (bucket.length < 15) bucket.push(model.athletes[i]);
    }
    return {total, visible: preferred.concat(other).slice(0, 15)};
  }

  function closeSuggestions() {
    $('#suggestions').hidden = true;
    $('#search').setAttribute('aria-expanded', 'false');
    $('#search').removeAttribute('aria-activedescendant');
    activeOption = -1;
    $('#search-feedback').hidden = true;
  }

  function highlightOption(index) {
    const options = [...$('#suggestions').querySelectorAll('[role="option"]')];
    if (!options.length) return;
    activeOption = (index + options.length) % options.length;
    for (const [i, option] of options.entries()) {
      option.setAttribute('aria-selected', String(i === activeOption));
      option.classList.toggle('highlighted', i === activeOption);
    }
    $('#search').setAttribute('aria-activedescendant', options[activeOption].id);
    options[activeOption].scrollIntoView({block: 'nearest'});
  }

  function showSuggestions() {
    const list = $('#suggestions');
    const search = $('#search').value;
    const {total, visible} = matches(search);
    const feedback = $('#search-feedback');
    $('#clear-search').hidden = !search;
    $('#search').removeAttribute('aria-activedescendant');
    activeOption = -1;
    if (!search.trim()) {
      closeSuggestions();
      return;
    }
    list.innerHTML = visible.map((athlete, index) => `
      <div id="search-option-${index}" class="suggestion" role="option" aria-selected="false" data-id="${esc(athlete.id)}">
        <span class="suggestion-avatar" aria-hidden="true">${esc((athlete.last || '?').slice(0, 1) + (athlete.first || '?').slice(0, 1))}</span>
        <span class="suggestion-text"><strong>${esc(name(athlete))}</strong>
        <small>${esc(details(athlete))}</small></span>
      </div>`).join('');
    list.hidden = !visible.length;
    $('#search').setAttribute('aria-expanded', String(Boolean(visible.length)));
    feedback.hidden = Boolean(visible.length && total <= visible.length);
    feedback.textContent = !visible.length
      ? 'Совпадений нет. Попробуйте другую часть имени или название команды.' + (chosen ? ' Ранее выбранный спортсмен не изменился.' : '')
      : total > visible.length ? `Найдено ${total}. Показаны первые ${visible.length} — уточните запрос.` : '';
  }

  function setTab(tab) {
    const isAthlete = tab === 'athlete';
    if (!isAthlete && !$('#program-view').hasChildNodes()) renderProgram();
    $('#athlete-view').hidden = !isAthlete;
    $('#program-view').hidden = isAthlete;
    $('#tab-athlete').classList.toggle('active', isAthlete);
    $('#tab-program').classList.toggle('active', !isAthlete);
    $('#tab-athlete').setAttribute('aria-selected', String(isAthlete));
    $('#tab-program').setAttribute('aria-selected', String(!isAthlete));
    $('#tab-athlete').tabIndex = isAthlete ? 0 : -1;
    $('#tab-program').tabIndex = isAthlete ? -1 : 0;
  }

  function startAssignment(label, number, missing) {
    const value = number == null ? `<small>${missing}</small>` : `<strong>${esc(number)}</strong>`;
    return `<span><span class="start-field-label">${label}</span> ${value}</span>`;
  }

  function renderRace(race, featured = false) {
    const programLabel = race.heatId ? 'Заплыв' : 'Дистанция';
    const timeLabel = timeLabels[race.timeType] || timeLabels.unknown;
    const timeHint = race.timeType === 'session' ? 'Начало сессии, не время заплыва'
      : race.timeType === 'event' ? 'Начало дистанции, не время заплыва' : '';
    const result = race.result ? `<strong>${esc(race.result)}</strong>` : '';
    const status = race.status ? `<span class="status-text">${esc(statusLabels[race.status] || race.status)}</span>` : '';
    const places = (race.places || []).map(place =>
      `<small>${esc(place.place)} место${place.category ? ', ' + esc(place.category) : ''}</small>`).join('');
    const pending = !result && !status && !places;
    return `<article class="start-card ${featured ? 'next-start' : 'race'}" ${featured ? 'aria-labelledby="next-heading"' : ''}>
      <div class="start-card-body">
        <div class="start-description">
          <span class="start-number"><span class="visually-hidden">Дистанция </span>№ ${esc(race.num)}</span>
          <div class="start-event">
            <h3${featured ? ' id="next-heading"' : ''}>${esc(race.name)}</h3>
            ${race.team ? `<small>${esc(race.team)}</small>` : ''}
            ${featured ? '<span class="next-label">Следующий старт</span>' : ''}
          </div>
        </div>
        <div class="start-meta ${featured ? 'next-meta' : 'race-pills'}">
          ${startAssignment('Заплыв', race.heat, 'не назначен')}
          ${startAssignment('Дорожка', race.lane, 'не назначена')}
        </div>
        <div class="start-clock ${featured ? 'next-time' : 'race-clock'}"${timeHint ? ` title="${esc(timeHint)}"` : ''}>
          ${timeHint ? `<small aria-hidden="true">${esc(timeLabel)}</small><span class="visually-hidden">${esc(timeHint)}</span>`
            : `<small class="${race.timeType === 'heat' ? 'start-field-label' : ''}">${esc(timeLabel)}</small>`}
          ${race.time ? `<strong>${esc(displayTime(race))}</strong>` : ''}
        </div>
        <div class="start-outcome ${pending ? 'is-pending' : ''} ${featured ? 'next-outcome' : 'race-result'}">
          ${pending ? '<span class="start-pending" title="Результат не опубликован"><span aria-hidden="true">—</span><span class="visually-hidden">Результат не опубликован</span></span>'
            : `<span class="start-field-label">Результат</span>${result}${status}${places}`}
        </div>
        <button type="button" class="start-program-link ${featured ? 'next-program-link' : 'race-program-link'}" aria-label="Открыть ${race.heatId ? 'заплыв' : 'дистанцию'} в программе" data-program-event="${esc(race.eventId)}" data-program-heat="${esc(race.heatId)}"><span class="program-target">${programLabel}</span><span class="program-action">В программу</span> <span aria-hidden="true">↗</span></button>
      </div>
    </article>`;
  }

  function renderAthlete() {
    const athlete = model.athleteById.get(chosen);
    const container = $('#athlete-content');
    if (!athlete) {
      container.innerHTML = chosen
        ? '<p class="empty-view">Выбранного спортсмена нет в последнем обновлении. Можно найти другого выше.</p>'
        : '<div class="empty-view empty-starts"><p>Выберите спортсмена в поиске — здесь появятся его старты.</p><button class="browse-program" type="button" data-browse-program>Посмотреть все дистанции <span aria-hidden="true">→</span></button></div>';
      return;
    }
    const races = (model.startsByAthlete.get(chosen) || []).map(raceView).sort((a, b) =>
      a.date.localeCompare(b.date) || a.sessionNum - b.sessionNum || a.num - b.num || (a.heat ?? 0) - (b.heat ?? 0));
    const next = races.find(race => !race.result && !race.status);
    const days = new Map();
    for (const race of races) {
      if (!days.has(race.date)) days.set(race.date, []);
      days.get(race.date).push(race);
    }

    container.innerHTML = `<section class="surface profile-card">
      <div class="profile-identity"><h2 id="chosen-name" tabindex="-1">${esc(name(athlete))}</h2><p>${esc(details(athlete))}</p></div>
      <div class="profile-actions"><button id="change-athlete" type="button" class="profile-button">Другой спортсмен</button>
        <button id="copy-athlete" type="button" class="copy-button">Скопировать ссылку</button></div>
    </section><div class="starts-title"><h2 class="section-title">Все старты спортсмена <span class="start-count">${races.length}</span></h2></div>
    ${races.length ? '' : '<p class="empty-view">Старты пока не указаны.</p>'}
    ${[...days.values()].map(rows => `
      <div class="day-divider">${esc(rows[0].day)} <span></span><small>${rows.length} ${countLabel(rows.length, 'старт', 'старта', 'стартов')}</small></div>
      <div class="races">
        <div class="starts-columns" aria-hidden="true">
          <div class="start-description"><span>№</span><span>Дистанция</span></div>
          <div class="start-meta"><span>Заплыв</span><span>Дорожка</span></div>
          <span>Время</span><span>Результат</span><span>Программа</span>
        </div>
        ${rows.map(race => renderRace(race, race === next)).join('')}
      </div>
    `).join('')}
    <div class="browse-section"><span>${races.length === 1 ? 'У спортсмена один старт.' : 'Общая программа соревнований'}</span><button class="browse-program" type="button" data-browse-program>Посмотреть все дистанции <span aria-hidden="true">→</span></button></div>`;

  }

  function programStart(start) {
    const roster = start.athleteIds.map(id => model.athleteById.get(id)).filter(Boolean);
    const person = roster[0];
    const isRelay = Boolean(start.relay);
    const label = isRelay ? (start.team || 'Эстафетная команда') : person ? name(person) : 'Спортсмен';
    const subline = isRelay
      ? roster.length ? `Состав: ${roster.map(name).join(', ')}` : 'Состав не указан'
      : person?.club || '';
    const result = start.result ? `<strong>${esc(start.result)}</strong>` : '';
    const status = start.status ? `<span class="program-result-state">${esc(statusLabels[start.status] || start.status)}</span>` : '';
    const meta = [
      ...(start.places || []).map(place => `${place.place} место${place.category ? ', ' + place.category : ''}`),
      isSet(start.points) && start.points !== '' ? `Очки: ${start.points}` : '',
      isSet(start.official) ? officialLabel(start.official) : '',
      start.recordedTime ? `Зафиксированное время: ${start.recordedTime}` : '',
    ].filter(Boolean);
    const splits = Object.entries(start.splits || {});
    return `<div class="program-start">
      <span class="program-start-lane">${start.lane == null ? '—' : `Дор. ${esc(start.lane)}`}</span>
      <div class="program-start-person">
        ${!isRelay && person ? `<button type="button" class="program-athlete-link" data-athlete="${esc(person.id)}">${esc(label)}</button>` :
          `<strong>${esc(label)}</strong>`}
        ${subline ? `<small>${esc(subline)}</small>` : ''}
        ${meta.length ? `<div class="program-start-meta">${meta.map(value => `<span>${esc(value)}</span>`).join('')}</div>` : ''}
        ${splits.length ? `<details class="program-splits">
          <summary>Отсечки (${splits.length})</summary>
          <div>${splits.map(([distance, time]) => `<span>${esc(distance)}: ${esc(time)}</span>`).join('')}</div>
        </details>` : ''}
      </div>
      <div class="program-start-result">${result || status ? result + status : '—'}</div>
    </div>`;
  }

  function renderEventDetails(id) {
    const heats = model.heatsByEvent.get(id) || [];
    const starts = model.startsByEvent.get(id) || [];
    const byHeat = new Map(heats.map(heat => [heat.id, []]));
    const unassigned = [];
    for (const start of starts) {
      if (start.heatId && byHeat.has(start.heatId)) byHeat.get(start.heatId).push(start);
      else unassigned.push(start);
    }
    const renderHeat = (heat, rows) => {
      rows.sort((a, b) => (a.lane ?? Infinity) - (b.lane ?? Infinity));
      const info = heat ? [
        heat.time || '',
        stageLabel(heat.status),
      ].filter(Boolean) : [];
      return `<section class="program-heat" data-heat-id="${esc(heat?.id)}" tabindex="-1">
        <div class="program-heat-heading">
          <strong>${heat ? `Заплыв ${esc(heat.num)}` : 'Без распределения по заплывам'}</strong>
          ${info.length ? `<span>${esc(info.join(', '))}</span>` : ''}
          <small>${rows.length} ${countLabel(rows.length, 'старт', 'старта', 'стартов')}</small>
        </div>
        ${rows.length ? rows.map(programStart).join('') :
          '<div class="program-heat-empty">Участники пока не указаны.</div>'}
      </section>`;
    };
    const items = heats.map(heat => renderHeat(heat, byHeat.get(heat.id)));
    if (unassigned.length) items.push(renderHeat(null, unassigned));
    return items.join('') || '<p class="program-heat-empty">Заявки и результаты пока не опубликованы.</p>';
  }

  function renderStandingRows(standing) {
    return `<div class="program-table-wrap">
      <table class="program-table">
        <thead><tr><th scope="col">Место</th><th scope="col">Участник / команда</th>
          <th scope="col">${standing.kind === 'medals' ? 'Медали (З/С/Б)' : 'Очки'}</th></tr></thead>
        <tbody>${standing.rows.map(row => `<tr>
          <td>${isSet(row.place) ? esc(row.place) : '—'}</td>
          <th scope="row">${esc(row.name)}</th>
          <td>${standing.kind === 'medals'
            ? (Array.isArray(row.medals) ? row.medals.map(esc).join(' / ') : '—')
            : isSet(row.points) ? esc(row.points) : '—'}</td>
        </tr>`).join('')}</tbody>
      </table>
    </div>`;
  }

  function renderRecords() {
    return `<div class="program-records">
      ${(model.snapshot.records || []).map(record => `
        <div class="program-record">
          <div><strong>${esc(record.name)}</strong><span>${esc(record.athlete)}</span>
          ${[record.club, record.date, record.meet].filter(Boolean).length
            ? `<small>${[record.club, record.date, record.meet].filter(Boolean).map(esc).join(', ')}</small>` : ''}
          </div><b>${esc(record.result)}</b>
        </div>`).join('')}
    </div>`;
  }

  function programEventRow(event, session, index) {
    const heats = model.heatsByEvent.get(event.id) || [];
    const counts = model.eventCounts.get(event.id);
    const expanded = expandedEvents.has(event.id);
    const timeType = event.time ? 'event' : session.time ? 'session' : 'unknown';
    const stats = [
      event.gender,
      heats.length ? `${heats.length} ${countLabel(heats.length, 'заплыв', 'заплыва', 'заплывов')}` : '',
      counts.starts ? `${counts.starts} ${countLabel(counts.starts, 'старт', 'старта', 'стартов')}` : '',
      counts.results ? `${counts.results} ${countLabel(counts.results, 'результат', 'результата', 'результатов')}` : '',
      stageLabel(event.status),
      isSet(event.official) && (event.status !== 5 || event.official === false)
        ? officialLabel(event.official) : '',
    ].filter(Boolean);
    return `<div class="program-entry">
      <button type="button" class="program-row program-toggle" data-event="${esc(event.id)}"
        aria-expanded="${expanded}" aria-controls="program-event-${index}">
        <span class="program-time"><strong>${esc(displayTime({time: event.time || session.time, timeType}))}</strong><small>${esc(timeType === 'event' ? 'начало дистанции' : timeType === 'session' ? 'начало сессии' : 'нет времени')}</small></span>
        <span class="program-num">№ ${esc(event.num)}</span>
        <span class="program-main"><strong>${esc(eventTitle(event))}</strong>
          <small>${esc(stats.join(', '))}</small></span>
        <svg class="program-chevron" viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor"
          stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m6 9 6 6 6-6"/></svg>
      </button>
      <div id="program-event-${index}" class="program-details" ${expanded ? 'data-loaded="true"' : 'hidden'}>
        ${expanded ? renderEventDetails(event.id) : ''}
      </div>
    </div>`;
  }

  function programExtraRow(label, subline, type, index, details) {
    const key = type === 'records' ? 'records' : `standing-${index}`;
    const expanded = expandedExtras.has(key);
    return `<div class="program-entry">
      <button type="button" class="program-extra-toggle" data-extra="${esc(key)}"
        aria-expanded="${expanded}" aria-controls="program-extra-${index}-${type}">
        <span><strong>${esc(label)}</strong><small>${esc(subline)}</small></span>
        <svg class="program-chevron" viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor"
          stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m6 9 6 6 6-6"/></svg>
      </button>
      <div id="program-extra-${index}-${type}" class="program-extra-details" ${expanded ? 'data-loaded="true"' : 'hidden'}>
        ${expanded ? details() : ''}
      </div>
    </div>`;
  }

  function renderProgram() {
    const sections = model.snapshot.sessions.map(session => ({
      session, events: model.eventsBySession.get(session.id) || [],
    })).filter(group => group.events.length);
    let counter = 0;
    const program = sections.map(({session, events}) => `
      <h2 class="program-date">${esc(session.day)}. Сессия ${esc(session.num)}${session.time ? ', ' + esc(session.time) : ''}</h2>
      <div class="program-day">${events.map(event => programEventRow(event, session, counter++)).join('')}</div>`).join('') ||
      '<div class="surface empty-view">Программа пока не опубликована.</div>';
    const standings = (model.snapshot.standings || []).filter(standing => standing.rows?.length);
    const standingsHtml = standings.length ? `<section class="program-extra-section">
      <h2 class="program-date">Зачёты</h2><div class="program-day">
      ${standings.map((standing, index) => programExtraRow(
        standing.name, [standing.category, `${standing.rows.length} участников`].filter(Boolean).join(', '),
        'standing', index, () => renderStandingRows(standing),
      )).join('')}</div></section>` : '';
    const records = model.snapshot.records || [];
    const recordsHtml = records.length ? `<section class="program-extra-section">
      <h2 class="program-date">Рекорды</h2><div class="program-day">
      ${programExtraRow('Опубликованные рекорды', `${records.length} ${countLabel(records.length, 'запись', 'записи', 'записей')}`,
        'records', 0, renderRecords)}</div></section>` : '';
    $('#program-view').innerHTML = program + standingsHtml + recordsHtml;
  }

  // One handler for every revision. Detail DOM is built only upon expansion;
  // a rebuilt program restores the opened event IDs from expandedEvents.
  $('#program-view').addEventListener('click', event => {
    const athlete = event.target.closest('.program-athlete-link');
    if (athlete) {
      choose(athlete.dataset.athlete);
      return;
    }
    const button = event.target.closest('.program-toggle, .program-extra-toggle');
    if (!button) return;
    const isEvent = button.matches('.program-toggle');
    const key = isEvent ? button.dataset.event : button.dataset.extra;
    const expanded = isEvent ? expandedEvents : expandedExtras;
    const open = !expanded.has(key);
    if (open) expanded.add(key);
    else expanded.delete(key);
    button.setAttribute('aria-expanded', String(open));
    const details = button.nextElementSibling;
    if (open && !details.dataset.loaded) {
      if (isEvent) details.innerHTML = renderEventDetails(key);
      else if (key === 'records') details.innerHTML = renderRecords();
      else {
        const index = Number(key.slice('standing-'.length));
        const standing = (model.snapshot.standings || []).filter(group => group.rows?.length)[index];
        details.innerHTML = standing ? renderStandingRows(standing) : '';
      }
      details.dataset.loaded = 'true';
    }
    details.hidden = !open;
  });

  function choose(id) {
    const athlete = model.athleteById.get(id);
    if (!athlete) return;
    chosen = id;
    chosenPerson = athlete;
    $('#search').value = name(athlete);
    $('#clear-search').hidden = false;
    const url = new URL(location.href);
    url.searchParams.set('athlete', id);
    history.replaceState(null, '', url);
    closeSuggestions();
    setTab('athlete');
    renderAthlete();
    $('#selection-status').textContent = `Открыты старты спортсмена: ${name(athlete)}.`;
  }

  function openProgramEvent(id, heatId) {
    setTab('program');
    const row = [...$('#program-view').querySelectorAll('.program-toggle')]
      .find(button => button.dataset.event === id);
    if (!row) {
      $('#tab-program').focus();
      return;
    }
    if (row.getAttribute('aria-expanded') !== 'true') row.click();
    const target = heatId ? [...row.nextElementSibling.querySelectorAll('.program-heat')]
      .find(heat => heat.dataset.heatId === heatId) || row : row;
    target.focus({preventScroll: true});
    target.scrollIntoView({block: 'center', behavior: 'instant'});
  }

  function updateMeet(info, source, updatedAt) {
    const meet = info.meet;
    $('#meet-intro-name').textContent = meet.name;
    $('#meet-intro-date').textContent = meet.date || '';
    $('#meet-intro-city').textContent = meet.city || '';
    $('#meet-intro-city').hidden = !meet.city;
    $('#meet-panel-pool').textContent = meet.pool || '';
    $('.search-count').textContent = `${info.athletes.length} участников`;
    document.title = `Мой старт — ${meet.name} | SwimTab`;
    $('meta[name="description"]').content = `Старты, заплывы, дорожки и результаты спортсменов — ${meet.name}`;
    const time = new Date(updatedAt);
    const stamp = Number.isNaN(time.getTime()) ? '' : time.toLocaleString('ru-RU', {day: '2-digit', month: '2-digit', year: 'numeric', hour: '2-digit', minute: '2-digit'});
    $('#data-status').textContent = stamp ? `Данные обновлены: ${stamp}` : 'По данным организатора';
  }

  function refreshSnapshot(next) {
    const previous = model.athleteById.get(chosen) || chosenPerson;
    // Both import modes may give the same person different source IDs. Only
    // migrate a selection when the matching name/year is unambiguous.
    if (previous && !next.athleteById.has(chosen)) {
      let candidates = next.athletes.filter(athlete =>
        normalize(name(athlete)) === normalize(name(previous)) && athlete.year === previous.year);
      if (candidates.length > 1) {
        candidates = candidates.filter(athlete => normalize(athlete.club) === normalize(previous.club));
      }
      if (candidates.length === 1) {
        chosen = candidates[0].id;
        const url = new URL(location.href);
        url.searchParams.set('athlete', chosen);
        history.replaceState(null, '', url);
      }
    }
    model = next;
    $('#event-count').textContent = model.snapshot.events.length;
    if (model.athleteById.has(chosen)) chosenPerson = model.athleteById.get(chosen);
    renderAthlete();
    if (chosen) $('#selection-status').textContent = model.athleteById.has(chosen)
      ? 'Данные выбранного спортсмена обновлены.'
      : 'Выбранного спортсмена нет в новых данных. Выберите другого в поиске.';
    const programOpen = !$('#program-view').hidden;
    $('#program-view').replaceChildren();
    if (programOpen) renderProgram();
    if (!$('#suggestions').hidden) showSuggestions();
  }

  // The embedded snapshot is always usable, including for downloaded pages.
  // On published HTTP pages, revalidate the sibling JSON using the browser's
  // normal cache and ETag handling (cache: no-cache), keeping the last good data.
  if (location.protocol === 'http:' || location.protocol === 'https:') {
    const dataUrl = new URL('athletes.json', location.href);
    let revision = null;
    let inFlight = false;
    const poll = async () => {
      if (inFlight || document.visibilityState === 'hidden') return;
      inFlight = true;
      const controller = new AbortController();
      const timeout = setTimeout(() => controller.abort(), 12000);
      try {
        const response = await fetch(dataUrl, {cache: 'no-cache', signal: controller.signal});
        if (response.status === 304 || !response.ok) return;
        const result = await response.json();
        if (!result || typeof result.revision !== 'string' || !result.revision ||
            typeof result.updatedAt !== 'string' || Number.isNaN(Date.parse(result.updatedAt)) ||
            !['lenex', 'live-info'].includes(result.source) ||
            result.revision === revision) return;
        const next = indexSnapshot(result.snapshot);
        refreshSnapshot(next);
        updateMeet(next.snapshot, result.source, result.updatedAt);
        revision = result.revision;
      } catch {
        // Offline, missing JSON, or an incomplete publication: show last good data.
      } finally {
        clearTimeout(timeout);
        inFlight = false;
      }
    };
    void poll();
    setInterval(poll, 5000);
    document.addEventListener('visibilitychange', () => {
      if (document.visibilityState === 'visible') void poll();
    });
  }

  // The profile and schedule DOM are replaced by live revisions. Delegate their
  // controls once instead of attaching listeners to short-lived elements.
  $('#athlete-content').addEventListener('click', async event => {
    if (event.target.closest('[data-browse-program]')) {
      setTab('program');
      $('#tab-program').focus({preventScroll: true});
      $('#program-view').scrollIntoView({block: 'start', behavior: 'instant'});
      return;
    }
    const jump = event.target.closest('[data-program-event]');
    if (jump) {
      openProgramEvent(jump.dataset.programEvent, jump.dataset.programHeat);
      return;
    }
    if (event.target.closest('#change-athlete')) {
      $('#search').focus();
      $('#search').select();
      return;
    }
    const button = event.target.closest('#copy-athlete');
    if (!button) return;
    try {
      await navigator.clipboard.writeText(location.href);
      button.textContent = 'Ссылка скопирована';
    } catch {
      button.textContent = 'Ссылка есть в адресной строке';
    }
  });

  $('#search').addEventListener('input', showSuggestions);
  $('#search').addEventListener('focus', () => {
    const person = model.athleteById.get(chosen);
    if (person && $('#search').value === name(person)) $('#search').select();
    showSuggestions();
  });
  $('#search').addEventListener('keydown', event => {
    if (event.key === 'Escape') {
      if (!$('#suggestions').hidden) {
        event.preventDefault();
        closeSuggestions();
      }
    }
    if (event.key === 'Enter') {
      const options = $('#suggestions').querySelectorAll('[role="option"]');
      const selected = options[activeOption >= 0 ? activeOption : 0];
      if (selected && !$('#suggestions').hidden) {
        event.preventDefault();
        choose(selected.dataset.id);
        $('#chosen-name')?.focus({preventScroll: true});
      }
    }
    if (['ArrowDown', 'ArrowUp'].includes(event.key) && !$('#suggestions').hidden) {
      event.preventDefault();
      const options = $('#suggestions').querySelectorAll('[role="option"]');
      highlightOption(activeOption < 0
        ? event.key === 'ArrowDown' ? 0 : options.length - 1
        : activeOption + (event.key === 'ArrowDown' ? 1 : -1));
    }
  });
  $('#suggestions').addEventListener('click', event => {
    const option = event.target.closest('[role="option"][data-id]');
    if (option) choose(option.dataset.id);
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

  $('#event-count').textContent = model.snapshot.events.length;
  const initialId = new URLSearchParams(location.search).get('athlete');
  if (initialId && model.athleteById.has(initialId)) choose(initialId);
  else renderAthlete();
})();
