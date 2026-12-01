// --- Build repos_final standalone ---

        async function buildReposFinal() {
            const repoUrl = document.getElementById('mainRepoUrl').value.trim();
            const branch = document.getElementById('mainBranchInput').value.trim() || 'main';
            const fresh = document.getElementById('fresh_build')?.checked || false;
            const draftConfig = getBuildDraftValues();
            const cherryPickSettings = getEffectiveCherryPickSettings(draftConfig);
            if (!repoUrl) {
                appendOutput('Enter the main repository URL first.');
                return;
            }

            const statusEl = document.getElementById('reposFinalStatus');
            if (typeof setWorkflowTaskRunning === 'function') setWorkflowTaskRunning('prepare', true);
            statusEl.innerHTML = '<span class="text-primary"><i class="fas fa-spinner fa-spin me-1"></i>Preparing the source tree…</span>';

            try {
                const res = await fetch('/api/repos_final/build', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({
                        repo_url: repoUrl,
                        branch,
                        fresh_build: fresh,
                        use_cherry_picks: draftConfig.use_cherry_picks,
                        firmware_blobs: getSelectedFirmwareBlobs(),
                        ...cherryPickSettings,
                    })
                });
                const result = await res.json();
                if (!res.ok) {
                    statusEl.innerHTML = `<span class="text-danger"><i class="fas fa-exclamation-circle me-1"></i>${escapeHtml(result.error || 'Failed to prepare repos_final')}</span>`;
                    appendOutput(`repos_final build failed: ${result.error || 'unknown error'}`);
                    return;
                }
                statusEl.innerHTML = `<span class="text-success"><i class="fas fa-check-circle me-1"></i>Source prepared</span> <code>${escapeHtml(result.repos_final_path)}</code>` +
                    (result.skipped ? ' <span class="text-muted">(already prepared — reused)</span>' : '');

                const cpSummary = result.cherry_picks || {};
                const conflictEntries = Object.entries(cpSummary.conflicts || {});
                const skippedCommits = cpSummary.skipped || [];
                if (conflictEntries.length) {
                    const items = conflictEntries
                        .map(([sha, files]) => `<li><code>${escapeHtml(sha.slice(0, 12))}</code>: ${escapeHtml((files || []).join(', '))}</li>`)
                        .join('');
                    statusEl.innerHTML += `<div class="small text-warning mt-1"><i class="fas fa-triangle-exclamation me-1"></i>` +
                        `${conflictEntries.length} commit(s) had conflicts and were auto-resolved with <code>-X theirs</code>:` +
                        `<ul class="mb-0">${items}</ul></div>`;
                    appendOutput(`Cherry-pick conflicts (auto-resolved, theirs wins): ${conflictEntries.map(([sha]) => sha.slice(0, 12)).join(', ')}`);
                }
                if (skippedCommits.length) {
                    appendOutput(`${skippedCommits.length} cherry-pick commit(s) skipped as already applied: ${skippedCommits.map(s => s.slice(0, 12)).join(', ')}`);
                }
                saveBuildWorkflowStatus('repos_final', {
                    path: result.repos_final_path,
                    completed_at: new Date().toISOString(),
                });
                appendOutput(result.skipped
                    ? 'Existing prepared source matches this configuration; reusing it (feeds and menuconfig selections preserved).'
                    : (draftConfig.use_cherry_picks
                        ? 'repos_final prepared with the configured cherry-picks.'
                        : 'repos_final prepared from the main repository only (no cherry-picks).'));

                await refreshWorkflowState();
                await refreshTargets();
                await refreshMenuconfigPackages();
            } catch (err) {
                statusEl.innerHTML = `<span class="text-danger"><i class="fas fa-exclamation-circle me-1"></i>${escapeHtml(err.message)}</span>`;
                appendOutput(`ERROR preparing repos_final: ${err.message}`);
            } finally {
                if (typeof setWorkflowTaskRunning === 'function') setWorkflowTaskRunning('prepare', false);
            }
        }

        async function clearReposFinal() {
            const repoUrl = document.getElementById('mainRepoUrl').value.trim();
            const branch = document.getElementById('mainBranchInput').value.trim() || 'main';
            if (!repoUrl) {
                appendOutput('Enter the main repository URL first.');
                return;
            }
            if (!confirm('Delete the prepared repos_final source tree for this repository and branch?\n\n' +
                'Build history, logs and downloadable artifacts are NOT touched. You will need to prepare the source again before the next build.')) {
                return;
            }

            const statusEl = document.getElementById('reposFinalStatus');
            statusEl.innerHTML = '<span class="text-primary"><i class="fas fa-spinner fa-spin me-1"></i>Clearing the prepared source…</span>';
            try {
                const res = await fetch('/api/repos_final/clear', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({ repo_url: repoUrl, branch })
                });
                const result = await res.json();
                if (!res.ok) {
                    statusEl.innerHTML = `<span class="text-danger"><i class="fas fa-exclamation-circle me-1"></i>${escapeHtml(result.error || 'Failed to clear repos_final')}</span>`;
                    return;
                }
                statusEl.innerHTML = `<span class="text-warning"><i class="fas fa-broom me-1"></i>Prepared source cleared${result.existed ? '' : ' (nothing was there)'}.</span>`;
                appendOutput(`Cleared the prepared source tree: ${result.path}`);
                await refreshWorkflowState();
                await refreshTargets();
                await refreshMenuconfigPackages();
            } catch (err) {
                statusEl.innerHTML = `<span class="text-danger"><i class="fas fa-exclamation-circle me-1"></i>${escapeHtml(err.message)}</span>`;
                appendOutput(`ERROR clearing repos_final: ${err.message}`);
            }
        }

        async function runFeedsOnReposFinal() {
            const repoUrl = document.getElementById('mainRepoUrl').value.trim();
            const branch = document.getElementById('mainBranchInput').value.trim() || 'main';
            if (!repoUrl) {
                appendOutput('Enter the main repository URL first.');
                return;
            }

            const statusEl = document.getElementById('feedsStatus');
            if (typeof setWorkflowTaskRunning === 'function') setWorkflowTaskRunning('feeds', true);
            statusEl.innerHTML = '<span class="text-primary"><i class="fas fa-spinner fa-spin me-1"></i>Updating and installing feeds…</span>';

            try {
                const res = await fetch('/api/repos_final/feeds', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({ repo_url: repoUrl, branch })
                });
                const result = await res.json();
                if (!res.ok) {
                    statusEl.innerHTML = `<span class="text-danger"><i class="fas fa-exclamation-circle me-1"></i>${escapeHtml(result.error || 'Feeds update failed')}</span>`;
                    appendOutput(`Feeds on repos_final failed: ${result.error || 'unknown error'}`);
                    return;
                }
                statusEl.innerHTML = '<span class="text-success"><i class="fas fa-check-circle me-1"></i>Feeds updated and installed.</span>';
                saveBuildWorkflowStatus('feeds', { completed_at: new Date().toISOString() });
                appendOutput('Feeds update/install completed on repos_final.');

                await refreshWorkflowState();
                await refreshMenuconfigPackages();
            } catch (err) {
                statusEl.innerHTML = `<span class="text-danger"><i class="fas fa-exclamation-circle me-1"></i>${escapeHtml(err.message)}</span>`;
                appendOutput(`ERROR running feeds: ${err.message}`);
            } finally {
                if (typeof setWorkflowTaskRunning === 'function') setWorkflowTaskRunning('feeds', false);
            }
        }

        async function loadCherryPickCommitsFromBranch(silent = false) {
            const repoUrl = document.getElementById('cpRepoUrl').value.trim();
            const branch = document.getElementById('cpBranchInput').value.trim();
            const browser = document.getElementById('cpCommitBrowser');
            const list = document.getElementById('cpCommitBrowserList');
            const title = document.getElementById('cpCommitBrowserTitle');

            if (!repoUrl || !branch) {
                if (!silent) appendOutput('Select Cherry-Pick Remote URL and Branch first (and Sync the repo).');
                return;
            }

            try {
                const res = await fetch('/api/repos/commits', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({ repo_url: repoUrl, branch: branch, limit: 25 })
                });
                const data = await res.json();
                if (!res.ok) {
                    if (!silent) appendOutput(`Cherry-pick commits lookup: ${data.error}`);
                    return;
                }
                const commits = data.commits || [];
                if (commits.length === 0) {
                    if (!silent) browser.classList.add('d-none');
                    return;
                }
                title.textContent = `Recent commits on ${branch} (${commits.length})`;
                list.innerHTML = commits.map(c => {
                    const added = cherryPickCommits.includes(c.sha);
                    const button = added
                        ? `<button type="button" class="btn btn-sm btn-outline-success py-0 px-2 flex-shrink-0"`
                            + ` data-commit-sha="${escapeAttr(c.sha)}" disabled title="Already added">`
                            + `<i class="fas fa-check"></i></button>`
                        : `<button type="button" class="btn btn-sm btn-outline-success py-0 px-2 flex-shrink-0"`
                            + ` data-commit-sha="${escapeAttr(c.sha)}" title="Add this commit"`
                            + ` onclick="addCherryPickSha('${escapeAttr(c.sha)}')"><i class="fas fa-plus"></i></button>`;
                    return `
                    <div class="list-group-item d-flex align-items-center gap-2 py-1 px-2 bg-transparent">
                        ${button}
                        <div class="d-flex align-items-center gap-2 min-w-0 flex-grow-1">
                            <code class="text-primary flex-shrink-0">${escapeHtml(c.short_sha)}</code>
                            <span class="text-muted flex-shrink-0">${escapeHtml(c.date)}</span>
                            <span class="text-truncate min-w-0" title="${escapeAttr(c.subject)}">${escapeHtml(c.subject)}</span>
                        </div>
                    </div>`;
                }).join('');
                if (!silent) {
                    browser.classList.remove('d-none');
                }
            } catch (err) {
                if (!silent) appendOutput(`ERROR loading commits: ${err.message}`);
            }
        }

        // Config file upload
        document.getElementById('configFileUpload').addEventListener('change', async (e) => {
            const file = e.target.files[0];
            if (!file) return;
            const formData = new FormData();
            formData.append('file', file);
            try {
                const response = await fetch('/api/upload_config', { method: 'POST', body: formData });
                const result = await response.json();
                if (result.path) {
                    uploadedConfigPath = result.path;
                    document.getElementById('uploadedConfig').textContent = `Uploaded: ${result.filename}`;
                    const configInput = document.querySelector('input[name="config_file"]');
                    if (configInput) configInput.value = result.path;
                    saveBuildDraft();
                    appendOutput(`Config file uploaded successfully: ${result.filename}`);
                }
            } catch (err) {
                appendOutput(`ERROR uploading config: ${err.message}`);
            }
        });

        function getInputValue(name, defaultValue = '') {
            const el = document.querySelector(`input[name="${name}"], select[name="${name}"], textarea[name="${name}"]`);
            return el ? el.value.trim() : defaultValue;
        }

        function getEffectiveCherryPickSettings(config) {
            if (config.use_cherry_picks === false) {
                return {
                    cherry_pick_remote: '',
                    cherry_pick_branch: '',
                    cherry_pick_commits: [],
                };
            }
            return {
                cherry_pick_remote: config.cherry_pick_remote,
                cherry_pick_branch: config.cherry_pick_branch,
                cherry_pick_commits: config.cherry_pick_commits,
            };
        }

        function updateCherryPickMode() {
            const enabled = document.getElementById('useCherryPicks').checked;
            document.getElementById('cherryPickOptions').classList.toggle('d-none', !enabled);
            document.getElementById('buildReposFinalLabel').textContent = enabled
                ? 'Prepare repos_final + apply cherry-picks'
                : 'Prepare repos_final from main repo only';
            document.getElementById('cherryPickModeHelp').textContent = enabled
                ? 'Cherry-picks are optional; disable this switch for a standard build from the main repository only.'
                : 'Standard mode: only the selected main repository and branch are used.';
            if (typeof updateWorkflowUi === 'function') updateWorkflowUi();
        }

        function updateMenuconfigMode(persist) {
            const toggle = document.getElementById('use_menuconfig_config');
            const fields = document.getElementById('manualConfigureFields');
            const status = document.getElementById('menuconfigConfigStatus');
            const enabled = !!(toggle && toggle.checked);
            if (fields) fields.classList.toggle('d-none', enabled);
            if (status) {
                status.classList.toggle('d-none', !enabled);
                if (enabled) {
                    const rf = (typeof workflowState !== 'undefined' && workflowState)
                        ? workflowState.repos_final : null;
                    const hasConfig = !!(rf && rf.has_config);
                    const treeName = rf && rf.path
                        ? rf.path.replace(/[\\\\/]+$/, '').split(/[\\\\/]/).pop()
                        : '<hash>';
                    const configPath = `repos_final/${treeName}/.config`;
                    status.className = 'alert py-2 small ' + (hasConfig ? 'alert-info' : 'alert-warning');
                    status.innerHTML = hasConfig
                        ? `<i class="fas fa-circle-check me-1"></i>Using <code>${escapeHtml(configPath)}</code>. `
                            + 'Changing the cherry-picks or the branch recreates the tree and discards this file. '
                            + '<a class="alert-link" href="/menuconfig/editor">Open web editor</a> · '
                            + '<a class="alert-link" href="/menuconfig">Terminal</a>'
                        : '<i class="fas fa-triangle-exclamation me-1"></i>No <code>.config</code> found in the prepared source yet. '
                            + 'Open the <a class="alert-link" href="/menuconfig/editor">web editor</a> or the '
                            + '<a class="alert-link" href="/menuconfig">menuconfig terminal</a> first.';
                }
            }
            if (persist && typeof saveBuildDraft === 'function') saveBuildDraft();
            if (typeof updateStartAvailability === 'function') updateStartAvailability();
        }

        function getBuildDraftValues() {
            return {
                repo_url: getInputValue('repo_url', 'https://github.com/openwrt/openwrt.git'),
                branch: getInputValue('branch', 'main'),
                use_cherry_picks: document.getElementById('useCherryPicks').checked,
                jobs: parseInt(getInputValue('jobs', '4'), 10) || 4,
                target: getInputValue('target'),
                subtarget: getInputValue('subtarget'),
                profile: getInputValue('profile'),
                device: getInputValue('device'),
                cherry_pick_remote: getInputValue('cherry_pick_remote'),
                cherry_pick_branch: getInputValue('cherry_pick_branch'),
                cherry_pick_commits: [...cherryPickCommits],
                config_file: getInputValue('config_file'),
                uploaded_config_path: uploadedConfigPath || '',
                packages: getPackages(),
                use_menuconfig_config: document.getElementById('use_menuconfig_config')?.checked || false,
                firmware_blobs: getSelectedFirmwareBlobs(),
                fresh_build: document.getElementById('fresh_build').checked,
                debug_l1: document.getElementById('debug_l1').checked,
                debug_l2: document.getElementById('debug_l2').checked,
            };
        }

        function getBuildSourceSignature(config) {
            const cherryPickSettings = getEffectiveCherryPickSettings(config);
            return JSON.stringify({
                repo_url: config.repo_url,
                branch: config.branch,
                ...cherryPickSettings,
            });
        }

        function saveBuildDraft() {
            const config = getBuildDraftValues();
            const sourceSignature = getBuildSourceSignature(config);
            const previous = window.readBuildDraft() || {};
            const sourceChanged = previous.source_signature && previous.source_signature !== sourceSignature;
            const workflow = sourceChanged ? {} : (previous.workflow || {});

            if (sourceChanged) {
                document.getElementById('reposFinalStatus').textContent = '';
            }

            const saved = window.writeBuildDraft({
                ...previous,
                ...config,
                source_signature: sourceSignature,
                workflow,
                updated_at: new Date().toISOString(),
            });
            const status = document.getElementById('draftStatus');
            if (status) status.textContent = saved ? 'Draft saved in this tab' : 'Draft could not be saved';
            if (typeof updateSummary === 'function') updateSummary();
            if (typeof updateStartAvailability === 'function') updateStartAvailability();
            return saved;
        }

        function saveBuildWorkflowStatus(step, details) {
            const config = getBuildDraftValues();
            const sourceSignature = getBuildSourceSignature(config);
            const previous = window.readBuildDraft() || {};
            const workflow = previous.source_signature === sourceSignature
                ? { ...(previous.workflow || {}) }
                : {};
            workflow[step] = details;
            window.writeBuildDraft({
                ...previous,
                ...config,
                source_signature: sourceSignature,
                workflow,
                updated_at: new Date().toISOString(),
            });
        }

        function clearBuildWorkflowStatus(step) {
            const draft = window.readBuildDraft();
            if (!draft?.workflow) return;
            const workflow = { ...draft.workflow };
            if (step) delete workflow[step];
            else Object.keys(workflow).forEach(key => delete workflow[key]);
            window.mergeBuildDraft({ workflow });
            const steps = [];
            if (workflow.repos_final) steps.push('Source prepared');
            if (workflow.feeds) steps.push('Feeds updated');
            document.getElementById('reposFinalStatus').textContent = steps.join(' · ');
        }

        function restoreBuildWorkflowStatus(draft) {
            if (draft.source_signature !== getBuildSourceSignature(getBuildDraftValues())) return;
            const workflow = draft.workflow || {};
            const steps = [];
            if (workflow.repos_final) {
                steps.push(`Source prepared${workflow.repos_final.path ? ` at ${workflow.repos_final.path}` : ''}`);
            }
            if (workflow.feeds) steps.push('Feeds updated');
            document.getElementById('reposFinalStatus').textContent = steps.join(' · ');
        }

        // Start Build
        async function startBuild(e) {
            if (e) e.preventDefault();

            const gate = typeof computeStartState === 'function' ? computeStartState() : { ok: true, why: '' };
            if (!gate.ok) {
                appendOutput(`ERROR: ${gate.why}`);
                return;
            }

            const useMenuconfigConfig = document.getElementById('use_menuconfig_config')?.checked || false;
            const config = {
                repo_url: getInputValue('repo_url', 'https://github.com/openwrt/openwrt.git'),
                branch: getInputValue('branch', 'main'),
                use_cherry_picks: document.getElementById('useCherryPicks').checked,
                jobs: parseInt(getInputValue('jobs', '4')) || 4,
                target: useMenuconfigConfig ? '' : getInputValue('target'),
                subtarget: useMenuconfigConfig ? '' : getInputValue('subtarget'),
                profile: useMenuconfigConfig ? '' : getInputValue('profile'),
                device: useMenuconfigConfig ? '' : getInputValue('device'),
                ...getEffectiveCherryPickSettings(getBuildDraftValues()),
                use_menuconfig_config: useMenuconfigConfig,
                config_file: useMenuconfigConfig ? '' : (uploadedConfigPath || getInputValue('config_file')),
                packages: useMenuconfigConfig ? [] : getPackages(),
                firmware_blobs: getSelectedFirmwareBlobs(),
                fresh_build: document.getElementById('fresh_build')?.checked || false,
                debug_l1: document.getElementById('debug_l1')?.checked || false,
                debug_l2: document.getElementById('debug_l2')?.checked || false
            };

            saveBuildDraft();
            clearTerminal();
            currentSessionId = null;
            uploadedConfigPath = null;
            document.getElementById('uploadedConfig').textContent = '';
            document.getElementById('configFileUpload').value = '';
            updateArtifactButtons(null, null, []);

            isBuilding = true;
            updateBuildButtons();
            updateStatusBadge('starting');
            updateStageBar('starting');

            try {
                const response = await fetch('/api/start_build', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify(config)
                });
                const result = await response.json();
                if (!response.ok) {
                    appendOutput(`ERROR: ${result.error || 'Failed to start build'}`);
                    isBuilding = false;
                    updateBuildButtons();
                    updateStatusBadge('failed');
                    updateStageBar('failed');
                    return;
                }
                currentSessionId = result.session_id;
                document.getElementById('buildTime').textContent = 'Started at ' + new Date().toLocaleTimeString();
                if (result.status === 'queued') {
                    appendOutput(`Build queued (position ${result.queue_position}). It will start when the active build finishes.`);
                    updateStatusBadge('queued');
                } else {
                    loadHistory();
                    loadSavedOptions();
                }
                if (typeof updateWorkflowUi === 'function') updateWorkflowUi();
            } catch (err) {
                appendOutput(`ERROR: ${err.message}`);
                isBuilding = false;
                updateBuildButtons();
                updateStatusBadge('failed');
                if (typeof updateWorkflowUi === 'function') updateWorkflowUi();
            }
        }

        // Stop build (works even after a page refresh)
        async function stopBuild(explicitSessionId = null) {
            let targetSessionId = explicitSessionId || currentSessionId;
            if (!targetSessionId) {
                try {
                    const activeRes = await fetch('/api/active_build');
                    const activeData = await activeRes.json();
                    if (activeData.active && activeData.session_id) {
                        targetSessionId = activeData.session_id;
                        currentSessionId = targetSessionId;
                    }
                } catch (_) { /* ignore */ }
            }
            if (!targetSessionId) {
                appendOutput('No build is running.');
                return;
            }
            if (!confirm('Stop this build? A running make process will be terminated.')) return;

            try {
                const response = await fetch(`/api/stop_build/${targetSessionId}`, { method: 'POST' });
                const result = await response.json();
                if (!response.ok) {
                    appendOutput(`Could not stop the build: ${result.error || 'unknown error'}`);
                    if (response.status === 404) {
                        isBuilding = false;
                        updateBuildButtons();
                        syncActiveBuild();
                    }
                    return;
                }
                appendOutput(`Build stop requested (${result.status}).`);
                isBuilding = false;
                updateBuildButtons();
                updateStatusBadge('stopped');
                updateStageBar('stopped');
                loadHistory();
                syncActiveBuild();
            } catch (err) {
                appendOutput(`ERROR stopping build: ${err.message}`);
            }
        }

        // Cherry-pick management
        async function loadSavedCherryPicks() {
            try {
                const response = await fetch('/api/cherry_picks');
                const data = await response.json();
                if (!hasRestoredBuildDraft && data.cherry_picks && data.cherry_picks.length > 0 && cherryPickCommits.length === 0) {
                    cherryPickCommits = data.cherry_picks;
                    updateCherryPickList();
                }
            } catch (err) {
                console.error('Failed to load saved cherry-picks', err);
            }
        }

        function addCherryPickSha(sha) {
            const value = (sha || '').trim();
            if (!value || cherryPickCommits.includes(value)) return;
            cherryPickCommits.push(value);
            updateCherryPickList();
            refreshCommitAddButtons();
            saveBuildDraft();
            fetch('/api/cherry_picks', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({sha: value})
            }).catch(err => console.error('Failed to save cherry-pick', err));
        }

        function refreshCommitAddButtons() {
            document.querySelectorAll('#cpCommitBrowserList [data-commit-sha]').forEach((button) => {
                const sha = button.getAttribute('data-commit-sha');
                const added = cherryPickCommits.includes(sha);
                button.disabled = added;
                button.title = added ? 'Already added' : 'Add this commit';
                button.innerHTML = `<i class="fas fa-${added ? 'check' : 'plus'}"></i>`;
            });
        }

        function addCherryPick() {
            const input = document.getElementById('cherryPickCommits');
            const value = input.value.trim();
            if (value) {
                addCherryPickSha(value);
                input.value = '';
            }
        }

        function updateCherryPickList() {
            const list = document.getElementById('cherryPickList');
            list.innerHTML = cherryPickCommits.map((c, i) =>
                `<span class="badge bg-secondary me-1 mb-1 p-2">${escapeHtml(c)} <span class="cursor-pointer text-warning ms-1" onclick="removeCherryPick(${i})">&times;</span></span>`
            ).join('');
        }

        function removeCherryPick(index) {
            const sha = cherryPickCommits[index];
            cherryPickCommits.splice(index, 1);
            updateCherryPickList();
            refreshCommitAddButtons();
            saveBuildDraft();
            fetch(`/api/cherry_picks/${encodeURIComponent(sha)}`, { method: 'DELETE' })
                .catch(err => console.error('Failed to delete cherry-pick', err));
        }

        function getPackages() {
            const val = getInputValue('packages');
            return val ? val.split(',').map(p => p.trim()).filter(p => p) : [];
        }

        async function clearCache() {
            if (!confirm('Clear build cache? This removes intermediate object files while keeping repos/ cache intact.')) return;
            try {
                const response = await fetch('/api/clear_cache', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({session_id: currentSessionId})
                });
                const result = await response.json();
                appendOutput(`Cache cleared status: ${result.status || result.error}`);
            } catch (err) {
                appendOutput(`ERROR: ${err.message}`);
            }
        }

        async function freshBuild() {
            if (!confirm('Start a fresh build from scratch? This will re-copy clean source from repos/.')) return;
            const freshCheckbox = document.getElementById('fresh_build');
            if (freshCheckbox) freshCheckbox.checked = true;
            startBuild(null);
        }

        // History
        let historyCache = [];

        async function loadHistory() {
            try {
                const response = await fetch('/api/history');
                historyCache = await response.json();
                const list = document.getElementById('historyList');
                list.innerHTML = historyCache.map((h, idx) => {
                    const active = ACTIVE_STATUSES.includes(h.status);
                    const queued = h.status === 'queued';
                    const arts = h.artifacts || [];
                    const pkgs = h.config && Array.isArray(h.config.packages) ? h.config.packages.length : 0;
                    const statusText = String(h.status || 'unknown').replace(/_/g, ' ').toUpperCase();
                    return `
                    <div class="history-item">
                        <div class="flex-grow-1" style="min-width: 0;">
                            <div class="d-flex flex-wrap align-items-center gap-2 mb-1">
                                <span class="fw-bold">#${escapeHtml(String(h.session_id).substring(0, 8))}</span>
                                <span class="badge text-bg-${getStatusColor(h.status)}">${escapeHtml(statusText)}</span>
                                ${h.branch ? `<span class="badge text-bg-light border"><i class="fas fa-code-branch me-1"></i>${escapeHtml(h.branch)}</span>` : ''}
                                ${h.target ? `<span class="badge text-bg-light border">${escapeHtml(h.target)}</span>` : ''}
                                ${h.profile ? `<span class="badge text-bg-light border">${escapeHtml(h.profile)}</span>` : ''}
                            </div>
                            <div class="history-meta">
                                ${h.device ? `<i class="fas fa-tag me-1"></i>${escapeHtml(h.device)} · ` : ''}
                                ${h.start_time ? escapeHtml(new Date(h.start_time).toLocaleString()) : 'not started'}
                                ${pkgs ? ` · ${pkgs} package(s)` : ''}
                                ${arts.length ? ` · ${arts.length} artifact(s)` : ''}
                            </div>
                        </div>
                        <div class="d-flex gap-1 align-items-center flex-wrap">
                            ${(active || queued) ? `<button class="btn btn-sm btn-danger" onclick="stopBuild('${escapeAttr(h.session_id)}')"><i class="fas fa-stop me-1"></i>${queued ? 'Cancel' : 'Stop'}</button>` : ''}
                            ${h.result_file ? `<a href="/api/download/${escapeAttr(h.session_id)}" class="btn btn-sm btn-primary"><i class="fas fa-download me-1"></i>Firmware</a>` : ''}
                            <button class="btn btn-sm btn-outline-secondary" onclick="viewBuildLogs('${escapeAttr(h.session_id)}')" title="Load this build's logs"><i class="fas fa-terminal"></i></button>
                            <button class="btn btn-sm btn-outline-primary" onclick="restoreHistoryConfig(${idx})" title="Load this build's config into the form"><i class="fas fa-upload"></i></button>
                            <button class="btn btn-sm btn-outline-danger" onclick="deleteHistoryItem('${escapeAttr(h.session_id)}')" title="Delete this build and its logs"><i class="fas fa-trash"></i></button>
                        </div>
                    </div>`;
                }).join('') || '<p class="text-muted mb-0">No builds yet — your first build will appear here.</p>';
                if (typeof noteHistoryStatus === 'function') noteHistoryStatus(historyCache[0]);
            } catch (err) {
                console.error('Failed to load history', err);
            }
        }

        async function viewBuildLogs(sessionId) {
            try {
                const res = await fetch(`/api/logs/${sessionId}`);
                const logs = await res.json();
                clearTerminal();
                if (logs.length === 0) {
                    appendOutput(`No logs stored for build ${sessionId.substring(0, 8)}.`);
                } else {
                    logs.forEach(l => appendOutput(l.timestamp ? `[${l.timestamp}] ${l.line}` : l.line));
                }
                document.getElementById('terminal').scrollIntoView({ behavior: 'smooth', block: 'center' });
            } catch (err) {
                appendOutput(`ERROR loading logs: ${err.message}`);
            }
        }

        async function restoreHistoryConfig(idx) {
            const h = historyCache[idx];
            if (!h || !h.config) return;
            await applyConfigToForm(h.config);
            syncRepo('main', false);
            syncRepo('cherrypick', false);
            if (typeof refreshWorkflowState === 'function') await refreshWorkflowState();
            window.scrollTo({ top: 0, behavior: 'smooth' });
        }

        async function deleteHistoryItem(sessionId) {
            if (!confirm('Delete this build record and all of its linked logs?')) return;
            try {
                const res = await fetch(`/api/delete_build/${sessionId}`, { method: 'DELETE' });
                const data = await res.json();
                if (!res.ok) {
                    alert(data.error || 'Failed to delete build');
                    return;
                }
                loadHistory();
            } catch (err) {
                console.error('Failed to delete build history', err);
            }
        }

        async function applyConfigToForm(config) {
            const setInput = (name, val) => {
                const el = document.querySelector(`input[name="${name}"], select[name="${name}"], textarea[name="${name}"]`);
                if (el && val !== undefined && val !== null) el.value = val;
            };
            const setChecked = (id, val) => {
                const el = document.getElementById(id);
                if (el) el.checked = Boolean(val);
            };
            setInput('repo_url', config.repo_url || 'https://github.com/openwrt/openwrt.git');
            setInput('branch', config.branch || 'main');
            setInput('jobs', config.jobs || 4);
            setInput('device', config.device || '');
            setInput('cherry_pick_remote', config.cherry_pick_remote || '');
            setInput('cherry_pick_branch', config.cherry_pick_branch || '');
            if (typeof config.use_cherry_picks === 'boolean') {
                document.getElementById('useCherryPicks').checked = config.use_cherry_picks;
            }
            updateCherryPickMode();
            setInput('config_file', config.config_file || '');
            setInput('packages', Array.isArray(config.packages) ? config.packages.join(', ') : (config.packages || ''));

            setChecked('fresh_build', config.fresh_build);
            setChecked('debug_l1', config.debug_l1);
            setChecked('debug_l2', config.debug_l2);
            setChecked('use_menuconfig_config', config.use_menuconfig_config);
            updateMenuconfigMode();
            uploadedConfigPath = config.uploaded_config_path || '';
            const uploadedEl = document.getElementById('uploadedConfig');
            if (uploadedEl) uploadedEl.textContent = uploadedConfigPath
                ? `Uploaded: ${uploadedConfigPath.split(/[\\/]/).pop()}`
                : '';

            if (Array.isArray(config.cherry_pick_commits)) {
                cherryPickCommits = config.cherry_pick_commits.filter(c => c);
                updateCherryPickList();
            }

            // Restore selected firmware blobs (checkbox by rel_path)
            selectedFirmwareBlobs = new Set(Array.isArray(config.firmware_blobs) ? config.firmware_blobs : []);
            renderFirmwareBlobCheckboxes();

            // Reload targets for the (possibly new) repo/branch, then restore the cascade.
            await refreshTargets();
            if (config.target) {
                const targetSelect = document.getElementById('input_target');
                if (targetSelect) targetSelect.value = config.target;
                await loadSubtargets(config.subtarget || '');
                if (config.subtarget) {
                    await loadProfiles(config.profile || '');
                }
            }

            saveBuildDraft();
            if (typeof updateWorkflowUi === 'function') updateWorkflowUi();
        }

        async function loadLastConfig() {
            try {
                const response = await fetch('/api/last_config');
                const config = await response.json();
                if (config && Object.keys(config).length > 0) {
                    return config;
                }
            } catch (err) {
                console.error('Failed to load last config', err);
            }
            return null;
        }

        async function loadSysCheck() {
            try {
                const response = await fetch('/api/sys_check');
                const info = await response.json();
                const sysInfo = document.getElementById('sys-info');
                if (sysInfo) {
                    sysInfo.innerHTML = `<i class="fas fa-microchip me-1"></i>${info.cpu_count} CPUs &nbsp;|&nbsp; <i class="fas fa-hdd me-1"></i>${info.free_disk_gb} GB free`;
                }
                const warning = document.getElementById('sysWarning');
                const warnings = [];
                if (info.missing_tools && info.missing_tools.length > 0) {
                    warnings.push(`Missing build tools: <strong>${info.missing_tools.map(escapeHtml).join(', ')}</strong>`);
                }
                if (info.free_disk_gb < 10) {
                    warnings.push(`Low disk space (${info.free_disk_gb} GB free; OpenWrt typically requires 15+ GB)`);
                }
                if (warning) {
                    if (warnings.length > 0) {
                        warning.innerHTML = `<i class="fas fa-exclamation-triangle me-2"></i>${warnings.join(' &mdash; ')}`;
                        warning.classList.remove('d-none');
                    } else {
                        warning.classList.add('d-none');
                    }
                }
            } catch (err) {
                console.error('Failed to check system prerequisites', err);
            }
        }

        // Initialize page
        async function checkOngoingSyncs() {
            try {
                const res = await fetch('/api/repos/sync_status');
                const data = await res.json();
                const urls = data.urls || [];
                const mainUrl = document.getElementById('mainRepoUrl').value.trim();
                const cpUrl = document.getElementById('cpRepoUrl').value.trim();
                if (urls.includes(mainUrl)) {
                    document.getElementById('syncMainBtn').disabled = true;
                    document.getElementById('syncMainBtn').innerHTML = '<i class="fas fa-spinner fa-spin me-1"></i>Syncing...';
                    document.getElementById('mainRepoStatus').innerHTML = '<span class="text-primary"><i class="fas fa-spinner fa-spin me-1"></i>Sync in progress in <code>repos/</code>...</span>';
                    if (typeof workflowBusy === 'object') workflowBusy.main = true;
                }
                if (cpUrl && urls.includes(cpUrl)) {
                    document.getElementById('syncCpBtn').disabled = true;
                    document.getElementById('syncCpBtn').innerHTML = '<i class="fas fa-spinner fa-spin me-1"></i>Syncing...';
                    document.getElementById('cpRepoStatus').innerHTML = '<span class="text-primary"><i class="fas fa-spinner fa-spin me-1"></i>Sync in progress in <code>repos/</code>...</span>';
                    if (typeof workflowBusy === 'object') workflowBusy.cherrypick = true;
                }
                if (typeof updateWorkflowUi === 'function') updateWorkflowUi();
            } catch (_) {}
        }

        async function initPage() {
            loadSysCheck();
            await syncActiveBuild();
            await refreshFirmwareBlobs();
            const draft = window.readBuildDraft();
            const lastConfig = draft ? null : await loadLastConfig();
            const sourceConfig = draft || lastConfig;
            if (sourceConfig) {
                document.getElementById('mainRepoUrl').value =
                    sourceConfig.repo_url || 'https://github.com/openwrt/openwrt.git';
                document.getElementById('mainBranchInput').value = sourceConfig.branch || 'main';
            }

            await refreshWorkflowState();
            await refreshTargets();
            updateMenuconfigMode();
            if (draft) {
                hasRestoredBuildDraft = true;
                await applyConfigToForm(draft);
                restoreBuildWorkflowStatus(draft);
                const draftStatus = document.getElementById('draftStatus');
                if (draftStatus) draftStatus.textContent = 'Draft restored';
            } else if (lastConfig) {
                await applyConfigToForm(lastConfig);
            }
            await loadSavedCherryPicks();
            await loadSavedOptions();
            updateCherryPickMode();
            await refreshMenuconfigPackages();
            await refreshWorkflowState();
            saveBuildDraft();
            syncRepo('main', false);
            if (document.getElementById('useCherryPicks').checked) {
                syncRepo('cherrypick', false);
            } else {
                document.getElementById('cpRepoStatus').textContent =
                    'Cherry-pick mode is disabled; this repository will not be used.';
            }
            checkOngoingSyncs();
            loadHistory();
            if (typeof updateWorkflowUi === 'function') updateWorkflowUi();
        }

        const buildForm = document.getElementById('buildForm');
        buildForm.addEventListener('input', saveBuildDraft);
        buildForm.addEventListener('change', saveBuildDraft);
        document.getElementById('useCherryPicks').addEventListener('change', updateCherryPickMode);
        window.addEventListener('beforeunload', saveBuildDraft);

        const firmwareBlobListEl = document.getElementById('firmwareBlobList');
        if (firmwareBlobListEl) {
            firmwareBlobListEl.addEventListener('change', (event) => {
                const checkbox = event.target.closest('input[type="checkbox"]');
                if (!checkbox) return;
                if (checkbox.checked) selectedFirmwareBlobs.add(checkbox.value);
                else selectedFirmwareBlobs.delete(checkbox.value);
                saveBuildDraft();
                if (typeof updateWorkflowUi === 'function') updateWorkflowUi();
                syncFirmwareBlobToReposFinal(checkbox.value, checkbox.checked);
            });
        }

        async function syncFirmwareBlobToReposFinal(relPath, selected) {
            if (workflowState && workflowState.repos_final && !workflowState.repos_final.exists) {
                appendOutput('Firmware blob selection saved — it will be staged when you prepare the source tree.');
                return;
            }
            try {
                const res = await fetch('/api/repos_final/firmware_blob', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({
                        repo_url: getInputValue('repo_url', 'https://github.com/openwrt/openwrt.git'),
                        branch: getInputValue('branch', 'main'),
                        rel_path: relPath,
                        selected,
                    }),
                });
                const result = await res.json();
                if (!res.ok) {
                    appendOutput(`WARNING updating the firmware overlay: ${result.error || 'unknown error'}`);
                    return;
                }
                appendOutput(`Firmware blob ${result.status} in repos_final: ${relPath}`);
            } catch (err) {
                appendOutput(`ERROR updating the firmware overlay: ${err.message}`);
            }
        }

        initPage();
