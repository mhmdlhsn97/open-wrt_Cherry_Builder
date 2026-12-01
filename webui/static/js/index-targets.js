// --- Target / subtarget / profile discovery from the prepared repos_final tree ---

let targetMap = {};
let targetOptions = [];
let subtargetOptions = [];
let profileOptions = [];

function fillSelect(select, options, placeholder, selected) {
    if (!select) return;
    let html = `<option value="">${escapeHtml(placeholder)}</option>`;
    html += options.map(option =>
        `<option value="${escapeAttr(option)}">${escapeHtml(option)}</option>`
    ).join('');
    select.innerHTML = html;
    if (selected && options.includes(selected)) select.value = selected;
}

function renderTargetSelect(filter = '') {
    const select = document.getElementById('input_target');
    if (!select) return;
    const current = select.value;
    const query = (filter || '').trim().toLowerCase();
    const matches = targetOptions.filter(t => !query || t.toLowerCase().includes(query));
    // Keep the current choice visible even when it does not match the filter.
    if (current && targetOptions.includes(current) && !matches.includes(current)) matches.unshift(current);
    fillSelect(select, matches, targetOptions.length ? 'Select target…' : 'No targets available', current);

    const search = document.getElementById('search_target');
    if (search) search.disabled = targetOptions.length === 0;
    const count = document.getElementById('count_target');
    if (count) count.textContent = String(targetOptions.length);
}

function renderSubtargetSelect(filter = '') {
    const select = document.getElementById('input_subtarget');
    if (!select) return;
    const current = select.value;
    const query = (filter || '').trim().toLowerCase();
    const matches = subtargetOptions.filter(t => !query || t.toLowerCase().includes(query));
    if (current && subtargetOptions.includes(current) && !matches.includes(current)) matches.unshift(current);
    fillSelect(select, matches, subtargetOptions.length ? 'Select subtarget…' : 'No subtargets', current);

    select.disabled = subtargetOptions.length === 0;
    const search = document.getElementById('search_subtarget');
    if (search) {
        search.disabled = subtargetOptions.length === 0;
        if (search.disabled) search.value = '';
    }
    const count = document.getElementById('count_subtarget');
    if (count) count.textContent = String(subtargetOptions.length);
}

function renderProfileSelect(filter = '') {
    const select = document.getElementById('input_profile');
    if (!select) return;
    const current = select.value;
    const query = (filter || '').trim().toLowerCase();
    const matches = profileOptions.filter(p => !query || p.toLowerCase().includes(query));
    if (current && profileOptions.includes(current) && !matches.includes(current)) matches.unshift(current);
    fillSelect(select, matches, profileOptions.length ? 'Select profile…' : 'No profiles', current);

    select.disabled = profileOptions.length === 0;
    const search = document.getElementById('search_profile');
    if (search) {
        search.disabled = profileOptions.length === 0;
        if (search.disabled) search.value = '';
    }
    const count = document.getElementById('count_profile');
    if (count) count.textContent = String(profileOptions.length);
}

async function refreshTargets() {
    const select = document.getElementById('input_target');
    const previousTarget = select ? select.value : '';
    const previousSubtarget = document.getElementById('input_subtarget')?.value || '';
    const previousProfile = document.getElementById('input_profile')?.value || '';

    const params = new URLSearchParams({
        repo_url: getInputValue('repo_url'),
        branch: getInputValue('branch'),
    });

    try {
        const res = await fetch(`/api/repos_final/targets?${params.toString()}`);
        const data = await res.json();
        if (!res.ok) throw new Error(data.error || 'Failed to load targets');
        targetMap = data.targets || {};
        targetOptions = Object.keys(targetMap).sort((a, b) => a.localeCompare(b));
    } catch (err) {
        console.warn('Could not load targets:', err.message);
        targetMap = {};
        targetOptions = [];
    }

    subtargetOptions = [];
    profileOptions = [];
    renderTargetSelect('');
    renderSubtargetSelect('');
    renderProfileSelect('');

    if (previousTarget && targetOptions.includes(previousTarget)) {
        select.value = previousTarget;
        await loadSubtargets(previousSubtarget);
        if (previousSubtarget && subtargetOptions.includes(previousSubtarget)) {
            await loadProfiles(previousProfile);
        }
    }
    if (typeof updateWorkflowUi === 'function') updateWorkflowUi();
}

async function loadSubtargets(wantedSubtarget = '') {
    const targetSelect = document.getElementById('input_target');
    const target = targetSelect ? targetSelect.value : '';
    subtargetOptions = target ? [...(targetMap[target] || [])].sort((a, b) => a.localeCompare(b)) : [];
    profileOptions = [];
    renderSubtargetSelect('');
    renderProfileSelect('');

    if (wantedSubtarget && subtargetOptions.includes(wantedSubtarget)) {
        document.getElementById('input_subtarget').value = wantedSubtarget;
        await loadProfiles();
    }
    if (typeof updateWorkflowUi === 'function') updateWorkflowUi();
}

async function loadProfiles(wantedProfile = '') {
    const target = document.getElementById('input_target')?.value || '';
    const subtarget = document.getElementById('input_subtarget')?.value || '';
    profileOptions = [];

    if (target) {
        const params = new URLSearchParams({
            repo_url: getInputValue('repo_url'),
            branch: getInputValue('branch'),
            target: target,
            subtarget: subtarget,
        });
        try {
            const res = await fetch(`/api/repos_final/profiles?${params.toString()}`);
            const data = await res.json();
            if (!res.ok) throw new Error(data.error || 'Failed to load profiles');
            profileOptions = (data.profiles || []).slice().sort((a, b) => a.localeCompare(b));
        } catch (err) {
            console.warn('Could not load profiles:', err.message);
            profileOptions = [];
        }
    }

    renderProfileSelect('');
    if (wantedProfile && profileOptions.includes(wantedProfile)) {
        document.getElementById('input_profile').value = wantedProfile;
    }
    if (typeof updateWorkflowUi === 'function') updateWorkflowUi();
}
