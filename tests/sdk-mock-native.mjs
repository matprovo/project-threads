// Kit UI natif de Hermes Desktop (composants exportés par @hermes/plugin-sdk ≥ v0.23) : doublures DOM
// minimales qui gardent l'API publique (props, rôles ARIA) pour que les tests exercent le chemin
// « natif » du plugin. Le mock de base (sdk-mock.mjs) reste le chemin « build ancienne / replis ».
// Lancer les tests sur les replis : SDK_MOCK=min node --test tests/ui.test.mjs
import {createRequire} from 'node:module';
const require = createRequire(process.env.HERMES_DESKTOP_PACKAGE_JSON || import.meta.url);
const React = require('react');
const h = React.createElement;
export * from './sdk-mock.mjs';
export const cn = (...a) => a.filter(Boolean).join(' ');
export const Input = ({size, prefix, suffix, containerClassName, ...p}) => h('input', {'data-slot': 'input', ...p});
// Radix Checkbox : API checked / onCheckedChange. Doublure en <input type=checkbox> pour garder .checked.
export const Checkbox = ({checked, onCheckedChange, ...p}) => h('input', {type: 'checkbox', 'data-slot': 'checkbox', checked: !!checked, onChange: e => onCheckedChange?.(e.target.checked), ...p});
export const Badge = ({variant, size, ...p}) => h('span', {'data-slot': 'badge', 'data-variant': variant, ...p});
export const StatusDot = ({tone, ...p}) => h('span', {'aria-hidden': 'true', 'data-status-tone': tone, ...p});
export const PanelSectionLabel = ({children}) => h('div', {'data-slot': 'panel-section-label'}, children);
export const PanelEmpty = ({title, description}) => h('div', {'data-slot': 'panel-empty'}, title ? h('p', null, title) : null, description ? h('p', null, description) : null);
export const Separator = () => h('hr', {'data-slot': 'separator'});
export const SearchField = ({onChange, value, placeholder, ...p}) => h('input', {...p, placeholder, value, onChange: e => onChange(e.target.value)});
export const composerSurfaceRing = 'composer-ring';
export const PRIMARY_ICON_BTN = 'primary-icon-btn';
const TabsCtx = React.createContext(null);
export const Tabs = ({value, onValueChange, children, ...p}) => h(TabsCtx.Provider, {value: {value, onValueChange}}, h('div', {'data-slot': 'tabs', ...p}, children));
export const TabsList = ({children, ...p}) => h('div', {role: 'tablist', ...p}, children);
export const TabsTrigger = ({value, children, onClick, ...p}) => {
  const ctx = React.useContext(TabsCtx);
  return h('button', {type: 'button', role: 'tab', 'aria-selected': ctx?.value === value, ...p, onClick: e => { ctx?.onValueChange?.(value); onClick?.(e); }}, children);
};
const DialogCtx = React.createContext(null);
export const Dialog = ({open, onOpenChange, children}) => open ? h(DialogCtx.Provider, {value: onOpenChange}, children) : null;
export const DialogContent = ({children, showCloseButton, fitContent, bodyClassName, ...p}) => {
  const change = React.useContext(DialogCtx);
  React.useEffect(() => { const k = e => { if (e.key === 'Escape') change?.(false); }; document.addEventListener('keydown', k); return () => document.removeEventListener('keydown', k); }, [change]);
  return h('div', {'data-slot': 'dialog-overlay', onMouseDown: e => { if (e.target === e.currentTarget) change?.(false); }},
    h('div', {role: 'dialog', 'aria-modal': 'true', 'data-slot': 'dialog-content', ...p}, children));
};
export const DialogTitle = ({children, ...p}) => h('h2', {'data-slot': 'dialog-title', ...p}, children);
// Settings ▸ Plugins (SDK v0.23.6) : contribution area + rangées de réglages natives.
export const SETTINGS_PLUGINS_AREA = 'settings.plugins';
export const pluginSettingsHref = (plugin, page) => '/settings?tab=plugins' + (plugin ? '&plugin=' + plugin : '') + (page ? '&ppage=' + page : '');
export const Switch = ({checked, onCheckedChange, ...p}) => h('button', {type: 'button', role: 'switch', 'aria-checked': !!checked, 'data-slot': 'switch', ...p, onClick: () => onCheckedChange?.(!checked)});
export const ListRow = ({title, description, action, below}) => h('div', {'data-slot': 'list-row'}, h('div', null, h('span', null, title), description ? h('span', null, description) : null), action, below);
export const ToggleRow = ({label, description, checked, onChange, disabled}) => h(ListRow, {title: label, description, action: h(Switch, {'aria-label': label, checked, disabled, onCheckedChange: onChange})});
export const SegmentedControl = ({options, value, onChange, disabled}) => h('div', {'data-slot': 'segmented'}, options.map(o => h('button', {key: o.id, type: 'button', 'aria-pressed': value === o.id, disabled, onClick: () => onChange(o.id)}, o.label)));
// Select du kit : doublure STRICTE, fidèle à Hermes Desktop 1.0.x où ses items sont des MenuItem qui
// exigent un Menu parent. Rendu hors Menu → même erreur que dans l'app (« `MenuItem` must be used
// within `Menu` »), pour qu'aucun test ne passe avec un composant qui plante la vraie page.
const MenuCtx = React.createContext(false);
export const Menu = ({children}) => h(MenuCtx.Provider, {value: true}, children);
export const MenuItem = ({children, ...p}) => { if (!React.useContext(MenuCtx)) throw new Error('`MenuItem` must be used within `Menu`'); return h('div', {role: 'menuitem', ...p}, children); };
export const SelectValue = () => null;
export const SelectTrigger = ({children}) => h('button', {type: 'button'}, children);
export const SelectItem = props => h(MenuItem, props);
export const SelectContent = ({children}) => h('div', null, children);
export const Select = ({children}) => h('div', null, children);
// Desktop 1.0.x : le ModelCatalogMenu natif rend des MenuItem → il plante hors d'un Menu parent.
// Le DropdownMenu du kit fournit ce parent (Radix : Trigger asChild, Content ouvert seulement).
const DropCtx = React.createContext(null);
export const DropdownMenu = ({open, onOpenChange, children}) => h(DropCtx.Provider, {value: {open: !!open, onOpenChange}}, children);
export const DropdownMenuTrigger = ({asChild, children}) => {
  const d = React.useContext(DropCtx);
  const toggle = () => d?.onOpenChange?.(!d.open);
  return asChild ? React.cloneElement(children, {onClick: toggle, 'aria-expanded': d?.open, 'aria-haspopup': 'menu'}) : h('button', {type: 'button', onClick: toggle}, children);
};
export const DropdownMenuContent = ({children, align, className, ...p}) => {
  const d = React.useContext(DropCtx);
  return d?.open ? h(MenuCtx.Provider, {value: true}, h('div', {role: 'menu', ...p}, children)) : null;
};
export const ModelCatalogMenu = ({controller}) => h('div', {'data-model-menu': 1, ref: n => { if (n) n.__controller = controller; }}, h(MenuItem, null, 'model rows'));
