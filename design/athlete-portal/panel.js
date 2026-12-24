const $ = (selector) => document.querySelector(selector);
$('#design-file').addEventListener('change',()=>{
  const file=$('#design-file').files?.[0];
  const feedback=$('#file-feedback');
  feedback.className='file-feedback';
  const filename=file?.name||'';
  const valid=file&&/\.(lef|lxf|xml)$/i.test(filename)&&file.size<=15*1024*1024;
  $('#file-caption').textContent=file?filename:'Выбрать файл LENEX';
  if(file&&!valid){
    feedback.classList.add('error');
    feedback.textContent='Выберите файл .lef, .lxf или .xml размером до 15 МБ.';
  }else if(file){
    feedback.classList.add('selected');
    feedback.textContent='Файл выбран. Это макет: содержимое не читается и не отправляется.';
  }else{
    feedback.textContent='Демонстрация интерфейса: настоящий файл пока не обрабатывается.';
  }
  $('#mock-result').hidden=true;
});
$('#mock-publish').addEventListener('click',()=>{
  $('#mock-result').hidden=false;
  $('#mock-result').scrollIntoView({block:'nearest',behavior:'smooth'});
});
function switchInfo(type){
  const generate=type==='athletes';
  $('#generator').hidden=!generate;
  $('#other-info').hidden=generate;
  $('#other-title').textContent=type==='details'?'Сведения о публикации':'Доступ к публикации';
  document.querySelectorAll('.inspector-tab').forEach(button=>{
    button.classList.toggle('active',button.dataset.infoTab===type);
    button.setAttribute('aria-selected',String(button.dataset.infoTab===type));
  });
}
document.querySelectorAll('.inspector-tab').forEach(button=>button.addEventListener('click',()=>switchInfo(button.dataset.infoTab)));
$('#back-to-generator').addEventListener('click',()=>switchInfo('athletes'));
