if (typeof window.readBuildDraft !== 'function') {
    const draftStorageKey = 'openwrt-builder-draft-v1';
    window.readBuildDraft = function () {
        try {
            const value = sessionStorage.getItem(draftStorageKey);
            if (!value) return null;
            const draft = JSON.parse(value);
            return draft && typeof draft === 'object' && !Array.isArray(draft) ? draft : null;
        } catch (error) {
            console.error('Failed to read saved build draft:', error);
            return null;
        }
    };
    window.writeBuildDraft = function (draft) {
        try {
            sessionStorage.setItem(draftStorageKey, JSON.stringify(draft));
            return true;
        } catch (error) {
            console.error('Failed to save build draft:', error);
            return false;
        }
    };
    window.mergeBuildDraft = function (updates) {
        return window.writeBuildDraft({
            ...(window.readBuildDraft() || {}),
            ...updates,
            updated_at: new Date().toISOString(),
        });
    };
}

// --- State ---
let targetsData = []; // [{name, subtargets: []}]
let subtargetsMap = {}; // target -> [subtargets]
let symbols = []; // flattened node list from API
let symbolMap = {}; // name -> symbol object
let selectedValues = {}; // name -> value (y/n/m/string)
let treeExpanded = {}; // nodeId -> bool
let selectedSymbolName = null; // currently selected symbol for help
let currentTarget = '';
let currentSubtarget = '';
let searchQuery = '';

// --- DOM elements ---
const elTarget = document.getElementById('menuTarget');
const elSubtarget = document.getElementById('menuSubtarget');
const elSearch = document.getElementById('kconfigSearch');
const elTree = document.getElementById('kconfigTree');
const elStats = document.getElementById('kconfigStats');
const elHelp = document.getElementById('kconfigHelp');
const elHelpContent = document.getElementById('kconfigHelpContent');
const elLoading = document.getElementById('kconfigLoading');
const elStatus = document.getElementById('kconfigStatus');

let draftAtLoad = null;
try {
    draftAtLoad = window.readBuildDraft();
} catch (e) {}

// --- Init ---
async function init() {
    setStatus('Loading targets...');
    await loadTargets();
    await loadSymbols();
    setStatus('Ready');
}

function setStatus(msg) {
    elStatus.textContent = msg;
}

// --- Targets ---
async function loadTargets() {
    const repoUrl = draftAtLoad?.repo_url || '';
    const branch = draftAtLoad?.branch || '';
    if (!repoUrl || !branch) {
        elTarget.innerHTML = '<option value="">Open Menuconfig from the builder after selecting a repository and branch</option>';
        elSubtarget.disabled = true;
        return;
    }

    try {
        const params = new URLSearchParams({ repo_url: repoUrl, branch: branch });
        const res = await fetch(`/api/kconfig/targets?${params}`);
        const data = await res.json();
        if (!res.ok) throw new Error(data.error || 'Failed to load targets');

        targetsData = data.targets || [];
        subtargetsMap = {};
        targetsData.forEach(t => { subtargetsMap[t.name] = t.subtargets || []; });

        elTarget.innerHTML = '<option value="">Select target...</option>';
        targetsData.forEach(t => {
            elTarget.innerHTML += `<option value="${escapeAttr(t.name)}">${escapeHtml(t.name)}</option>`;
        });

        if (draftAtLoad?.target && targetsData.find(t => t.name === draftAtLoad.target)) {
            elTarget.value = draftAtLoad.target;
            currentTarget = draftAtLoad.target;
        }

        updateSubtargetSelect();
    } catch (err) {
        console.error('Failed to load targets:', err);
        elTarget.innerHTML = `<option value="">ERROR: ${escapeHtml(err.message)}</option>`;
    }
}

function updateSubtargetSelect() {
    const target = elTarget.value;
    currentTarget = target;
    elSubtarget.disabled = !target;
    elSubtarget.innerHTML = '<option value="">All subtargets</option>';

    if (target) {
        (subtargetsMap[target] || []).forEach(st => {
            elSubtarget.innerHTML += `<option value="${escapeAttr(st)}">${escapeHtml(st)}</option>`;
        });
        if (draftAtLoad?.target === target && draftAtLoad?.subtarget) {
            elSubtarget.value = draftAtLoad.subtarget;
            currentSubtarget = draftAtLoad.subtarget;
        } else {
            elSubtarget.value = '';
            currentSubtarget = '';
        }
    } else {
        elSubtarget.value = '';
        currentSubtarget = '';
    }
}

