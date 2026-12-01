// --- Guided workflow state: step badges, summary, start availability ---

const WORKFLOW_STEPS = ['source', 'customize', 'prepare', 'feeds', 'configure', 'build'];
const WORKFLOW_STAGE_PERCENT = {
    queued: 3,
    starting: 6,
    cloning: 14,
    cherry_picking: 24,
    preparing_repos_final: 34,
    updating_feeds: 46,
    configuring: 58,
    building: 80,
    completed: 100,
    failed: 100,
    stopped: 100
};

let workflowState = null;
let workflowStateTimer = null;
let lastBuildStatus = null;
const workflowBusy = { prepare: false, feeds: false, main: false, cherrypick: false };

function wfEl(id) {
    return document.getElementById(id);
}

function wfValue(name, fallback = '') {
    const el = document.querySelector(`[name="${name}"]`);
    return el ? String(el.value ?? '').trim() : fallback;
}

function wfSetText(id, text) {
    const el = wfEl(id);
    if (el) el.textContent = text;
}

function wfToneClass(status) {
    if (!status) return 'secondary';
    if (status === 'completed') return 'success';
    if (status === 'failed') return 'danger';
    if (status === 'queued') return 'info';
    if (status === 'stopped') return 'secondary';
    return 'primary';
}

function setStepState(step, tone, text) {
    const badge = wfEl(`state_${step}`);
    if (badge) {
        badge.textContent = text;
        badge.className = 'step-state' + (tone && tone !== 'idle' ? ` is-${tone}` : '');
    }
    const nav = document.querySelector(`.workflow-nav-item[data-step="${step}"]`);
    if (nav) {
        nav.classList.remove('is-active', 'is-done', 'is-warn', 'is-error');
        if (tone && tone !== 'idle') nav.classList.add(`is-${tone}`);
    }
}

function currentSelection() {
    const targetEl = wfEl('input_target');
    const subtargetEl = wfEl('input_subtarget');
    const profileEl = wfEl('input_profile');
    return {
        repo: wfValue('repo_url'),
        branch: wfValue('branch'),
        target: targetEl ? targetEl.value : '',
        subtarget: subtargetEl ? subtargetEl.value : '',
        profile: profileEl ? profileEl.value : '',
        cherryEnabled: !!wfEl('useCherryPicks')?.checked,
        cpRemote: wfValue('cherry_pick_remote'),
        cpBranch: wfValue('cherry_pick_branch'),
        cpCount: typeof cherryPickCommits === 'object' && Array.isArray(cherryPickCommits) ? cherryPickCommits.length : 0,
        packages: typeof getPackages === 'function' ? getPackages() : [],
        blobs: typeof selectedFirmwareBlobs === 'object' && selectedFirmwareBlobs ? selectedFirmwareBlobs.size : 0
    };
}

function workflowTargetLabel(sel) {
    if (!sel.target) return 'Not selected';
    return [sel.target, sel.subtarget, sel.profile].filter(Boolean).join(' / ');
}

function updateSummary() {
    const sel = currentSelection();
    const rf = workflowState?.repos_final;
    wfSetText('summaryRepo', sel.repo || '—');
    wfSetText('summaryBranch', sel.branch || '—');
    wfSetText('summaryTarget', workflowTargetLabel(sel));
    wfSetText('summaryPackages', String(sel.packages.length));
    wfSetText('summaryBlobs', String(sel.blobs));
    wfSetText('summarySource', rf && rf.exists ? 'Prepared' : 'Not prepared');

    const summaryRepo = wfEl('summaryRepo');
    if (summaryRepo) summaryRepo.title = sel.repo || '';
    const summaryTarget = wfEl('summaryTarget');
    if (summaryTarget) summaryTarget.title = workflowTargetLabel(sel);

    wfSetText('buildSummaryTarget', workflowTargetLabel(sel));
    wfSetText('buildSummaryPackages', String(sel.packages.length));
    wfSetText('buildSummarySource', rf && rf.exists ? 'Prepared' : 'Not prepared');
}

