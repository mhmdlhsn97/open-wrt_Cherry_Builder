/* Theme controller shared by every page: named themes + system preference.
   The theme is stored in localStorage under "owb-theme"; data-owb-theme picks
   the palette and data-bs-theme tells Bootstrap which component mode to use. */
(function () {
    'use strict';

    var KEY = 'owb-theme';
    var LEGACY_KEYS = ['owb_term_theme', 'openwrt-builder-menuconfig-theme'];
    var THEMES = {
        system: { label: 'System', icon: 'fa-circle-half-stroke', mode: null },
        light: { label: 'Light', icon: 'fa-sun', mode: 'light' },
        dark: { label: 'Dark', icon: 'fa-moon', mode: 'dark' },
        sepia: { label: 'Sepia', icon: 'fa-leaf', mode: 'light' },
        midnight: { label: 'Midnight', icon: 'fa-star', mode: 'dark' },
    };
    var root = document.documentElement;

    function systemPrefersDark() {
        try { return window.matchMedia('(prefers-color-scheme: dark)').matches; }
        catch (error) { return false; }
    }

    function normalize(name) {
        return Object.prototype.hasOwnProperty.call(THEMES, name) ? name : null;
    }

    function storedTheme() {
        try {
            var value = normalize(localStorage.getItem(KEY));
            if (value) return value;
            for (var i = 0; i < LEGACY_KEYS.length; i += 1) {
                var legacy = normalize(localStorage.getItem(LEGACY_KEYS[i]));
                if (legacy === 'dark' || legacy === 'light') {
                    localStorage.setItem(KEY, legacy);
                    return legacy;
                }
            }
        } catch (error) { /* storage unavailable */ }
        return null;
    }

    function getTheme() {
        return normalize(root.getAttribute('data-owb-theme')) || 'system';
    }

    function getMode() {
        return root.getAttribute('data-bs-theme') === 'dark' ? 'dark' : 'light';
    }

    function resolvedMode(theme) {
        var definition = THEMES[theme] || THEMES.system;
        return definition.mode || (systemPrefersDark() ? 'dark' : 'light');
    }

    function syncPicker(theme) {
        var current = theme || getTheme();
        var definition = THEMES[current] || THEMES.system;
        var label = document.querySelector('.theme-picker .theme-label');
        if (label) label.textContent = definition.label;
        var icon = document.querySelector('.theme-picker .theme-icon');
        if (icon) icon.className = 'fas ' + definition.icon + ' me-1 theme-icon';

        var buttons = document.querySelectorAll('[data-theme-option]');
        for (var i = 0; i < buttons.length; i += 1) {
            var button = buttons[i];
            var active = button.getAttribute('data-theme-option') === current;
            button.classList.toggle('active', active);
            button.setAttribute('aria-checked', active ? 'true' : 'false');
            var check = button.querySelector('.theme-check');
            if (check) check.classList.toggle('invisible', !active);
        }
    }

    function apply(theme, persist) {
        var name = normalize(theme) || 'system';
        var mode = resolvedMode(name);
        root.setAttribute('data-owb-theme', name);
        root.setAttribute('data-bs-theme', mode);
        if (persist !== false) {
            try { localStorage.setItem(KEY, name); } catch (error) { /* ignore */ }
        }
        syncPicker(name);
        document.dispatchEvent(new CustomEvent('owb:themechange', {
            detail: { theme: name, mode: mode },
        }));
        return name;
    }

    function toggle() {
        return apply(getMode() === 'dark' ? 'light' : 'dark');
    }

    function init() {
        apply(storedTheme() || 'system', false);
        if (window.matchMedia) {
            try {
                var media = window.matchMedia('(prefers-color-scheme: dark)');
                var onChange = function () {
                    if (getTheme() === 'system') apply('system', false);
                };
                if (media.addEventListener) media.addEventListener('change', onChange);
                else if (media.addListener) media.addListener(onChange);
            } catch (error) { /* ignore */ }
        }
    }

    window.owbTheme = {
        themes: THEMES,
        key: KEY,
        get: getTheme,
        getMode: getMode,
        set: apply,
        apply: apply,
        toggle: toggle,
        init: init,
    };

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
})();