// --- Symbols ---
async function loadSymbols() {
    const repoUrl = draftAtLoad?.repo_url || '';
    const branch = draftAtLoad?.branch || '';
    if (!repoUrl || !branch) {
        elTree.innerHTML = '<div class="empty-state text-danger">Open Menuconfig from the builder after selecting a repository and branch.</div>';
        return;
    }

    const target = elTarget.value || '';
    const subtarget = elSubtarget.value || '';

    try {
        setStatus('Loading Kconfig symbols...');
        const params = new URLSearchParams({ repo_url: repoUrl, branch: branch });
        if (target) params.set('target', target);
        if (subtarget) params.set('subtarget', subtarget);

        const res = await fetch(`/api/kconfig/symbols?${params}`);
        const data = await res.json();
        if (!res.ok) throw new Error(data.error || 'Failed to load symbols');

        symbols = data.symbols || [];
        buildSymbolMap();
        loadExistingConfig();
        renderTree();
        setStatus(`Loaded ${symbols.length} symbols`);
    } catch (err) {
        console.error('Failed to load symbols:', err);
        elTree.innerHTML = `<div class="empty-state text-danger">ERROR: ${escapeHtml(err.message)}</div>`;
        setStatus('Error loading symbols');
    }
}

function buildSymbolMap() {
    symbolMap = {};
    selectedValues = {};
    symbols.forEach(node => {
        if (node.type === 'symbol') {
            symbolMap[node.name] = node;
            // Initialize from draft or default
            if (draftAtLoad?.kconfig && draftAtLoad.kconfig[node.name] !== undefined) {
                selectedValues[node.name] = draftAtLoad.kconfig[node.name];
            } else if (node.default && node.default.length > 0) {
                selectedValues[node.name] = node.default[0];
            } else if (node.sym_type === 'bool') {
                selectedValues[node.name] = 'n';
            }
        }
    });
}

function loadExistingConfig() {
    const repoUrl = draftAtLoad?.repo_url || '';
    const branch = draftAtLoad?.branch || '';
    const target = elTarget.value || '';

    fetch(`/api/kconfig/config?repo_url=${encodeURIComponent(repoUrl)}&branch=${encodeURIComponent(branch)}` + (target ? `&target=${encodeURIComponent(target)}` : ''))
        .then(res => res.json())
        .then(data => {
            const config = data.config || {};
            Object.keys(config).forEach(name => {
                if (symbolMap[name]) {
                    selectedValues[name] = config[name];
                }
            });
            renderTree();
        })
        .catch(err => {
            // Config file may not exist yet - that's OK
            console.log('No existing .config found:', err.message);
        });
}

// --- Tree rendering ---
function renderTree() {
    const q = elSearch.value.toLowerCase().trim();
    searchQuery = q;

    // Build filtered tree structure
    const rootNodes = [];
    let visibleCount = 0;
    let selectedCount = 0;

    // Group nodes by depth, building a tree
    const depthMap = {};
    symbols.forEach((node, idx) => {
        if (!node.visible && !q) return;
        if (q && !matchesSearch(node, q)) return;

        const nodeId = 'node_' + idx;
        node._id = nodeId;
        node._depth = node.depth;

        // Check if matches search or has a parent that matches
        const matches = q ? matchesSearch(node, q) : true;
        if (matches) visibleCount++;
        if (node.type === 'symbol' && isSymbolSelected(node.name)) selectedCount++;

        depthMap[nodeId] = node;
    });

    // Build parent-child relationships
    const childrenMap = {};
    let lastStack = []; // stack of [nodeId, depth]

    symbols.forEach((node, idx) => {
        if (!node.visible && !q) return;
        if (q && !matchesSearch(node, q)) return;

        const nodeId = 'node_' + idx;
        const depth = node.depth;

        // Pop stack until we find a parent at depth-1
        while (lastStack.length > 0 && lastStack[lastStack.length - 1][1] >= depth) {
            lastStack.pop();
        }

        if (lastStack.length > 0) {
            const parentId = lastStack[lastStack.length - 1][0];
            if (!childrenMap[parentId]) childrenMap[parentId] = [];
            childrenMap[parentId].push(nodeId);
        } else {
            rootNodes.push(nodeId);
        }

        lastStack.push([nodeId, depth]);
    });

    // Render
    let html = '';
    rootNodes.forEach(nodeId => {
        html += renderNode(nodeId, childrenMap, 0);
    });

    elTree.innerHTML = html || '<div class="empty-state">No symbols match your search.</div>';
    elStats.textContent = `${visibleCount} symbol(s) visible (${selectedCount} selected)`;
}