function updateWorkflowUi() {
    const sel = currentSelection();
    const rf = workflowState?.repos_final;
    const source = workflowState?.source;

    updateSummary();

    // Step 1: source
    if (workflowBusy.main) {
        setStepState('source', 'active', 'Syncing…');
    } else if (!sel.repo || !sel.branch) {
        setStepState('source', 'warn', 'Missing repo/branch');
    } else if (source && source.cached) {
        setStepState('source', 'done', `${source.branch_count} branches`);
    } else {
        setStepState('source', 'warn', 'Not cached');
    }

    // Step 2: cherry-picks
    if (!sel.cherryEnabled) {
        setStepState('customize', 'done', 'Standard build');
    } else if (sel.cpRemote && sel.cpBranch && sel.cpCount > 0) {
        setStepState('customize', 'done', `${sel.cpCount} commit${sel.cpCount === 1 ? '' : 's'}`);
    } else if (sel.cpRemote || sel.cpBranch) {
        setStepState('customize', 'warn', 'Incomplete');
    } else {
        setStepState('customize', 'idle', 'Optional');
    }

    // Step 3: prepare
    if (workflowBusy.prepare) {
        setStepState('prepare', 'active', 'Preparing…');
    } else if (rf && rf.exists) {
        setStepState('prepare', 'done', 'Ready');
    } else {
        setStepState('prepare', 'idle', 'Not prepared');
    }

    // Step 4: feeds
    if (workflowBusy.feeds) {
        setStepState('feeds', 'active', 'Updating…');
    } else if (rf && rf.feeds_updated && rf.feeds_installed) {
        setStepState('feeds', 'done', 'Installed');
    } else if (rf && rf.feeds_updated) {
        setStepState('feeds', 'warn', 'Update only');
    } else {
        setStepState('feeds', 'idle', 'Not updated');
    }

    // Step 5: configure
    if (!rf || !rf.exists) {
        setStepState('configure', 'idle', 'Waiting for source');
    } else if (wfEl('use_menuconfig_config')?.checked && rf.has_config) {
        setStepState('configure', 'done', 'Using .config');
    } else if (sel.target && sel.subtarget) {
        setStepState('configure', 'done', `${sel.target}/${sel.subtarget}`);
    } else if (rf.has_config) {
        setStepState('configure', 'warn', 'Using .config');
    } else {
        setStepState('configure', 'warn', 'Select a target');
    }

    // Step 6: build
    if (isBuilding && currentSessionId) {
        setStepState('build', 'active', lastBuildStatus ? lastBuildStatus.replace(/_/g, ' ') : 'Running');
    } else if (lastBuildStatus === 'completed') {
        setStepState('build', 'done', 'Completed');
    } else if (lastBuildStatus === 'failed') {
        setStepState('build', 'error', 'Last build failed');
    } else if (lastBuildStatus === 'stopped') {
        setStepState('build', 'warn', 'Stopped');
    } else {
        setStepState('build', 'idle', 'Not started');
    }

    updateOperationalControls();
    updateStartAvailability();
    renderStatusFromState();
}

function updateOperationalControls() {
    const rf = workflowState?.repos_final;
    const prepared = !!(rf && rf.exists);

    const prepareBtn = wfEl('btnPrepareReposFinal');
    if (prepareBtn) prepareBtn.disabled = workflowBusy.prepare || isBuilding;

    const clearBtn = wfEl('btnClearReposFinal');
    if (clearBtn) clearBtn.disabled = !prepared || workflowBusy.prepare || workflowBusy.feeds || isBuilding;

    const feedsBtn = wfEl('btnRunFeeds');
    if (feedsBtn) feedsBtn.disabled = !prepared || workflowBusy.feeds || workflowBusy.prepare || isBuilding;

    const hint = wfEl('stepConfigureHint');
    if (hint) {
        if (!prepared) {
            hint.innerHTML = '<i class="fas fa-circle-info me-1"></i>Targets and packages are discovered from the prepared source. ' +
                '<a class="alert-link" href="#step-prepare">Prepare the source tree first</a> (step 3).';
            hint.classList.remove('d-none');
        } else {
            hint.classList.add('d-none');
        }
    }
}

function computeStartState() {
    if (isBuilding) return { ok: false, why: 'A build is already running.' };
    const sel = currentSelection();
    if (!sel.repo) return { ok: false, why: 'Choose a repository in step 1.' };
    if (!sel.branch) return { ok: false, why: 'Choose a branch in step 1.' };
    const configPath = wfValue('config_file') || (typeof uploadedConfigPath === 'string' && uploadedConfigPath) || '';
    const hasConfig = !!workflowState?.repos_final?.has_config;
    if (wfEl('use_menuconfig_config')?.checked) {
        if (!hasConfig) {
            return { ok: false, why: '“Use .config from menuconfig” is enabled, but the prepared source has no .config — run menuconfig first.' };
        }
        return { ok: true, why: '' };
    }
    if (!sel.target && !configPath && !hasConfig) {
        return { ok: false, why: 'Select a target in step 5, or provide a .config file.' };
    }
    return { ok: true, why: '' };
}

