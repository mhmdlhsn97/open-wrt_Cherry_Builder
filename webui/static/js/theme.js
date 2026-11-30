/* Single theme controller shared by every page.
   Stored in localStorage under "owb-theme"; legacy keys are migrated once. */
(function () {
    'use strict';

    var KEY = 'owb-theme';
    var LEGACY_KEYS = ['owb_term_theme', 'openwrt-builder-menuconfig-theme'];
    var root = document.documentElement;

    function normalize(value) {
        return (value === 'dark' || value === 'light') ? value : null;
    }

    function stored() {
        try {
            var value = normalize(localStorage.getItem(KEY));
            if (value) return value;
            for (var i = 0; i < LEGACY_KEYS.length; i += 1) {
                var legacy = normalize(localStorage.getItem(LEGACY_KEYS[i]));
                if (legacy) {
                    localStorage.setItem(KEY, legacy);
                    return legacy;
                }
            }
        } catch (error) { /* storage unavailable */ }
        return null;
    }

    function systemPrefersDark() {
        try { return window.matchMedia('(prefers-color-scheme: dark)').matches; }
        catch (error) { return false; }
    }

    function get() {
        return root.getAttribute('data-bs-theme') === 'dark' ? 'dark' : 'light';
    }

    function syncButtons() {
        var dark = get() === 'dark';
        var buttons = document.querySelectorAll('[data-theme-toggle]');
        for (var i = 0; i < buttons.length; i += 1) {
            var button = buttons[i];
            button.setAttribute('aria-pressed', dark ? 'true' : 'false');
            button.setAttribute('title', dark ? 'Switch to light theme' : 'Switch to dark theme');
            var icon = button.querySelector('i');
            if (icon) icon.className = dark ? 'fas fa-sun me-1' : 'fas fa-moon me-1';
            var label = button.querySelector('.theme-label');
            if (label) label.textContent = dark ? 'Light' : 'Dark';
        }
    }

    function set(mode, persist) {
        var next = normalize(mode) || 'light';
        root.setAttribute('data-bs-theme', next);
        if (persist !== false) {
            try { localStorage.setItem(KEY, next); } catch (error) { /* ignore */ }
        }
        syncButtons();
        document.dispatchEvent(new CustomEvent('owb:themechange', { detail: { mode: next } }));
        return next;
    }

    function toggle() {
        return set(get() === 'dark' ? 'light' : 'dark');
    }

    function init() {
        var mode = stored() || (systemPrefersDark() ? 'dark' : 'light');
        if (root.getAttribute('data-bs-theme') !== mode) {
            root.setAttribute('data-bs-theme', mode);
        }
        syncButtons();
        document.dispatchEvent(new CustomEvent('owb:themechange', { detail: { mode: mode } }));
    }

    window.owbTheme = { get: get, set: set, toggle: toggle, init: init, key: KEY };

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
})();