function renderNode(nodeId, childrenMap, renderDepth) {
    const node = symbols.find(s => s._id === nodeId);
    if (!node) return '';

    const isExpanded = treeExpanded[nodeId] === true; // default collapsed (CLI-like)
    const hasChildren = childrenMap[nodeId] && childrenMap[nodeId].length > 0;
    const isSel = isSymbolSelected(node.name);
    const isDisabled = !node.visible;

    // Depth-based indentation (CLI-like tree)
    const indent = renderDepth > 0
        ? `<span class="depth-indent" style="width:${renderDepth * 1.15}rem;"></span>`
        : '';

    let html = '';

    if (node.type === 'menu') {
        const toggleIcon = isExpanded ? 'fas fa-chevron-down' : 'fas fa-chevron-right';
        html += `
        <div class="kconfig-menu">
            <div class="kconfig-menu-header ${isDisabled ? 'kconfig-disabled' : ''}" onclick="toggleMenu('${escapeAttr(nodeId)}')" role="button" tabindex="0">
                ${indent}<i class="${toggleIcon} me-2"></i>
                <i class="fas fa-folder me-2"></i>
                <span class="kconfig-menu-name">${escapeHtml(node.name)}</span>
            </div>
            <div class="kconfig-menu-body ${isExpanded ? '' : 'd-none'}" id="body_${escapeAttr(nodeId)}">
        `;
        (childrenMap[nodeId] || []).forEach(childId => {
            html += renderNode(childId, childrenMap, renderDepth + 1);
        });
        html += `</div></div>`;
    } else if (node.type === 'comment') {
        html += `
        <div class="kconfig-comment mb-1">
            ${indent}<i class="fas fa-comment me-2 text-muted"></i>
            <span class="text-muted">${escapeHtml(node.text)}</span>
        </div>`;
    } else if (node.type === 'symbol') {
        const inputHtml = renderSymbolInput(node);
        const checkIcon = isSel ? 'fas fa-check-circle text-primary' : 'far fa-circle text-muted';
        html += `
        <div class="kconfig-symbol-item ${isSel ? 'kconfig-selected' : ''} ${isDisabled ? 'kconfig-disabled' : ''}"
             onclick="toggleSymbol('${escapeAttr(node.name)}', event)"
             title="${escapeHtml(node.help || '')}">
            ${indent}<div class="d-flex align-items-start gap-2">
                <div class="kconfig-checkbox-wrapper">
                    ${inputHtml}
                </div>
                <div class="kconfig-symbol-name flex-grow-1">
                    <strong>${escapeHtml(node.name)}</strong>
                    ${node.prompt ? `<span class="kconfig-prompt"> — ${escapeHtml(node.prompt)}</span>` : ''}
                </div>
                <i class="${checkIcon} kconfig-check-icon"></i>
            </div>
        </div>`;
    } else if (node.type === 'choice') {
        html += `
        <div class="kconfig-choice">
            <div class="kconfig-menu-header" onclick="toggleMenu('${escapeAttr(nodeId)}')" role="button" tabindex="0">
                ${indent}<i class="${isExpanded ? 'fas fa-chevron-down' : 'fas fa-chevron-right'} me-2"></i>
                <i class="fas fa-radio me-2"></i>
                <span>${escapeHtml(node.name || 'Choice')}</span>
            </div>
            <div class="kconfig-menu-body ${isExpanded ? '' : 'd-none'}" id="body_${escapeAttr(nodeId)}">
        `;
        (childrenMap[nodeId] || []).forEach(childId => {
            html += renderNode(childId, childrenMap, renderDepth + 1);
        });
        html += `</div></div>`;
    }

    return html;
}

function renderSymbolInput(node) {
    if (node.sym_type === 'bool') {
        const checked = isSymbolSelected(node.name) ? 'checked' : '';
        const disabled = !node.visible ? 'disabled' : '';
        return `<input type="checkbox" class="kconfig-checkbox" ${checked} ${disabled} onclick="event.stopPropagation(); toggleSymbol('${escapeAttr(node.name)}', event)">`;
    } else if (node.sym_type === 'string' || node.sym_type === 'int' || node.sym_type === 'hex') {
        const val = selectedValues[node.name] || '';
        const disabled = !node.visible ? 'disabled' : '';
        return `<input type="text" class="kconfig-text-input form-control form-control-sm" value="${escapeAttr(val)}" ${disabled} onchange="setSymbolValue('${escapeAttr(node.name)}', this.value)">`;
    }
    return `<input type="checkbox" disabled>`;
}

function matchesSearch(node, q) {
    if (!q) return true;
    const text = (node.name || '') + ' ' + (node.prompt || '') + ' ' + (node.help || '') + ' ' + (node.text || '');
    return text.toLowerCase().includes(q);
}

function filterTree() {
    renderTree();
}

function toggleMenu(nodeId) {
    treeExpanded[nodeId] = !treeExpanded[nodeId];
    renderTree();
}

function expandAll() {
    symbols.forEach(s => { if (s._id) treeExpanded[s._id] = true; });
    renderTree();
}