function updateStartAvailability() {
    const btn = wfEl('startBtn');
    if (!btn) return;
    const state = computeStartState();
    btn.disabled = !state.ok;
    const hint = wfEl('canStartHint');
    if (!hint) return;
    if (!state.ok) {
        hint.textContent = state.why;
        hint.classList.remove('d-none');
    } else if (!workflowState?.repos_final?.exists) {
        hint.textContent = 'The source tree is not prepared yet — the build will prepare it automatically (slower).';
        hint.classList.remove('d-none');
    } else {
        hint.classList.add('d-none');
    }
}

async function refreshWorkflowState() {
    const repo = wfValue('repo_url');
    const branch = wfValue('branch');
    if (!repo || !branch) {
        workflowState = null;
        updateWorkflowUi();
        return null;
    }
    try {
        const params = new URLSearchParams({ repo_url: repo, branch: branch });
        const res = await fetch(`/api/workflow_state?${params.toString()}`);
        const data = await res.json();
        workflowState = res.ok ? data : null;
    } catch (err) {
        console.error('Failed to load workflow state:', err);
        workflowState = null;
    }
    updateWorkflowUi();
    return workflowState;
}

function scheduleWorkflowRefresh(delay = 500) {
    clearTimeout(workflowStateTimer);
    workflowStateTimer = setTimeout(() => { refreshWorkflowState(); }, delay);
}

let sourceReloadTimer = null;
function scheduleSourceReload() {
    clearTimeout(sourceReloadTimer);
    sourceReloadTimer = setTimeout(async () => {
        await refreshWorkflowState();
        if (typeof refreshTargets === 'function') refreshTargets();
        if (typeof refreshMenuconfigPackages === 'function') refreshMenuconfigPackages();
    }, 700);
}

function renderStatusFromState() {
    const rf = workflowState?.repos_final;

    const prep = wfEl('reposFinalStatus');
    if (prep && !prep.textContent.trim() && !workflowBusy.prepare) {
        if (rf && rf.exists) {
            const when = rf.prepared_at ? new Date(rf.prepared_at).toLocaleString() : '';
            prep.innerHTML = `<span class="text-success"><i class="fas fa-check-circle me-1"></i>Prepared</span> ` +
                `<code>${escapeHtml(rf.path)}</code>` +
                (when ? ` <span class="text-muted">· ${escapeHtml(when)}</span>` : '');
        } else {
            prep.innerHTML = '<span class="text-muted">No prepared source yet — click “Prepare repos_final”.</span>';
        }
    }

    const feeds = wfEl('feedsStatus');
    if (feeds && !feeds.textContent.trim() && !workflowBusy.feeds) {
        if (rf && rf.feeds_updated && rf.feeds_installed) {
            feeds.innerHTML = '<span class="text-success"><i class="fas fa-check-circle me-1"></i>Feeds downloaded and installed.</span>';
        } else if (rf && rf.feeds_updated) {
            feeds.innerHTML = '<span class="text-warning"><i class="fas fa-exclamation-circle me-1"></i>Feeds downloaded but not installed — run the update again to finish.</span>';
        } else {
            feeds.innerHTML = '<span class="text-muted">Feeds have not been updated for this source yet.</span>';
        }
    }
}

function setTaskStatusText(task, tone, html) {
    const el = wfEl(task === 'prepare' ? 'reposFinalStatus' : 'feedsStatus');
    if (!el) return;
    el.innerHTML = `<span class="text-${tone}">${html}</span>`;
}

function clearTaskLog(task) {
    const log = wfEl(task === 'prepare' ? 'prepareLog' : 'feedsLog');
    if (!log) return;
    log.textContent = '';
    log.classList.remove('d-none');
}

function hideTaskLog(task) {
    const log = wfEl(task === 'prepare' ? 'prepareLog' : 'feedsLog');
    if (!log) return;
    log.textContent = '';
    log.classList.add('d-none');
}

