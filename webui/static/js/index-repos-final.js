// --- Build repos_final standalone ---

        async function buildReposFinal() {
            const repoUrl = document.getElementById('mainRepoUrl').value.trim();
            const branch = document.getElementById('mainBranchInput').value.trim() || 'main';
            const fresh = document.getElementById('fresh_build')?.checked || false;
            const draftConfig = getBuildDraftValues();
            const cherryPickSettings = getEffectiveCherryPickSettings(draftConfig);
            if (!repoUrl) {
                appendOutput('Enter Main Repository URL first.');
                return;
            }
            clearBuildWorkflowStatus();
            const statusEl = document.getElementById('reposFinalStatus');
            statusEl.innerHTML = '<span class="text-primary"><i class="fas fa-spinner fa-spin me-1"></i>Building repos_final...</span>';
            try {
                const res = await fetch('/api/repos_final/build', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({
                        repo_url: repoUrl,
                        branch,
                        fresh_build: fresh,
                        use_cherry_picks: draftConfig.use_cherry_picks,
                        ...cherryPickSettings,
                    })
                });
                const result = await res.json();
                if (!res.ok) {
                    statusEl.innerHTML = `<span class="text-danger">ERROR: ${result.error}</span>`;
                    appendOutput(`repos_final build failed: ${result.error}`);
                    return;
                }
                statusEl.innerHTML = `<span class="text-success"><i class="fas fa-check-circle me-1"></i>repos_final ready at ${result.repos_final_path}</span>`;
                saveBuildWorkflowStatus('repos_final', {
                    path: result.repos_final_path,
                    completed_at: new Date().toISOString(),
                });
                appendOutput(draftConfig.use_cherry_picks
                    ? 'repos_final built successfully with configured cherry-picks.'
                    : 'repos_final built from the main repository only; no cherry-pick repository was used.');
                // Refresh targets/subtargets/profiles since repos_final now exists with cherry-picks applied
                await refreshTargets();
                const targetSel = document.getElementById('input_target');
                const subtargetSel = document.getElementById('input_subtarget');
                if (targetSel.value) {
                    loadSubtargets();
                    if (subtargetSel.value) {
                        loadProfiles();
                    }
                }
            } catch (err) {
                statusEl.innerHTML = `<span class="text-danger">ERROR: ${err.message}</span>`;
                appendOutput(`ERROR building repos_final: ${err.message}`);
            }
        }

        async function clearReposFinal() {
            if (!confirm('Clear repos_final/? This removes all merged repos and cached targets/profiles.')) return;
            try {
                const res = await fetch('/api/db/clear_table/builds', { method: 'POST' });
                appendOutput('repos_final cleared from DB. Remove repos_final/ directory manually if needed.');
                document.getElementById('reposFinalStatus').innerHTML = '<span class="text-warning">repos_final cleared (manual dir removal may be needed)</span>';
            } catch (err) {
                appendOutput(`ERROR: ${err.message}`);
            }
        }

        async function runFeedsOnReposFinal() {
            const repoUrl = document.getElementById('mainRepoUrl').value.trim();
            const branch = document.getElementById('mainBranchInput').value.trim() || 'main';
            if (!repoUrl) {
                appendOutput('Enter Main Repository URL first.');
                return;
            }
            clearBuildWorkflowStatus('feeds');
            const statusEl = document.getElementById('reposFinalStatus');
            statusEl.innerHTML = '<span class="text-primary"><i class="fas fa-spinner fa-spin me-1"></i>Running feeds update/install on repos_final...</span>';
            try {
                const res = await fetch('/api/repos_final/feeds', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({ repo_url: repoUrl, branch })
                });
                const result = await res.json();
                if (!res.ok) {
                    statusEl.innerHTML = `<span class="text-danger">ERROR: ${result.error}</span>`;
                    appendOutput(`Feeds on repos_final failed: ${result.error}`);
                    return;
                }
                statusEl.innerHTML = `<span class="text-success"><i class="fas fa-check-circle me-1"></i>Feeds updated on repos_final</span>`;
                saveBuildWorkflowStatus('feeds', { completed_at: new Date().toISOString() });
                appendOutput(`Feeds update/install completed on repos_final.`);
                // Refresh package list since new packages are now available
                await refreshMenuconfigPackages();
            } catch (err) {
                statusEl.innerHTML = `<span class="text-danger">ERROR: ${err.message}</span>`;
                appendOutput(`ERROR running feeds: ${err.message}`);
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
                list.innerHTML = commits.map(c => `
                    <div class="list-group-item d-flex justify-content-between align-items-center py-1 px-2 bg-transparent">
                        <div class="text-truncate me-2">
                            <code class="text-primary me-1">${escapeHtml(c.short_sha)}</code>
                            <span class="text-muted me-1">${escapeHtml(c.date)}</span>
                            <span>${escapeHtml(c.subject)}</span>
                        </div>
                        <button type="button" class="btn btn-sm btn-outline-success py-0 px-2 flex-shrink-0" onclick="addCherryPickSha('${escapeAttr(c.sha)}')">
                            <i class="fas fa-plus"></i>
                        </button>
                    </div>
                `).join('');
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

            const config = {
                repo_url: getInputValue('repo_url', 'https://github.com/openwrt/openwrt.git'),
                branch: getInputValue('branch', 'main'),
                use_cherry_picks: document.getElementById('useCherryPicks').checked,
                jobs: parseInt(getInputValue('jobs', '4')) || 4,
                target: getInputValue('target'),
                subtarget: getInputValue('subtarget'),
                profile: getInputValue('profile'),
                device: getInputValue('device'),
                ...getEffectiveCherryPickSettings(getBuildDraftValues()),
                config_file: uploadedConfigPath || getInputValue('config_file'),
                packages: getPackages(),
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
                    appendOutput(`Build queued (position ${result.queue_position}). Waiting for active build to finish...`);
                    updateStatusBadge('queued');
                } else {
                    loadHistory();
                    loadSavedOptions();
                }
            } catch (err) {
                appendOutput(`ERROR: ${err.message}`);
                isBuilding = false;
                updateBuildButtons();
            }
        }

        // Stop Build (works even after page refresh)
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
                } catch (_) {}
            }

            if (!confirm('Are you sure you want to stop the current build process?')) return;

            try {
                let response = null;
                let result = null;
                if (targetSessionId) {
                    response = await fetch(`/api/stop_build/${targetSessionId}`, { method: 'POST' });
                    result = await response.json();
                    if (!response.ok && result.error === 'Session not found') {
                        // Fall back to stopping whatever build is actually active
                        response = await fetch('/api/stop_build', { method: 'POST' });
                        result = await response.json();
                    }
                } else {
                    response = await fetch('/api/stop_build', { method: 'POST' });
                    result = await response.json();
                }
                if (response.ok) {
                    appendOutput(`Build stop action triggered: ${result.status}`);
                    isBuilding = false;
                    updateBuildButtons();
                    updateStatusBadge('stopped');
                    updateStageBar('stopped');
                    loadHistory();
                } else {
                    appendOutput(`ERROR stopping build: ${result.error || 'Unknown error'}`);
                }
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
            saveBuildDraft();
            fetch('/api/cherry_picks', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({sha: value})
            }).catch(err => console.error('Failed to save cherry-pick', err));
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
                    const arts = h.artifacts || [];
                    return `
                    <div class="d-flex flex-wrap justify-content-between align-items-center mb-2 p-2 bg-white border rounded gap-2">
                        <div>
                            <span class="fw-bold me-2">ID: ${escapeHtml(h.session_id.substring(0, 8))}</span>
                            <span class="badge bg-${getStatusColor(h.status)} me-2">${escapeHtml(h.status.toUpperCase())}</span>
                            ${h.branch ? `<span class="badge bg-info text-dark me-1"><i class="fas fa-code-branch me-1"></i>${escapeHtml(h.branch)}</span>` : ''}
                            ${h.device ? `<span class="badge bg-dark me-1">${escapeHtml(h.device)}</span>` : ''}
                            ${h.target ? `<span class="badge border text-dark me-1">${escapeHtml(h.target)}</span>` : ''}
                            ${h.profile ? `<span class="badge border text-dark me-1">${escapeHtml(h.profile)}</span>` : ''}
                            <br>
                            <small class="text-muted">Started: ${h.start_time ? new Date(h.start_time).toLocaleString() : 'N/A'}</small>
                        </div>
                        <div class="d-flex gap-1 align-items-center flex-wrap">
                            ${active ? `<button class="btn btn-sm btn-danger" onclick="stopBuild('${escapeAttr(h.session_id)}')"><i class="fas fa-stop me-1"></i>Stop</button>` : ''}
                            ${h.result_file ? `<a href="/api/download/${escapeAttr(h.session_id)}" class="btn btn-sm btn-primary"><i class="fas fa-download me-1"></i>Artifact${arts.length > 1 ? ` (${arts.length})` : ''}</a>` : ''}
                            <button class="btn btn-sm btn-outline-secondary" onclick="viewBuildLogs('${escapeAttr(h.session_id)}')" title="Load logs into terminal"><i class="fas fa-terminal me-1"></i>Logs</button>
                            <button class="btn btn-sm btn-outline-primary" onclick="restoreHistoryConfig(${idx})" title="Load this build's config into form"><i class="fas fa-upload me-1"></i>Reuse</button>
                            <button class="btn btn-sm btn-outline-danger" onclick="deleteHistoryItem('${escapeAttr(h.session_id)}')" title="Delete build and its logs"><i class="fas fa-trash"></i></button>
                        </div>
                    </div>`;
                }).join('') || '<p class="text-muted mb-0">No build history found.</p>';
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

        function escapeHtml(s) {
            return String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
        }

        function escapeAttr(s) {
            return String(s ?? '').replace(/\\/g, '\\\\').replace(/'/g, "\\'").replace(/"/g, '&quot;');
        }

        async function applyConfigToForm(config) {
            const setInput = (name, val) => {
                const el = document.querySelector(`input[name="${name}"], select[name="${name}"], textarea[name="${name}"]`);
                if (el && val !== undefined && val !== null) el.value = val;
            };
            setInput('repo_url', config.repo_url || 'https://github.com/openwrt/openwrt.git');
            setInput('branch', config.branch || 'main');
            setInput('jobs', config.jobs || 4);
            setInput('target', config.target || '');
            setInput('subtarget', config.subtarget || '');
            setInput('profile', config.profile || '');
            setInput('device', config.device || '');
            setInput('cherry_pick_remote', config.cherry_pick_remote || '');
            setInput('cherry_pick_branch', config.cherry_pick_branch || '');
            if (typeof config.use_cherry_picks === 'boolean') {
                document.getElementById('useCherryPicks').checked = config.use_cherry_picks;
            }
            updateCherryPickMode();
            setInput('config_file', config.config_file || '');
            setInput('packages', Array.isArray(config.packages) ? config.packages.join(', ') : (config.packages || ''));

            const freshCheckbox = document.getElementById('fresh_build');
            if (freshCheckbox) freshCheckbox.checked = Boolean(config.fresh_build);
            document.getElementById('debug_l1').checked = Boolean(config.debug_l1);
            document.getElementById('debug_l2').checked = Boolean(config.debug_l2);
            uploadedConfigPath = config.uploaded_config_path || '';
            document.getElementById('uploadedConfig').textContent = uploadedConfigPath
                ? `Uploaded: ${uploadedConfigPath.split(/[\\/]/).pop()}`
                : '';

            if (Array.isArray(config.cherry_pick_commits)) {
                cherryPickCommits = config.cherry_pick_commits.filter(c => c);
                updateCherryPickList();
            }

            // Restore selected firmware blobs (checkbox by rel_path)
            selectedFirmwareBlobs = new Set(Array.isArray(config.firmware_blobs) ? config.firmware_blobs : []);
            renderFirmwareBlobCheckboxes();

            // Repopulate cascading dropdowns after restoring target/subtarget
            if (config.target) {
                await loadSubtargets();
                document.getElementById('input_subtarget').value = config.subtarget || '';
                if (config.subtarget) {
                    await loadProfiles();
                    document.getElementById('input_profile').value = config.profile || '';
                }
            }
            saveBuildDraft();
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
                    warnings.push(`Missing build tools: <strong>${info.missing_tools.join(', ')}</strong>`);
                }
                if (info.free_disk_gb < 10) {
                    warnings.push(`Low disk space (${info.free_disk_gb} GB free; OpenWrt typically requires 15+ GB)`);
                }
                if (warnings.length > 0 && warning) {
                    warning.innerHTML = `<i class="fas fa-exclamation-triangle me-2"></i>${warnings.join(' &mdash; ')}`;
                    warning.classList.remove('d-none');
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
                }
                if (cpUrl && urls.includes(cpUrl)) {
                    document.getElementById('syncCpBtn').disabled = true;
                    document.getElementById('syncCpBtn').innerHTML = '<i class="fas fa-spinner fa-spin me-1"></i>Syncing...';
                    document.getElementById('cpRepoStatus').innerHTML = '<span class="text-primary"><i class="fas fa-spinner fa-spin me-1"></i>Sync in progress in <code>repos/</code>...</span>';
                }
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

            // Load options from the restored source before restoring target selections.
            await refreshTargets();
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
        }

        const buildForm = document.getElementById('buildForm');
        buildForm.addEventListener('input', saveBuildDraft);
        buildForm.addEventListener('change', saveBuildDraft);
        document.getElementById('useCherryPicks').addEventListener('change', updateCherryPickMode);
        window.addEventListener('beforeunload', saveBuildDraft);
        document.getElementById('firmwareBlobList').addEventListener('change', (event) => {
            const checkbox = event.target.closest('input[type="checkbox"]');
            if (!checkbox) return;
            if (checkbox.checked) selectedFirmwareBlobs.add(checkbox.value);
            else selectedFirmwareBlobs.delete(checkbox.value);
            saveBuildDraft();
            syncFirmwareBlobToReposFinal(checkbox.value, checkbox.checked);
        });

        async function syncFirmwareBlobToReposFinal(relPath, selected) {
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
                    appendOutput(`ERROR updating firmware overlay: ${result.error}`);
                    return;
                }
                appendOutput(`Firmware blob ${result.status} in repos_final: ${relPath}`);
            } catch (err) {
                appendOutput(`ERROR updating firmware overlay: ${err.message}`);
            }
        }

        initPage();
