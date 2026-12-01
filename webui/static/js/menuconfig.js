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

// --- Theme ---
// Theme is handled globally by /static/js/theme.js (window.owbTheme).

// --- State ---
let targetsData = []; // [{name, subtargets: []}]
let subtargetsMap = {}; // target -> [subtargets]
let symbols = []; // flattened node list from API (level 4)
let symbolMap = {}; // name -> symbol object
let selectedValues = {}; // name -> value (y/n/m/string)
let treeExpanded = {}; // nodeId -> bool
let selectedSymbolName = null; // currently selected symbol for help
let searchQuery = '';

// Drill-down state
let level = 1; // 1=target, 2=subtarget, 3=device, 4=packages
let sel = { target: '', subtarget: '', device: '' };

// --- DOM elements ---
const elPanel1 = document.getElementById('panel1');
const elPanel2 = document.getElementById('panel2');
const elPanel3 = document.getElementById('panel3');
const elPanel4 = document.getElementById('panel4');
const elListTargets = document.getElementById('listTargets');
const elListSubtargets = document.getElementById('listSubtargets');
const elListDevices = document.getElementById('listDevices');
const elListPackages = document.getElementById('listPackages');
const elTree = document.getElementById('kconfigTree');
const elStats = document.getElementById('kconfigStats');
const elHelp = document.getElementById('kconfigHelp');
const elHelpContent = document.getElementById('kconfigHelpContent');
const elLoading = document.getElementById('kconfigLoading');
const elStatus = document.getElementById('kconfigStatus');
const elCtxTarget = document.getElementById('ctxTarget');
const elCtxSubtarget = document.getElementById('ctxSubtarget');
const elCtxDevice = document.getElementById('ctxDevice');
const elSearch = document.getElementById('kconfigSearch');
const elBadge = document.getElementById('badgeSelected');

let draftAtLoad = null;
try { draftAtLoad = window.readBuildDraft(); } catch (e) {}

// --- Init ---
async function init() {
    try {
        // Theme is managed by /static/js/theme.js (window.owbTheme).
        setStatus('Loading targets...');
        await loadTargets();
        goToLevel(1);
        setStatus('Ready');
    } catch (err) {
        console.error('Menuconfig init failed:', err);
        setStatus('Init failed');
        const p1 = document.getElementById('listTargets');
        if (p1) p1.innerHTML = `<div class="empty-state text-danger">Init error: ${escapeHtml(err.message)}</div>`;
    }
}

function setStatus(msg) {
    if (elStatus) elStatus.textContent = msg;
}

// --- Theme toggle wired in HTML ---

// --- Level navigation ---
function goToLevel(lvl) {
    level = lvl;
    [elPanel1, elPanel2, elPanel3, elPanel4].forEach((p, i) => {
        p.style.display = (i + 1 === lvl) ? '' : 'none';
    });
    // Update breadcrumb active state
    [1, 2, 3, 4].forEach(n => {
        const c = document.getElementById('crumbLevel' + n);
        const p = document.getElementById('panel' + n);
        if (!c) return;
        c.classList.toggle('active', n === lvl);
        c.classList.toggle('disabled', n > lvl || (n === 1 && false));
        if (n > lvl) {
            c.style.pointerEvents = 'none';
            c.classList.add('text-muted');
        } else {
            c.style.pointerEvents = '';
            c.classList.remove('text-muted');
        }
    });
    if (lvl === 1) renderLevel1();
    else if (lvl === 2) renderLevel2();
    else if (lvl === 3) renderLevel3();
    else if (lvl === 4) renderLevel4();
}

function setContext() {
    if (elCtxTarget) elCtxTarget.value = sel.target || '—';
    if (elCtxSubtarget) elCtxSubtarget.value = sel.subtarget || '—';
    if (elCtxDevice) elCtxDevice.value = sel.device || '—';
    if (elBadge) elBadge.textContent = Object.keys(selectedValues).filter(n => isSymbolSelected(n)).length + ' selected';
    if (elSearch) {
        elSearch.disabled = level !== 4;
        if (level !== 4) elSearch.value = '';
    }
}

