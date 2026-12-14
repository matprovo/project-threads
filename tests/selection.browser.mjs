// Real-browser check (Chromium via Playwright, skipped when it is not installed): the text of a
// conversation can be drag-selected under Hermes Desktop's real stylesheet (body user-select: none),
// even when the host or a kit component adds a select-none class around it.
// Run: HERMES_DESKTOP_PACKAGE_JSON=<deps>/package.json HERMES_STYLES=<hermes>/apps/desktop/src/styles.css node --test tests/selection.browser.mjs
import {test} from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import {createRequire} from 'node:module';
const require=createRequire(process.env.HERMES_DESKTOP_PACKAGE_JSON || import.meta.url);
let chromium=null;
try { ({chromium}=createRequire(import.meta.url)('playwright')); } catch { try { ({chromium}=require('playwright')); } catch {} }
const stylesPath=process.env.HERMES_STYLES;
const skip=!chromium ? 'playwright not installed' : (!stylesPath || !fs.existsSync(stylesPath)) ? 'HERMES_STYLES not set' : false;

test('conversation text is drag-selectable under the Hermes stylesheet, also inside a select-none host',{skip},async()=>{
  const {JSDOM}=require('jsdom');
  const dom=new JSDOM('<!doctype html><html><body></body></html>',{url:'https://fixture.invalid/'});
  for(const k of ['window','document','HTMLElement','Node','MutationObserver','Element'])Object.defineProperty(globalThis,k,{value:dom.window[k],configurable:true,writable:true});
  const React=require('react');const {renderToStaticMarkup}=require('react-dom/server');
  const reactPath=require.resolve('react'), jsxPath=require.resolve('react/jsx-runtime');
  const src=fs.readFileSync(new URL('../desktop/plugin.js',import.meta.url),'utf8')
    .replace("'@hermes/plugin-sdk'","'"+new URL('./sdk-mock-native.mjs',import.meta.url).href+"'")
    .replace("from 'react';","from 'file://"+reactPath+"';").replace("from 'react/jsx-runtime';","from 'file://"+jsxPath+"';");
  const tmp=new URL('./_plugin_sel.gen.mjs',import.meta.url);fs.writeFileSync(tmp,src);
  const mod=await import(tmp.href);
  const view={stored:'s1',messages:[{role:'user',content:'Peux-tu lister trois fruits ?'},{role:'assistant',content:'Voici trois fruits : pomme, poire, kiwi. FIN-DU-TEXTE.'}]};
  const body=renderToStaticMarkup(React.createElement(mod.Transcript,{view,name:'Coordinateur',empty:'',onReact(){},onReply(){},project:{threads:{}}}));
  const css=fs.readFileSync(stylesPath,'utf8');
  const browser=await chromium.launch();
  try {
    const page=await browser.newPage({viewport:{width:900,height:600},deviceScaleFactor:1});
    // the host wraps the plugin in a select-none container (worst case)
    await page.setContent(`<!doctype html><html><head><style>${css}</style><style>.host-none,.host-none *{user-select:none;-webkit-user-select:none}</style><style>${mod.TEXT_CSS}</style></head><body><div class="host-none" style="height:500px;display:flex;flex-direction:column">${body}</div></body></html>`);
    for(const [needle,expect] of [['FIN-DU-TEXTE','Voici trois fruits'],['Peux-tu lister','Peux-tu lister']]){
      const box=await page.locator('text='+needle).first().boundingBox();
      await page.mouse.move(box.x+2,box.y+box.height/2);await page.mouse.down();
      await page.mouse.move(box.x+box.width-2,box.y+box.height/2,{steps:8});await page.mouse.up();
      assert.match(await page.evaluate(()=>String(getSelection())),new RegExp(expect));
      await page.evaluate(()=>getSelection().removeAllRanges());
    }
  } finally { await browser.close(); fs.rmSync(tmp,{force:true}); }
});