function collapseAll() {
    symbols.forEach(s => { if (s._id) treeExpanded[s._id] = false; });
    renderTree();
}

// --- Symbol selection ---
function isSymbolSelected(name) {
    const val = selectedValues[name];
    if (val === undefined || val === null) return false;
    return val === 'y' || val === true || val === 1;
}

function getSymbolValue(name) {
    return selectedValues[name] || 'n';
}

function setSymbolValue(name, value) {
    selectedValues[name] = value;
    persistDraft();
    renderTree();
}

function toggleSymbol(name, event) {
    if (event) event.stopPropagation();
    const node = symbolMap[name];
    if (!node || !node.visible) return;

    const current = getSymbolValue(name);
    if (node.sym_type === 'bool') {
        const newVal = current === 'y' ? 'n' : 'y';
        selectedValues[name] = newVal;

        // Handle select chains
        if (newVal === 'y') {
            applySelects(node);
        }
    } else {
        // For string/int/hex, cycle or prompt
        selectedValues[name] = current === 'y' ? 'n' : 'y';
    }

    persistDraft();
    renderTree();
    showHelp(name);
}

function applySelects(node) {
    (node.select || []).forEach(selName => {
        if (symbolMap[selName] && symbolMap[selName].visible) {
            selectedValues[selName] = 'y';
            applySelects(symbolMap[selName]);
        }
    });
}

function showHelp(name) {
    selectedSymbolName = name;
    const node = symbolMap[name];
    if (!node) {
        elHelp.innerHTML = '<p class="text-muted">Select a symbol to view its help text.</p>';
        elHelpContent.innerHTML = '';
        return;
    }

    elHelp.innerHTML = `
        <div class="kconfig-symbol-help">
            <strong>${escapeHtml(node.name)}</strong>
            ${node.prompt ? `<span class="kconfig-prompt-text"> — ${escapeHtml(node.prompt)}</span>` : ''}
        </div>
    `;

    if (node.help) {
        elHelpContent.innerHTML = `<div class="kconfig-help-text">${escapeHtml(node.help).replace(/\n/g, '<br>')}</div>`;
    } else {
        elHelpContent.innerHTML = '<p class="text-muted">No help available.</p>';
    }
}

// --- Config save/load ---
async function saveConfig() {
    const repoUrl = draftAtLoad?.repo_url || '';
    const branch = draftAtLoad?.branch || '';
    const target = elTarget.value || '';
    const selections = { ...selectedValues };

    if (!repoUrl || !branch) {
        alert('Please select a repository and branch first.');
        return;
    }

    try {
        setStatus('Saving configuration...');
        const res = await fetch('/api/kconfig/save', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ repo_url: repoUrl, branch: branch, target: target, selections: selections }),
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.error || 'Failed to save config');

        // Also persist to draft
        window.mergeBuildDraft({ kconfig: selections });
        window.mergeBuildDraft({ target: target, subtarget: currentSubtarget });

        setStatus(`Saved ${Object.keys(selections).length} selections`);
        alert(`Configuration saved to ${data.config_path}`);
    } catch (err) {
        console.error('Failed to save config:', err);
        setStatus('Save failed');
        alert('ERROR: ' + err.message);
    }
}

async function loadConfig() {
    const repoUrl = draftAtLoad?.repo_url || '';
    const branch = draftAtLoad?.branch || '';
    const target = elTarget.value || '';

    if (!repoUrl || !branch) {
        alert('Please select a repository and branch first.');
        return;
    }

    try {
        setStatus('Loading configuration...');
        const params = new URLSearchParams({ repo_url: repoUrl, branch: branch });
        if (target) params.set('target', target);

        const res = await fetch(`/api/kconfig/config?${params}`);
        const data = await res.json();
        if (!res.ok) throw new Error(data.error || 'Failed to load config');

        const config = data.config || {};
        Object.keys(config).forEach(name => {
            if (symbolMap[name]) {
                selectedValues[name] = config[name];
            }
        });

        renderTree();
        setStatus(`Loaded ${Object.keys(config).length} config values`);
    } catch (err) {
        console.error('Failed to load config:', err);
        setStatus('Load failed');
    }
}

function persistDraft() {
    window.mergeBuildDraft({ kconfig: selectedValues });
    window.mergeBuildDraft({ target: currentTarget, subtarget: currentSubtarget });
}

// --- Navigation ---
async function refreshTargets() {
    setStatus('Refreshing...');
    await loadTargets();
    await loadSymbols();
}

function goToBuilder() {
    persistDraft();
    window.location.href = '/';
}

// --- Utilities ---
function escapeHtml(s) {
    return String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

function escapeAttr(s) {
    return String(s ?? '').replace(/'/g, "\\'").replace(/"/g, '&quot;');
}

// Start
init();