function resetTaskPanels() {
    hideTaskLog('prepare');
    hideTaskLog('feeds');
    const prep = wfEl('reposFinalStatus');
    if (prep) prep.textContent = '';
    const feeds = wfEl('feedsStatus');
    if (feeds) feeds.textContent = '';
}

function noteHistoryStatus(entry) {
    if (!entry || isBuilding) return;
    if (['completed', 'failed', 'stopped'].includes(entry.status)) {
        lastBuildStatus = entry.status;
        updateWorkflowUi();
    }
}

function appendTaskLog(task, line) {
    const log = wfEl(task === 'prepare' ? 'prepareLog' : 'feedsLog');
    if (!log) return;
    log.classList.remove('d-none');
    log.textContent += line + '\n';
    const lines = log.textContent.split('\n');
    if (lines.length > 500) log.textContent = lines.slice(-500).join('\n');
    log.scrollTop = log.scrollHeight;
}

function setWorkflowTaskRunning(task, running) {
    if (task !== 'prepare' && task !== 'feeds') return;
    workflowBusy[task] = running;
    const btn = wfEl(task === 'prepare' ? 'btnPrepareReposFinal' : 'btnRunFeeds');
    if (btn) btn.disabled = running;
    if (running) {
        clearTaskLog(task);
        setTaskStatusText(task, 'primary',
            '<i class="fas fa-spinner fa-spin me-1"></i>Running… live output below (this can take several minutes).');
    }
    updateWorkflowUi();
}

function updateActiveBanner(status) {
    const badge = wfEl('activeStateBadge');
    if (badge) {
        badge.textContent = status ? status.replace(/_/g, ' ') : 'Idle';
        badge.className = `badge text-bg-${wfToneClass(status)}`;
    }
    const banner = wfEl('activeBuildBanner');
    if (!banner) return;
    const active = !!status && ACTIVE_STATUSES.includes(status);
    const queued = status === 'queued';
    banner.classList.toggle('d-none', !(active || queued));
    if (!active && !queued) return;

    const label = wfEl('activeBuildStatus');
    if (label) {
        label.textContent = queued
            ? 'Queued — waiting for the running build'
            : `Running: ${status.replace(/_/g, ' ')}`;
    }
    const meta = wfEl('activeBuildMeta');
    if (meta) {
        meta.textContent = currentSessionId ? `Session ${currentSessionId.substring(0, 8)}` : '';
    }
    const bar = wfEl('activeBuildProgress');
    if (bar) {
        const pct = WORKFLOW_STAGE_PERCENT[status] ?? 5;
        bar.style.width = `${pct}%`;
        bar.className = `progress-bar bg-${wfToneClass(status)}`;
    }
}

function noteBuildStatus(status) {
    if (!status) return;
    lastBuildStatus = status;
    updateActiveBanner(status);
    updateWorkflowUi();
}

function onWorkflowInput(event) {
    updateWorkflowUi();
    const name = event && event.target ? event.target.name : '';
    if (['repo_url', 'branch', 'cherry_pick_remote', 'cherry_pick_branch'].includes(name)) {
        resetTaskPanels();
        scheduleSourceReload();
    }
}

if (typeof socket !== 'undefined' && socket) {
    socket.on('workflow_progress', (data) => {
        if (data && data.task) appendTaskLog(data.task, data.line || '');
    });

    socket.on('workflow_event', (data) => {
        if (!data || !data.task) return;
        if (data.status === 'started') {
            setWorkflowTaskRunning(data.task, true);
            return;
        }
        setWorkflowTaskRunning(data.task, false);
        if (data.status === 'done') {
            const label = data.task === 'prepare'
                ? 'Source prepared successfully.'
                : 'Feeds updated and installed successfully.';
            setTaskStatusText(data.task, 'success', `<i class="fas fa-check-circle me-1"></i>${label}`);
            refreshWorkflowState().then(() => {
                if (typeof refreshTargets === 'function') refreshTargets();
                if (typeof refreshMenuconfigPackages === 'function') refreshMenuconfigPackages();
            });
        } else if (data.status === 'error') {
            const message = data.message || 'Task failed.';
            setTaskStatusText(data.task, 'danger', `<i class="fas fa-exclamation-circle me-1"></i>${escapeHtml(message)}`);
            refreshWorkflowState();
        }
    });
}

const workflowForm = wfEl('buildForm');
if (workflowForm) {
    workflowForm.addEventListener('input', onWorkflowInput);
    workflowForm.addEventListener('change', onWorkflowInput);
}