// --- Level 1: Targets ---
async function loadTargets() {
    const repoUrl = draftAtLoad?.repo_url || '';
    const branch = draftAtLoad?.branch || '';
    if (!repoUrl || !branch) {
        elListTargets.innerHTML = `
            <div class="empty-state text-muted" style="padding-top:2rem;">
                <i class="fas fa-exclamation-triangle fa-2x mb-2 text-warning"></i>
                <div>No repository or branch selected.</div>
                <div class="small mt-2">Open Menuconfig from the Builder after choosing a repository and branch.</div>
                <button class="btn btn-primary btn-sm mt-3" onclick="goToBuilder()"><i class="fas fa-hammer me-1"></i>Go to Builder</button>
            </div>`;
        setContext();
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
    } catch (err) {
        console.error('Failed to load targets:', err);
        elListTargets.innerHTML = `<div class="empty-state text-danger">ERROR: ${escapeHtml(err.message)}</div>`;
    }
}

function renderLevel1() {
    elListTargets.innerHTML = '';
    if (!targetsData || targetsData.length === 0) {
        elListTargets.innerHTML = '<div class="empty-state text-muted">No targets found.</div>';
        setContext();
        return;
    }
    targetsData.forEach(t => {
        const stCount = (t.subtargets || []).length;
        const item = document.createElement('div');
        item.className = 'level-item clickable';
        item.onclick = () => selectTarget(t.name);
        item.innerHTML = `
            <i class="fas fa-layer-group me-2"></i>
            <span class="flex-grow-1">${escapeHtml(t.name)}</span>
            <span class="badge bg-secondary rounded-pill">${stCount}</span>
            <i class="fas fa-chevron-right float-end opacity-50"></i>
        `;
        elListTargets.appendChild(item);
    });
    setContext();
}

function selectTarget(name) {
    sel.target = name;
    sel.subtarget = '';
    sel.device = '';
    selectedValues = {};
    symbolMap = {};
    symbols = [];
    goToLevel(2);
}

// --- Level 2: Subtargets ---
function renderLevel2() {
    elListSubtargets.innerHTML = '';
    const subtargets = subtargetsMap[sel.target] || [];
    if (subtargets.length === 0) {
        // No subtargets: jump straight to devices for this target
        selectSubtarget('');
        return;
    }
    subtargets.forEach(st => {
        const item = document.createElement('div');
        item.className = 'level-item clickable';
        item.onclick = () => selectSubtarget(st);
        item.innerHTML = `
            <i class="fas fa-sitemap me-2"></i>
            <span class="flex-grow-1">${escapeHtml(st)}</span>
            <i class="fas fa-chevron-right float-end opacity-50"></i>
        `;
        elListSubtargets.appendChild(item);
    });
    // Option "All subtargets"
    const allItem = document.createElement('div');
    allItem.className = 'level-item clickable';
    allItem.onclick = () => selectSubtarget('');
    allItem.innerHTML = `
        <i class="fas fa-layer-group me-2 text-muted"></i>
        <span class="flex-grow-1 text-muted">All subtargets</span>
        <i class="fas fa-chevron-right float-end opacity-50"></i>
    `;
    elListSubtargets.prepend(allItem);
    setContext();
}

async function loadDevices(target, subtarget) {
    const repoUrl = draftAtLoad?.repo_url || '';
    const branch = draftAtLoad?.branch || '';
    if (!repoUrl || !branch || !target) {
        elListDevices.innerHTML = '<div class="empty-state text-danger">Missing repo/branch/target.</div>';
        return;
    }
    try {
        setStatus('Loading devices...');
        const params = new URLSearchParams({ repo_url: repoUrl, branch: branch, target: target });
        if (subtarget) params.set('subtarget', subtarget);
        const res = await fetch(`/api/repos_final/profiles?${params}`);
        const data = await res.json();
        if (!res.ok) throw new Error(data.error || 'Failed to load devices');
        return data.profiles || [];
    } catch (err) {
        console.error('Failed to load devices:', err);
        elListDevices.innerHTML = `<div class="empty-state text-danger">ERROR: ${escapeHtml(err.message)}</div>`;
        return [];
    }
}

function selectSubtarget(st) {
    sel.subtarget = st || '';
    sel.device = '';
    selectedValues = {};
    symbolMap = {};
    symbols = [];
    goToLevel(3);
}

// --- Level 3: Devices ---
async function renderLevel3() {
    elListDevices.innerHTML = '';
    const devices = await loadDevices(sel.target, sel.subtarget);
    if (!devices || devices.length === 0) {
        elListDevices.innerHTML = '<div class="empty-state text-muted">No devices found.</div>';
        setContext();
        return;
    }
    devices.forEach(dev => {
        const item = document.createElement('div');
        item.className = 'level-item clickable';
        item.onclick = () => selectDevice(dev);
        item.innerHTML = `
            <i class="fas fa-microchip me-2"></i>
            <span class="flex-grow-1">${escapeHtml(dev)}</span>
            <i class="fas fa-chevron-right float-end opacity-50"></i>
        `;
        elListDevices.appendChild(item);
    });
    setContext();
}

