// Harness contract, Desktop side: preferredHarness() must agree with pt_harness.preferred() on the
// shared vectors (tests/harness_cases.json), and settings from /status keep Hermes Native enabled.
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import {createRequire} from 'node:module';
const require=createRequire(process.env.HERMES_DESKTOP_PACKAGE_JSON || import.meta.url);
const {JSDOM}=require('jsdom');
const dom=new JSDOM('<!doctype html><html><body></body></html>',{url:'https://fixture.invalid/'});
for(const k of ['window','document','HTMLElement','Node','MutationObserver','Element'])Object.defineProperty(globalThis,k,{value:dom.window[k],configurable:true,writable:true});
Object.defineProperty(globalThis,'navigator',{value:dom.window.navigator,configurable:true});
const reactPath=require.resolve('react'), jsxPath=require.resolve('react/jsx-runtime');
const src=fs.readFileSync(new URL('../desktop/plugin.js',import.meta.url),'utf8')
  .replace("'@hermes/plugin-sdk'","'"+new URL('./sdk-mock-native.mjs',import.meta.url).href+"'")
  .replace("from 'react';","from 'file://"+reactPath+"';").replace("from 'react/jsx-runtime';","from 'file://"+jsxPath+"';");
const tmp=new URL('./_plugin_harness.gen.mjs',import.meta.url);fs.writeFileSync(tmp,src);
const mod=await import(tmp.href);
const CASES=JSON.parse(fs.readFileSync(new URL('./harness_cases.json',import.meta.url),'utf8'));

test('preferredHarness matches the shared vectors', () => {
  for (const c of CASES.preferred) assert.deepEqual(mod.preferredHarness(c.conf, c.project, c.bot, c.requested), c.expect, c.name);
});

test('public settings shape (agents under harnesses) gives the same preference', () => {
  const conf = {harnesses: {default: 'hermes-native', agents: {bravo: {harness: 'claude-code'}}}};
  assert.deepEqual(mod.preferredHarness(conf, {}, 'bravo', null), ['claude-code', 'agent']);
});

test('settings keep Hermes Native enabled and default', () => {
  let s = mod.applySettings(null);
  assert.deepEqual(s.harnesses.enabled, ['hermes-native']);
  assert.equal(s.harnesses.default, 'hermes-native');
  s = mod.applySettings({harnesses: {enabled: ['claude-code', 'Bad!'], default: 'claude-code', on_unavailable: 'next'}});
  assert.deepEqual(s.harnesses.enabled, ['hermes-native', 'claude-code']);
  assert.equal(s.harnesses.on_unavailable, 'next');
  mod.applySettings(null);
});
