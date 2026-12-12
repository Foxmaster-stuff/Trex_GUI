// Light or dark look. Loaded in <head> on every page, before the page is drawn, so it never flashes white.
// Follows the computer's setting until a 🌙/☀️ button ([data-theme-btn]) is pressed; that choice is remembered in this
// browser and shared by every page and tab. Printing is always light (theme.css only applies on screen).
(function () {
  'use strict';
  var KEY = 'trex-theme', sys = window.matchMedia ? window.matchMedia('(prefers-color-scheme: dark)') : null;
  function stored() { try { var v = localStorage.getItem(KEY); return v === 'dark' || v === 'light' ? v : ''; } catch (e) { return ''; } }
  function now() { return stored() || (sys && sys.matches ? 'dark' : 'light'); }
  function label(b) {
    var dark = now() === 'dark';
    b.textContent = dark ? '☀️' : '🌙';
    b.title = (dark ? 'Switch to the light look' : 'Switch to the dark look') + (stored() ? '' : ' (now following your computer\'s setting)');
    b.setAttribute('aria-label', b.title);
  }
  function apply() {
    var t = now();
    if (document.documentElement.getAttribute('data-theme') === t) { document.querySelectorAll('[data-theme-btn]').forEach(label); return; }
    document.documentElement.setAttribute('data-theme', t);
    document.querySelectorAll('[data-theme-btn]').forEach(label);
    document.dispatchEvent(new Event('themechange'));
  }
  function set(t) {
    try { if (t === 'dark' || t === 'light') localStorage.setItem(KEY, t); else localStorage.removeItem(KEY); } catch (e) { /* private window */ }
    apply();
  }
  window.trexTheme = {now: now, set: set, toggle: function () { set(now() === 'dark' ? 'light' : 'dark'); }};
  document.documentElement.setAttribute('data-theme', now());
  if (sys && sys.addEventListener) sys.addEventListener('change', apply);
  window.addEventListener('storage', function (e) { if (e.key === KEY) apply(); });
  document.addEventListener('DOMContentLoaded', function () {
    document.querySelectorAll('[data-theme-btn]').forEach(function (b) {
      label(b);
      b.addEventListener('click', function (e) { e.preventDefault(); window.trexTheme.toggle(); });
    });
  });
})();