async function loadPackages(target, subtarget) {
    const repoUrl = draftAtLoad?.repo_url || '';
    const branch = draftAtLoad?.branch || '';
    if (!repoUrl || !branch || !target) {
        elListPackages.innerHTML = '<div class="empty-state text-danger">Missing repo/branch/target.</div>';
        return [];
    }
    try {
        setStatus('Loading packages...');
        const params = new URLSearchParams({ repo_url: repoUrl, branch: branch, target: target });
        if (subtarget) params.set('subtarget', subtarget);
        const res = await fetch(`/api/kconfig/symbols?${params}`);
        const data = await res.json();
        if (!res.ok) throw new Error(data.error || 'Failed to load packages');
        return data.symbols || [];
    } catch (err) {
        console.error('Failed to load packages:', err);
        elListPackages.innerHTML = `<div class="empty-state text-danger">ERROR: ${escapeHtml(err.message)}</div>`;
        return [];
    }
}

function selectDevice(device) {
    sel.device = device;
    goToLevel(4);
}

// --- Level 4: Packages (Kconfig tree) ---
async function renderLevel4() {
    elListPackages.innerHTML = '';
    elListPackages.innerHTML = '<div class="empty-state" style="text-align:center;padding:1rem;"><i class="fas fa-spinner fa-spin fa-2x mb-2"></i><div>Loading packages...</div></div>';
    const syms = await loadPackages(sel.target, sel.subtarget);
    if (!syms || syms.length === 0) {
        elListPackages.innerHTML = '<div class="empty-state text-muted">No packages found.</div>';
        setContext();
        return;
    }
    symbols = syms;
    buildSymbolMap();
    loadExistingConfig();
    renderTree();
    setContext();
}

