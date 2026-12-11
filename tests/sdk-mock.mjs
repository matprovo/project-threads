import {createRequire} from 'node:module';
// Resolve React the same way ui.test.mjs does, so the mock and the test share one
// React copy. On a Hermes Desktop checkout, point HERMES_DESKTOP_PACKAGE_JSON at
// apps/desktop/package.json; elsewhere it resolves from the nearest node_modules.
const require = createRequire(process.env.HERMES_DESKTOP_PACKAGE_JSON || import.meta.url);
const React = require('react');
const atom=v=>({v,get(){return this.v},set(x){this.v=x},listen(){return()=>{}}});
export const host={state:{connectionId:atom('local'),profile:atom('default'),busyBySession:atom({})}};
export const ROUTES_AREA='routes',SIDEBAR_NAV_AREA='sidebar.nav';
export const Button=({children,size,variant,...p})=>React.createElement('button',{type:'button',...p},children);
export const Textarea=p=>React.createElement('textarea',p);
export const Codicon=({name,size,spinning,...p})=>React.createElement('i',{...p,'data-icon':name});
export const MessageTextContent=({text})=>React.createElement('div',{'data-md':1},text);
// Model picker surface. The real ModelCatalogMenu is Hermes-owned and store-heavy; here it only
// needs to exist and expose its controller so a test can drive select()/setOptions() directly.
export const ModelMenuCloseContext=React.createContext(()=>{});
export const ModelCatalogMenu=({controller})=>React.createElement('div',{'data-model-menu':1,ref:n=>{if(n)n.__controller=controller;}});
export const surfaceModelSwitchConfirm=async opts=>{const r=await opts.requestConfirmed();return !r?.confirm_required;};
