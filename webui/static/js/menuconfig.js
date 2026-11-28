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

const socket = io();
        let categories = {}; // categoryName -> { packages: [...], packageCount: N }
        let targetsMap = {}; // target -> [subtargets]
const draftAtLoad = window.readBuildDraft();
const hasDraftPackageSelection = Array.isArray(draftAtLoad?.packages);
let selectedPackages = new Set(hasDraftPackageSelection ? draftAtLoad.packages : []);
let initializedPackageSelection = false;

        // --- Init ---
        async function init() {
            await loadTargets();
            await loadPackages();
        }

        // --- Targets / Subtargets / Profiles ---
        async function loadTargets() {
            if (!draftAtLoad?.repo_url || !draftAtLoad?.branch) {
                document.getElementById('menuTarget').innerHTML =
                    '<option value="">Open Menuconfig from the builder after selecting a repository and branch</option>';
                return;
            }

            try {
                const params = new URLSearchParams({
                    repo_url: draftAtLoad.repo_url,
                    branch: draftAtLoad.branch,
                });
                const res = await fetch(`/api/repos_final/targets?${params}`);
                const data = await res.json();
                if (!res.ok) throw new Error(data.error || 'Failed to load repos_final targets');
                targetsMap = data.targets || {};
                const sel = document.getElementById('menuTarget');
                sel.innerHTML = '<option value="">All targets</option>';
                Object.keys(targetsMap).forEach(t => {
                    sel.innerHTML += `<option value="${escapeAttr(t)}">${escapeHtml(t)}</option>`;
                });
                if (draftAtLoad?.target && targetsMap[draftAtLoad.target]) {
                    sel.value = draftAtLoad.target;
                }
            } catch (err) {
                console.error('Failed to load targets:', err);
                document.getElementById('menuTarget').innerHTML =
                    `<option value="">ERROR: ${escapeHtml(err.message)}</option>`;
            }
        }

        async function loadPackages() {
            if (!draftAtLoad?.repo_url || !draftAtLoad?.branch) {
                document.getElementById('categoryAccordion').innerHTML =
                    '<div class="empty-state text-danger">Open Menuconfig from the builder after selecting a repository and branch.</div>';
                return;
            }

            const target = document.getElementById('menuTarget').value;
            const stSel = document.getElementById('menuSubtarget');
            const pSel = document.getElementById('menuProfile');
            let subtarget = stSel.value;
            const profile = pSel.value;

            if (target) {
                stSel.disabled = false;
                stSel.innerHTML = '<option value="">All subtargets</option>';
                (targetsMap[target] || []).forEach(st => {
                    stSel.innerHTML += `<option value="${escapeAttr(st)}">${escapeHtml(st)}</option>`;
                });
                if (!subtarget && draftAtLoad?.target === target) {
                    stSel.value = draftAtLoad.subtarget || '';
                } else {
                    stSel.value = subtarget;
                }
                subtarget = stSel.value;
                pSel.disabled = false;
            } else {
                stSel.disabled = true;
                pSel.disabled = true;
                stSel.innerHTML = '<option value="">All subtargets</option>';
                pSel.innerHTML = '<option value="">All profiles</option>';
            }

            try {
                const url = new URL('/api/menuconfig/packages', window.location.origin);
                url.searchParams.set('repo_url', draftAtLoad.repo_url);
                url.searchParams.set('branch', draftAtLoad.branch);
                if (target) url.searchParams.set('target', target);
                if (subtarget) url.searchParams.set('subtarget', subtarget);
                if (profile) url.searchParams.set('profile', profile);

                const res = await fetch(url);
                const data = await res.json();
                if (!res.ok) {
                    document.getElementById('categoryAccordion').innerHTML = `<div class="empty-state text-danger">ERROR: ${escapeHtml(data.error)}</div>`;
                    return;
                }
                if (!hasDraftPackageSelection && !initializedPackageSelection) {
                    selectedPackages = new Set(
                        (data.packages || []).filter(pkg => pkg.selected).map(pkg => pkg.name)
                    );
                    initializedPackageSelection = true;
                }
                categories = groupPackagesByCategory(data.packages || []);
                renderCategories();
            } catch (err) {
                console.error('Failed to load packages:', err);
                document.getElementById('categoryAccordion').innerHTML = `<div class="empty-state text-danger">ERROR: ${err.message}</div>`;
            }
        }

        // Group packages by their category (e.g. "network", "libs", "utils")
        function groupPackagesByCategory(packages) {
            const grouped = {};
            packages.forEach(p => {
                const cat = p.category || 'other';
                if (!grouped[cat]) {
                    grouped[cat] = { name: cat, packages: [] };
                }
                grouped[cat].packages.push(p);
            });
            // Sort categories by name, with common ones first
            const order = ['network', 'libs', 'utils', 'kernel', 'boot', 'firmware', 'devel', 'system', 'other'];
            const sorted = order.filter(c => grouped[c]);
            Object.keys(grouped).filter(c => !order.includes(c)).forEach(c => sorted.push(c));
            const result = {};
            sorted.forEach(c => { result[c] = grouped[c]; });
            return result;
        }

        function renderCategories() {
            const accordion = document.getElementById('categoryAccordion');
            const q = document.getElementById('pkgSearch').value.toLowerCase();

            let totalShown = 0;
            let totalSelected = 0;

            let html = '';
            let itemId = 0;

            Object.values(categories).forEach(cat => {
                const catPackages = q === ''
                    ? cat.packages
                    : cat.packages.filter(p => p.name.toLowerCase().includes(q));

                if (catPackages.length === 0) return;

                const catSelected = catPackages.filter(p => selectedPackages.has(p.name)).length;
                totalShown += catPackages.length;
                totalSelected += catSelected;

                const collapseId = 'collapse_' + itemId++;
                const isOpen = itemId === 1; // open first category by default

                html += `
                <div class="accordion-item">
                    <h2 class="accordion-header" id="heading_${collapseId}">
                        <button class="accordion-button ${isOpen ? '' : 'collapsed'}" type="button" data-bs-toggle="collapse" data-bs-target="#${collapseId}" aria-expanded="${isOpen}" aria-controls="${collapseId}">
                            <i class="fas fa-folder me-2"></i>${escapeHtml(cat.name)}
                            <span class="cat-count">${catSelected}/${catPackages.length}</span>
                        </button>
                    </h2>
                    <div id="${collapseId}" class="accordion-collapse collapse ${isOpen ? 'show' : ''}" aria-labelledby="heading_${collapseId}" data-bs-parent="#categoryAccordion">
                        <div class="accordion-body">
                            <div class="d-flex justify-content-between align-items-center mb-2">
                                <small class="text-muted">${catPackages.length} package(s)</span>
                                <button class="btn btn-outline-primary btn-sm btn-select-all" onclick="toggleCategory('${escapeAttr(cat.name)}', ${catSelected === catPackages.length})">
                                    ${catSelected === catPackages.length ? 'Deselect All' : 'Select All'}
                                </button>
                            </div>
                            <div class="pkg-list">
                                ${catPackages.map(p => {
                                    const isSel = selectedPackages.has(p.name);
                                    return `
                                    <div class="pkg-item ${isSel ? 'selected' : ''}" onclick="togglePackage('${escapeAttr(p.name)}', event)">
                                        <input type="checkbox" class="pkg-checkbox" ${isSel ? 'checked' : ''} onclick="event.stopPropagation(); togglePackage('${escapeAttr(p.name)}', event)">
                                        <span class="pkg-name"><span>${escapeHtml(p.name)}</span></span>
                                        <span class="pkg-badge">${escapeHtml(p.category)}</span>
                                        <i class="fas ${isSel ? 'fa-check-circle text-primary' : 'fa-circle text-muted'}"></i>
                                    </div>`;
                                }).join('')}
                            </div>
                        </div>
                    </div>
                </div>`;
            });

            accordion.innerHTML = html || '<div class="empty-state">No packages match your search.</div>';

            const selectedCount = selectedPackages.size;
            document.getElementById('pkgStats').textContent =
                `${totalShown} package(s) shown (${selectedCount} selected across categories)`;
        }

        function filterPackages() {
            renderCategories();
        }

        function togglePackage(name, event) {
            if (event) event.stopPropagation();
            if (selectedPackages.has(name)) {
                selectedPackages.delete(name);
            } else {
                selectedPackages.add(name);
            }
            persistPackageSelection();
            renderCategories();
        }

        function toggleCategory(catName, currentlyAllSelected) {
            const cat = categories[catName];
            if (!cat) return;
            if (currentlyAllSelected) {
                cat.packages.forEach(p => selectedPackages.delete(p.name));
            } else {
                cat.packages.forEach(p => selectedPackages.add(p.name));
            }
            persistPackageSelection();
            renderCategories();
        }

        function clearSelection() {
            selectedPackages.clear();
            persistPackageSelection();
            renderCategories();
        }

        function persistPackageSelection() {
            window.mergeBuildDraft({ packages: Array.from(selectedPackages) });
        }

        async function saveSelection() {
            if (selectedPackages.size === 0) {
                alert('No packages selected.');
                return;
            }
            persistPackageSelection();
            try {
                const res = await fetch('/api/options', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({ category: 'packages', value: Array.from(selectedPackages).join(', ') })
                });
                if (res.ok) {
                    alert(`Saved ${selectedPackages.size} package(s) to config.`);
                } else {
                    alert('Failed to save selection.');
                }
            } catch (err) {
                alert('ERROR: ' + err.message);
            }
        }

        async function refreshTargets() {
            await loadTargets();
            await loadPackages();
        }

        function goToBuilder() {
            persistPackageSelection();
            window.location.href = '/';
        }

        function escapeHtml(s) {
            return String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
        }

        function escapeAttr(s) {
            return String(s ?? '').replace(/'/g, "\\'").replace(/"/g, '&quot;');
        }

        init();