// --- Symbols / tree (reused CLI-like rendering) ---
function buildSymbolMap() {
    symbolMap = {};
    selectedValues = {};
    symbols.forEach(node => {
        if (node.type === 'symbol') {
            symbolMap[node.name] = node;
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
    const target = sel.target || '';
    if (!repoUrl || !branch) return;
    fetch(`/api/kconfig/config?repo_url=${encodeURIComponent(repoUrl)}&branch=${encodeURIComponent(branch)}` + (target ? `&target=${encodeURIComponent(target)}` : ''))
        .then(res => res.json())
        .then(data => {
            const config = data.config || {};
            Object.keys(config).forEach(name => {
                if (symbolMap[name]) selectedValues[name] = config[name];
            });
            renderTree();
            setContext();
        })
        .catch(() => {});
}

function renderTree() {
    const q = elSearch ? elSearch.value.toLowerCase().trim() : '';
    searchQuery = q;
    const rootNodes = [];
    let visibleCount = 0;
    let selectedCount = 0;
    const depthMap = {};
    symbols.forEach((node, idx) => {
        if (!node.visible && !q) return;
        if (q && !matchesSearch(node, q)) return;
        const nodeId = 'node_' + idx;
        node._id = nodeId;
        node._depth = node.depth;
        const matches = q ? matchesSearch(node, q) : true;
        if (matches) visibleCount++;
        if (node.type === 'symbol' && isSymbolSelected(node.name)) selectedCount++;
        depthMap[nodeId] = node;
    });
    const childrenMap = {};
    let lastStack = [];
    symbols.forEach((node, idx) => {
        if (!node.visible && !q) return;
        if (q && !matchesSearch(node, q)) return;
        const nodeId = 'node_' + idx;
        const depth = node.depth;
        while (lastStack.length > 0 && lastStack[lastStack.length - 1][1] >= depth) lastStack.pop();
        if (lastStack.length > 0) {
            const parentId = lastStack[lastStack.length - 1][0];
            if (!childrenMap[parentId]) childrenMap[parentId] = [];
            childrenMap[parentId].push(nodeId);
        } else {
            rootNodes.push(nodeId);
        }
        lastStack.push([nodeId, depth]);
    });
    let html = '';
    rootNodes.forEach(nodeId => { html += renderNode(nodeId, childrenMap, 0); });
    elTree.innerHTML = html || '<div class="empty-state">No symbols match your search.</div>';
    if (elStats) elStats.textContent = `${visibleCount} symbol(s) visible (${selectedCount} selected)`;
    setContext();
}

function renderNode(nodeId, childrenMap, renderDepth) {
    const node = symbols.find(s => s._id === nodeId);
    if (!node) return '';
    const isExpanded = treeExpanded[nodeId] === true;
    const hasChildren = childrenMap[nodeId] && childrenMap[nodeId].length > 0;
    const isSel = isSymbolSelected(node.name);
    const isDisabled = !node.visible;
    const indent = renderDepth > 0 ? `<span class="depth-indent" style="width:${renderDepth * 1.15}rem;"></span>` : '';
    let html = '';
    if (node.type === 'menu') {
        const toggleIcon = isExpanded ? 'fas fa-chevron-down' : 'fas fa-chevron-right';
        html += `
        <div class="kconfig-menu">
            <div class="kconfig-menu-header ${isDisabled ? 'kconfig-disabled' : ''}" onclick="toggleMenu('${escapeAttr(nodeId)}')" role="button" tabindex="0">
                ${indent}<i class="${toggleIcon} me-2"></i><i class="fas fa-folder me-2"></i>
                <span class="kconfig-menu-name">${escapeHtml(node.name)}</span>
            </div>
            <div class="kconfig-menu-body ${isExpanded ? '' : 'd-none'}" id="body_${escapeAttr(nodeId)}">
        `;
        (childrenMap[nodeId] || []).forEach(childId => { html += renderNode(childId, childrenMap, renderDepth + 1); });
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
                <div class="kconfig-checkbox-wrapper">${inputHtml}</div>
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
                ${indent}<i class="${isExpanded ? 'fas fa-chevron-down' : 'fas fa-chevron-right'} me-2"></i><i class="fas fa-radio me-2"></i>
                <span>${escapeHtml(node.name || 'Choice')}</span>
            </div>
            <div class="kconfig-menu-body ${isExpanded ? '' : 'd-none'}" id="body_${escapeAttr(nodeId)}">
        `;
        (childrenMap[nodeId] || []).forEach(childId => { html += renderNode(childId, childrenMap, renderDepth + 1); });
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
function filterTree() { renderTree(); }

function toggleMenu(nodeId) {
    treeExpanded[nodeId] = !treeExpanded[nodeId];
    renderTree();
}
function expandAll() { symbols.forEach(s => { if (s._id) treeExpanded[s._id] = true; }); renderTree(); }
function collapseAll() { symbols.forEach(s => { if (s._id) treeExpanded[s._id] = false; }); renderTree(); }

function isSymbolSelected(name) {
    const val = selectedValues[name];
    if (val === undefined || val === null) return false;
    return val === 'y' || val === true || val === 1;
}
function getSymbolValue(name) { return selectedValues[name] || 'n'; }
function setSymbolValue(name, value) {
    selectedValues[name] = value;
    persistDraft();
    renderTree();
    setContext();
}
function toggleSymbol(name, event) {
    if (event) event.stopPropagation();
    const node = symbolMap[name];
    if (!node || !node.visible) return;
    const current = getSymbolValue(name);
    if (node.sym_type === 'bool') {
        selectedValues[name] = current === 'y' ? 'n' : 'y';
        if (selectedValues[name] === 'y') applySelects(node);
    } else {
        selectedValues[name] = current === 'y' ? 'n' : 'y';
    }
    persistDraft();
    renderTree();
    setContext();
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
        </div>`;
    if (node.help) elHelpContent.innerHTML = `<div class="kconfig-help-text">${escapeHtml(node.help).replace(/\n/g, '<br>')}</div>`;
    else elHelpContent.innerHTML = '<p class="text-muted">No help available.</p>';
}

// --- Config save/load ---
async function saveConfig() {
    const repoUrl = draftAtLoad?.repo_url || '';
    const branch = draftAtLoad?.branch || '';
    const target = sel.target || '';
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
        window.mergeBuildDraft({ kconfig: selections });
        window.mergeBuildDraft({ target: target, subtarget: sel.subtarget, device: sel.device });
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
    const target = sel.target || '';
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
            if (symbolMap[name]) selectedValues[name] = config[name];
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
    window.mergeBuildDraft({ target: sel.target, subtarget: sel.subtarget, device: sel.device });
}

// --- Navigation ---
async function refreshTargets() {
    setStatus('Refreshing...');
    await loadTargets();
    goToLevel(1);
}
function goToBuilder() {
    persistDraft();
    window.location.href = '/';
}
function toggleSearchMode() {
    const chk = document.getElementById('chkSearchMode');
    if (elSearch) elSearch.disabled = !chk.checked || level !== 4;
    if (!chk.checked) { elSearch.value = ''; filterTree(); }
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
