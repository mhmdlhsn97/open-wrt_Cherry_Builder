/* Kconfig web editor backed by /api/kconfig/tree (KconfigLib engine). */
(function () {
    'use strict';

    const state = {
        repoUrl: '',
        branch: '',
        nodes: [],
        stats: null,
        changes: {},
        expanded: {},
        selected: null,
        includeHidden: false,
        query: '',
        loading: false,
        byName: new Map(),
    };

    const $ = (id) => document.getElementById(id);

    function escapeHtml(value) {
        return String(value === undefined || value === null ? '' : value)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    }

    function currentDraft() {
        try {
            return window.readBuildDraft ? window.readBuildDraft() : null;
        } catch (error) {
            return null;
        }
    }

    function showAlert(message, kind) {
        const box = $('editorAlert');
        if (!box) return;
        if (!message) {
            box.className = 'alert d-none';
            box.textContent = '';
            return;
        }
        box.className = 'alert alert-' + (kind || 'info');
        box.innerHTML = message;
    }

    function renderBadges() {
        const stats = state.stats || {};
        const badges = [
            ['text-bg-secondary', `${stats.visible_symbols ?? '?'} visible`],
            ['text-bg-dark', `${stats.symbols ?? '?'} symbols`],
            ['text-bg-light border', `${stats.config_symbols ?? '?'} in .config`],
            ['text-bg-light border', `KconfigLib ${stats.kconfiglib || ''}`],
        ];
        if (stats.parse_seconds) badges.push(['text-bg-light border', `parse ${stats.parse_seconds}s`]);
        if (stats.dependency_cycles) badges.push(['text-bg-warning', `${stats.dependency_cycles} dependency cycles`]);
        if (stats.config_exists === false) badges.push(['text-bg-warning', 'no .config yet']);
        $('editorBadges').innerHTML = badges
            .map(([cls, text]) => `<span class="badge ${cls}">${escapeHtml(text)}</span>`)
            .join(' ');
    }

    function updateDirty() {
        const count = Object.keys(state.changes).length;
        const badge = $('editorDirty');
        badge.textContent = count ? `${count} unsaved change${count === 1 ? '' : 's'}` : 'No changes';
        badge.className = 'badge align-self-center ' + (count ? 'text-bg-warning' : 'text-bg-secondary');
        $('editorSave').disabled = count === 0;
    }

    async function load() {
        if (state.loading) return;
        state.loading = true;
        const tree = $('editorTree');
        tree.innerHTML = '<div class="empty-state"><i class="fas fa-spinner fa-spin fa-2x mb-2"></i>'
            + '<div>Loading Kconfig tree&hellip;</div></div>';
        try {
            const params = new URLSearchParams({ repo_url: state.repoUrl, branch: state.branch });
            if (state.query) {
                params.set('q', state.query);
                if (state.includeHidden) params.set('mode', 'all');
            }
            const response = await fetch('/api/kconfig/tree?' + params.toString());
            const data = await response.json();
            if (!response.ok) throw new Error(data.error || 'Failed to load the Kconfig tree');
            state.nodes = data.nodes || [];
            state.stats = data.stats || {};
            state.expanded = {};
            renderBadges();
            if (state.stats.warnings && state.stats.warnings.length) {
                showAlert('<i class="fas fa-triangle-exclamation me-1"></i>'
                    + escapeHtml(state.stats.warnings.join(' · ')), 'warning');
            } else if (state.query) {
                showAlert(`${state.nodes.length} matching entries.`, 'info');
            } else {
                showAlert('');
            }
            render();
        } catch (error) {
            state.nodes = [];
            tree.innerHTML = `<div class="empty-state text-danger">${escapeHtml(error.message)}</div>`;
            showAlert(escapeHtml(error.message), 'danger');
        } finally {
            state.loading = false;
        }
    }

    function bindControls() {
        let timer = null;
        $('editorSearch').addEventListener('input', (event) => {
            const value = event.target.value.trim();
            clearTimeout(timer);
            timer = setTimeout(() => {
                state.query = value.length >= 2 ? value : '';
                load();
            }, 300);
        });
        $('editorShowHidden').addEventListener('change', (event) => {
            state.includeHidden = event.target.checked;
            if (state.query) load();
            else showAlert('Type a search (2+ characters) to include hidden symbols.', 'info');
        });
    }

    async function init() {
        const draft = currentDraft();
        if (!draft || !draft.repo_url || !draft.branch) {
            $('editorSource').innerHTML = 'No repository/branch selected in the Builder.';
            $('editorTree').innerHTML = '<div class="empty-state">'
                + '<i class="fas fa-exclamation-triangle fa-2x mb-2 text-warning"></i>'
                + '<div>Choose a repository and branch in the Builder first.</div>'
                + '<a class="btn btn-sm btn-primary mt-3" href="/"><i class="fas fa-hammer me-1"></i>Open Builder</a></div>';
            return;
        }
        state.repoUrl = draft.repo_url;
        state.branch = draft.branch;
        $('editorSource').innerHTML = `<code>${escapeHtml(draft.repo_url)}</code> · branch `
            + `<code>${escapeHtml(draft.branch)}</code>`
            + (draft.target ? ` · target <code>${escapeHtml(draft.target)}</code>` : '');
        bindControls();
        updateDirty();
        await load();
    }

    function escapeJs(value) {
        return String(value === undefined || value === null ? '' : value)
            .replace(/\\/g, '\\\\')
            .replace(/'/g, "\\'")
            .replace(/"/g, '&quot;')
            .replace(/</g, '\\x3c');
    }

    function buildTree(nodes) {
        const roots = [];
        const stack = [];
        nodes.forEach((node, index) => {
            const item = { node, index, children: [] };
            while (stack.length && stack[stack.length - 1].node.depth >= node.depth) stack.pop();
            if (stack.length) stack[stack.length - 1].children.push(item);
            else roots.push(item);
            stack.push(item);
        });
        return roots;
    }

    function symbolWidget(node, value) {
        const name = escapeJs(node.name);
        const isChoiceMember = Boolean(node.choice);
        if (isChoiceMember) {
            return `<input type="radio" class="form-check-input" name="choice_${escapeJs(node.choice)}"`
                + `${value === 'y' ? ' checked' : ''} `
                + `onchange="kconfigEditor.setValue('${name}','y')" onclick="event.stopPropagation()">`;
        }
        if (node.sym_type === 'bool' || node.sym_type === 'tristate') {
            const allowed = Array.isArray(node.assignable) ? node.assignable : [];
            if (node.sym_type === 'tristate' && allowed.includes(1)) {
                const labels = { 0: 'n', 1: 'm', 2: 'y' };
                const options = (allowed.length ? allowed : [0, 1, 2])
                    .map((item) => labels[item] || 'n')
                    .map((text) => `<option value="${text}"${value === text ? ' selected' : ''}>${text}</option>`)
                    .join('');
                return `<select class="form-select form-select-sm kconfig-value-select"`
                    + ` onchange="kconfigEditor.setValue('${name}', this.value)"`
                    + ` onclick="event.stopPropagation()">${options}</select>`;
            }
            return `<input type="checkbox" class="form-check-input"${value === 'y' ? ' checked' : ''}`
                + ` onchange="kconfigEditor.setValue('${name}', this.checked ? 'y' : 'n')"`
                + ` onclick="event.stopPropagation()">`;
        }
        return `<input type="text" class="form-control form-control-sm kconfig-value-input"`
            + ` value="${escapeHtml(value)}"`
            + ` onchange="kconfigEditor.setValue('${name}', this.value)"`
            + ` onclick="event.stopPropagation()">`;
    }

    function renderItem(item) {
        const node = item.node;
        const index = item.index;

        if (node.type === 'comment') {
            return `<div class="kconfig-comment mb-1"><i class="fas fa-comment me-2 text-muted"></i>`
                + `<span class="text-muted">${escapeHtml(node.text)}</span></div>`;
        }

        if (node.type === 'menu' || node.type === 'choice') {
            const defaultExpanded = state.query ? true : node.depth === 0;
            const expanded = state.expanded[index] !== undefined
                ? state.expanded[index] : defaultExpanded;
            const children = item.children.map(renderItem).join('');
            const icon = node.type === 'choice' ? 'fa-radio' : 'fa-folder';
            return `<div class="kconfig-menu">`
                + `<div class="kconfig-menu-header" role="button" tabindex="0"`
                + ` onclick="kconfigEditor.toggle(${index})">`
                + `<i class="fas ${expanded ? 'fa-chevron-down' : 'fa-chevron-right'} me-2"></i>`
                + `<i class="fas ${icon} me-2"></i>`
                + `<span>${escapeHtml(node.prompt || node.name || 'Menu')}</span>`
                + (node.type === 'choice' ? '<span class="badge text-bg-light ms-2">choice</span>' : '')
                + `</div>`
                + `<div class="kconfig-menu-body${expanded ? '' : ' d-none'}">${children}</div>`
                + `</div>`;
        }

        const value = state.changes[node.name] !== undefined ? state.changes[node.name] : node.value;
        const active = value === 'y' || value === 'm';
        const badgeClass = value === 'y' ? 'text-bg-success' : value === 'm' ? 'text-bg-info' : 'text-bg-secondary';
        return `<div class="kconfig-symbol-item${active ? ' kconfig-selected' : ''}${node.visible ? '' : ' kconfig-disabled'}"`
            + ` data-index="${index}" onclick="kconfigEditor.select(${index})">`
            + `<div class="d-flex align-items-center gap-2 w-100">`
            + `<div class="kconfig-checkbox-wrapper">${symbolWidget(node, value)}</div>`
            + `<div class="kconfig-symbol-name flex-grow-1">`
            + `<strong>${escapeHtml(node.name)}</strong>`
            + (node.prompt ? `<span class="kconfig-prompt"> — ${escapeHtml(node.prompt)}</span>` : '')
            + (node.choice ? '<span class="badge text-bg-light ms-1">choice</span>' : '')
            + `</div>`
            + `<span class="kconfig-value-badge badge ${badgeClass}">${escapeHtml(value || 'n')}</span>`
            + `</div></div>`;
    }

    function render() {
        const tree = $('editorTree');
        if (!state.nodes.length) {
            tree.innerHTML = '<div class="empty-state text-muted">No symbols match.</div>';
        } else {
            tree.innerHTML = buildTree(state.nodes).map(renderItem).join('');
        }
        state.byName = new Map();
        state.nodes.forEach((node, index) => {
            if (node.type === 'symbol' && node.name) state.byName.set(node.name, index);
        });
        const stats = state.stats || {};
        $('editorStats').textContent = `${state.nodes.length} entries · `
            + `${stats.visible_symbols ?? 0} visible symbols · ${stats.symbols ?? 0} total symbols`
            + (state.query ? ` · filter "${state.query}"` : '');
    }

    function toggle(index) {
        const node = state.nodes[index];
        if (!node || (node.type !== 'menu' && node.type !== 'choice')) return;
        const expanded = state.expanded[index] !== false;
        state.expanded[index] = !expanded;
        render();
    }

    function select(index) {
        const node = state.nodes[index];
        if (!node) return;
        state.selected = index;
        document.querySelectorAll('#editorTree .kconfig-row-selected')
            .forEach((row) => row.classList.remove('kconfig-row-selected'));
        const row = document.querySelector(`#editorTree [data-index="${index}"]`);
        if (row) row.classList.add('kconfig-row-selected');
        showHelp(node);
    }

    function showHelp(node) {
        const rows = [
            ['Name', `<code>${escapeHtml(node.name)}</code>`],
            ['Type', escapeHtml(node.sym_type || node.type)],
            ['Value', `<strong>${escapeHtml(node.value || 'n')}</strong>`],
            ['Prompt', escapeHtml(node.prompt || '—')],
        ];
        if (node.choice) rows.push(['Choice group', `<code>${escapeHtml(node.choice)}</code>`]);
        if (node.range && node.range.length) {
            rows.push(['Range', `${escapeHtml(node.range[0][0])} … ${escapeHtml(node.range[0][1])}`]);
        }
        if (node.default && node.default.length) {
            rows.push(['Default', `<code>${escapeHtml(node.default.join(' | '))}</code>`]);
        }
        if (node.depends_on) rows.push(['Depends on', `<code>${escapeHtml(node.depends_on)}</code>`]);
        const help = node.help
            ? `<pre class="kconfig-help-text">${escapeHtml(node.help)}</pre>`
            : '<p class="text-muted small mb-0">No help text.</p>';
        $('editorHelp').innerHTML = '<dl class="row small mb-2">'
            + rows.map(([label, value]) => `<dt class="col-5 text-muted fw-normal">${label}</dt>`
                + `<dd class="col-7 mb-1 text-break">${value}</dd>`).join('')
            + '</dl>' + help;
    }

    async function save() {
        const count = Object.keys(state.changes).length;
        if (!count) return;
        const button = $('editorSave');
        button.disabled = true;
        try {
            const response = await fetch('/api/kconfig/save', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    repo_url: state.repoUrl,
                    branch: state.branch,
                    selections: state.changes,
                }),
            });
            const data = await response.json();
            if (!response.ok) throw new Error(data.error || 'Save failed');
            state.changes = {};
            updateDirty();
            await load();
            showAlert(`<i class="fas fa-circle-check me-1"></i>Saved ${data.saved_count} value(s) to `
                + `<code>${escapeHtml(data.config_path)}</code>. The previous file is kept as `
                + `<code>.config.old</code>.`, 'success');
        } catch (error) {
            showAlert(escapeHtml(error.message), 'danger');
            button.disabled = false;
        }
    }

    window.kconfigEditor = {
        toggle: toggle,
        select: select,
        setValue: function (name, value) {
            const index = state.byName ? state.byName.get(name) : undefined;
            state.changes[name] = value;
            if (index !== undefined) {
                const node = state.nodes[index];
                if (node) node.value = value;
                const row = document.querySelector(`#editorTree [data-index="${index}"]`);
                if (row) {
                    row.classList.toggle('kconfig-selected', value === 'y' || value === 'm');
                    const badge = row.querySelector('.kconfig-value-badge');
                    if (badge) {
                        badge.textContent = value || 'n';
                        badge.className = 'kconfig-value-badge badge '
                            + (value === 'y' ? 'text-bg-success'
                                : value === 'm' ? 'text-bg-info' : 'text-bg-secondary');
                    }
                }
            }
            updateDirty();
        },
        reload: function () { return load(); },
        expandAll: function (expanded) {
            state.expanded = {};
            state.nodes.forEach((node, index) => {
                if (node.type === 'menu' || node.type === 'choice') {
                    state.expanded[index] = Boolean(expanded);
                }
            });
            render();
        },
        save: save,
    };

    document.addEventListener('DOMContentLoaded', init);
})();

