const $ = selector => document.querySelector(selector);
const $$ = selector => [...document.querySelectorAll(selector)];
const rows = $$('.original-publication');
let selectedId = '2026/VOSTOK/1224';

function showTab(name) {
  for (const tab of $$('.original-tab')) {
    const active = tab.dataset.infoTab === name;
    tab.classList.toggle('active', active);
    tab.setAttribute('aria-selected', String(active));
    tab.tabIndex = active ? 0 : -1;
    $(`#panel-view-${tab.dataset.infoTab}`).hidden = !active;
  }
}
$$('.original-tab').forEach((tab, index, tabs) => {
  tab.addEventListener('click', () => showTab(tab.dataset.infoTab));
  tab.addEventListener('keydown', event => {
    const offset = event.key === 'ArrowRight' ? 1 : event.key === 'ArrowLeft' ? -1 : 0;
    if (!offset) return;
    event.preventDefault();
    const next = tabs[(index + offset + tabs.length) % tabs.length];
    showTab(next.dataset.infoTab);
    next.focus();
  });
});

function clearFile() {
  $('#design-file').value = '';
  $('#file-caption').textContent = 'Выбрать файл';
  $('#file-feedback').textContent = 'Макет: файл не читается и не отправляется.';
  $('#file-feedback').className = 'mini-feedback';
  $('#mock-review').hidden = true;
  $('#check-awaiting').hidden = false;
  $('#mock-result').hidden = true;
  $('#mock-publish').disabled = true;
}
function selectRow(row) {
  selectedId = row.dataset.id;
  rows.forEach(item => {
    const active = item === row;
    item.classList.toggle('selected', active);
    item.setAttribute('aria-pressed', String(active));
  });
  $('#selected-name').textContent = row.dataset.title;
  $('#selected-path').textContent = selectedId.split('/').join(' / ');
  $('#future-path').textContent = `/${selectedId}/athletes.html`;
  $('#original-file-path').textContent = `/${selectedId}/index.html`;
  $('#original-public-link').href = `https://swimtab.ru/${selectedId}/index.html`;
  clearFile();
}
rows.forEach(row => row.addEventListener('click', () => selectRow(row)));

function filterRows() {
  const query = $('#publication-search').value.toLocaleLowerCase('ru').replace(/ё/g, 'е').trim();
  const year = $('#year-filter').value;
  const series = $('#series-filter').value;
  let visible = 0;
  rows.forEach(row => {
    const key = `${row.dataset.id} ${row.dataset.title}`.toLocaleLowerCase('ru').replace(/ё/g, 'е');
    row.hidden = !(key.includes(query) && (year === 'all' || row.dataset.id.startsWith(year + '/')) && (series === 'all' || row.dataset.id.split('/')[1] === series));
    if (!row.hidden) visible += 1;
  });
  $('#publication-count').textContent = `${visible} из ${rows.length} публикаций`;
  $('#publications-empty').hidden = visible !== 0;
}
$('#publication-search').addEventListener('input', filterRows);
$('#year-filter').addEventListener('change', filterRows);
$('#series-filter').addEventListener('change', filterRows);
$('#refresh-publications').addEventListener('click', () => {
  $('#publication-search').value = '';
  $('#year-filter').value = 'all';
  $('#series-filter').value = 'all';
  filterRows();
});

$('#design-file').addEventListener('change', () => {
  const file = $('#design-file').files?.[0];
  const feedback = $('#file-feedback');
  $('#mock-result').hidden = true;
  feedback.className = 'mini-feedback';
  const valid = file && /\.(lef|lxf|xml)$/i.test(file.name) && file.size <= 15 * 1024 * 1024;
  $('#file-caption').textContent = file?.name || 'Выбрать файл';
  $('#mock-publish').disabled = !valid;
  $('#mock-review').hidden = !valid;
  $('#check-awaiting').hidden = Boolean(valid);
  if (!file) feedback.textContent = 'Макет: файл не читается и не отправляется.';
  else if (!valid) {
    feedback.classList.add('error');
    feedback.textContent = 'Выберите .lef, .lxf или .xml размером до 15 МБ.';
  } else {
    feedback.classList.add('selected');
    feedback.textContent = 'Файл выбран. В макете показаны примерные данные; содержимое файла не проверяется.';
  }
});
$('#mock-publish').addEventListener('click', () => {
  if ($('#mock-publish').disabled) return;
  $('#mock-result').hidden = false;
});
showTab('details');
