import assert from 'node:assert/strict';
import {mkdir} from 'node:fs/promises';
import {join} from 'node:path';
import {chromium} from '../../desk/node_modules/playwright/index.mjs';

const origin=process.env.DESIGN_ORIGIN||'http://127.0.0.1:4187';
const url=`${origin}/design/athlete-portal/`;
const output=new URL('../../desk/.review/',import.meta.url);
await mkdir(output,{recursive:true});
const chrome=process.env.CHROME_PATH||'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe';
const browser=await chromium.launch({headless:true,executablePath:chrome});
try{
  for(const [name,width,height] of [['desktop',1440,1000],['mobile',390,850],['small-phone',375,812]]){
    const page=await browser.newPage({viewport:{width,height},deviceScaleFactor:1});
    const errors=[];
    page.on('pageerror',error=>errors.push(error.message));
    await page.goto(url+'public.html',{waitUntil:'networkidle'});
    await page.locator('.race').first().waitFor();
    assert.match(await page.locator('.next-start').innerText(),/Следующий старт в программе/);
    assert.match(await page.locator('.next-start').innerText(),/09:00/);
    const widths=await page.evaluate(()=>[document.documentElement.scrollWidth,innerWidth]);
    assert.ok(widths[0]<=widths[1]+1,`Public ${name} has horizontal overflow: ${widths}`);
    if(width<600){
      const startBox=await page.locator('.next-start').boundingBox();
      const raceBox=await page.locator('.races').first().boundingBox();
      assert.ok(startBox.height<215,`Public ${name}: next-start too tall (${startBox.height})`);
      assert.ok(raceBox.y<850,`Public ${name}: first race too low (${raceBox.y})`);
    }
    await page.screenshot({path:join(output.pathname.replace(/^\/(\w:)/,'$1'),`athletes-public-${name}.png`),fullPage:true});
    await page.locator('#clear-search').click();
    assert.equal(await page.locator('.suggestion').count(),6);
    await page.locator('#search').fill('Иванова');
    assert.equal(await page.locator('.suggestion').count(),2);
    await page.locator('.suggestion').last().click();
    assert.match(await page.locator('.profile-card h2').innerText(),/Иванова/);
    assert.match(page.url(),/athlete=demo-/);
    await page.locator('#tab-program').click();
    assert.equal(await page.locator('.program-day').count(),3);
    assert.deepEqual(errors,[],`Public ${name}: ${errors}`);
    await page.close();

    const panel=await browser.newPage({viewport:{width,height},deviceScaleFactor:1});
    const panelErrors=[];
    panel.on('pageerror',error=>panelErrors.push(error.message));
    await panel.goto(url+'panel.html',{waitUntil:'networkidle'});
    await panel.locator('.original-columns').waitFor();
    assert.equal(await panel.locator('#panel-view-details').isVisible(),true);
    assert.equal(await panel.locator('.original-publication').count(),6);
    await panel.locator('#panel-tab-athletes').click();
    assert.equal(await panel.locator('.mini-stage').count(),3);
    assert.equal(await panel.getByText('Предпросмотр',{exact:true}).count(),0);
    assert.equal(await panel.locator('#mock-publish').isDisabled(),true);
    const pWidths=await panel.evaluate(()=>[document.documentElement.scrollWidth,innerWidth]);
    assert.ok(pWidths[0]<=pWidths[1]+1,`Panel ${name} has horizontal overflow: ${pWidths}`);
    await panel.screenshot({path:join(output.pathname.replace(/^\/(\w:)/,'$1'),`athletes-panel-${name}.png`),fullPage:true});
    await panel.locator('#design-file').setInputFiles({name:'start.lef',mimeType:'application/octet-stream',buffer:Buffer.from('<LENEX/>')});
    assert.match(await panel.locator('#file-feedback').innerText(),/содержимое файла не проверяется/);
    assert.equal(await panel.locator('#mock-review').isVisible(),true);
    assert.equal(await panel.locator('#mock-publish').isEnabled(),true);
    await panel.locator('#design-file').setInputFiles({name:'report.pdf',mimeType:'application/pdf',buffer:Buffer.from('x')});
    assert.match(await panel.locator('#file-feedback').innerText(),/Выберите \.lef/);
    assert.equal(await panel.locator('#mock-publish').isDisabled(),true);
    await panel.locator('#design-file').setInputFiles({name:'start.lef',mimeType:'application/octet-stream',buffer:Buffer.from('<LENEX/>')});
    await panel.locator('#mock-publish').click();
    assert.equal(await panel.locator('#mock-result').isVisible(),true);
    await panel.locator('[data-info-tab="details"]').click();
    assert.equal(await panel.locator('#panel-view-details').isVisible(),true);
    await panel.locator('.original-publication[data-id="2026/ART/02"]').click();
    assert.match(await panel.locator('#selected-name').innerText(),/Первенство спортивной школы/);
    await panel.locator('#panel-tab-athletes').click();
    assert.equal(await panel.locator('#mock-review').isVisible(),false);
    assert.equal(await panel.locator('#future-path').innerText(),'/2026/ART/02/athletes.html');
    await panel.locator('#publication-search').fill('нет такого');
    assert.equal(await panel.locator('#publications-empty').isVisible(),true);
    await panel.locator('#refresh-publications').click();
    assert.equal(await panel.locator('.original-publication:visible').count(),6);
    assert.deepEqual(panelErrors,[],`Panel ${name}: ${panelErrors}`);
    await panel.close();
  }
  console.log('Design visual checks passed: public + original-style panel, 1440px + 390px + 375px.');
}finally{await browser.close();}
