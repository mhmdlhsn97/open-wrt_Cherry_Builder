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

        function escapeHtml(value) {
            return String(value ?? '')
                .replace(/&/g, '&amp;')
                .replace(/</g, '&lt;')
                .replace(/>/g, '&gt;')
                .replace(/"/g, '&quot;');
        }

        function escapeAttr(value) {
            return String(value ?? '').replace(/\\/g, '\\\\').replace(/'/g, "\\'").replace(/"/g, '&quot;');
        }

        const ACTIVE_STATUSES = ['queued', 'starting', 'cloning', 'cherry_picking', 'preparing_repos_final', 'updating_feeds', 'configuring', 'building'];

        const STAGE_ORDER = ['cloning', 'cherry_picking', 'preparing_repos_final', 'updating_feeds', 'configuring', 'building', 'completed'];

        let currentSessionId = null;
        let isBuilding = false;
        let uploadedConfigPath = null;
        let cherryPickCommits = [];
        let firmwareBlobStore = [];
        let selectedFirmwareBlobs = new Set();
        let hasRestoredBuildDraft = false;
        let terminalLineCount = 0;

        // Original select HTML for search filtering
        let origTargetHtml = '';
        let origSubtargetHtml = '';
        let origProfileHtml = '';

        const repoBranchStore = { main: [], cherrypick: [] };
        const dbOptionsStore = {
            repo_url: [],
            branch: [],
            cherry_pick_remote: [],
            cherry_pick_branch: [],
            target: [],
            subtarget: [],
            profile: [],
            device: [],
            packages: []
        };
        const syncPendingMap = {};

        const COMBO_META = {
            repo_url: { inputId: 'mainRepoUrl', menuId: 'comboMenu_repo_url', repoKey: null, countId: null, onSelect: () => syncRepo('main', false) },
            branch: { inputId: 'mainBranchInput', menuId: 'comboMenu_branch', repoKey: 'main', countId: 'mainBranchCount' },
            cherry_pick_remote: { inputId: 'cpRepoUrl', menuId: 'comboMenu_cherry_pick_remote', repoKey: null, countId: null, onSelect: () => syncRepo('cherrypick', false) },
            cherry_pick_branch: { inputId: 'cpBranchInput', menuId: 'comboMenu_cherry_pick_branch', repoKey: 'cherrypick', countId: 'cpBranchCount', onSelect: () => loadCherryPickCommitsFromBranch(true) },
            target: { inputId: 'input_target', menuId: 'comboMenu_target', repoKey: null, countId: null },
            profile: { inputId: 'input_profile', menuId: 'comboMenu_profile', repoKey: null, countId: null },
            device: { inputId: 'input_device', menuId: 'comboMenu_device', repoKey: null, countId: null },
            packages: { inputId: 'input_packages', menuId: 'comboMenu_packages', repoKey: null, countId: 'count_packages' },
        };

        // --- Socket.IO Events ---
        socket.on('connect', () => {
            document.getElementById('server-status').innerHTML = '<i class="fas fa-circle text-success me-1"></i> Server connected';
            syncActiveBuild();
            if (typeof refreshWorkflowState === 'function') refreshWorkflowState();
        });

        socket.on('disconnect', () => {
            document.getElementById('server-status').innerHTML = '<i class="fas fa-circle text-danger me-1"></i> Server disconnected';
        });

        socket.on('build_output', (data) => {
            if (!currentSessionId && data.session_id) currentSessionId = data.session_id;
            if (currentSessionId && data.session_id !== currentSessionId) return;
            appendOutput(data.line);
        });

        socket.on('build_status', (data) => {
            if (!currentSessionId && data.session_id) currentSessionId = data.session_id;
            if (currentSessionId && data.session_id !== currentSessionId) return;
            updateStatusBadge(data.status);
            updateStageBar(data.status);
            isBuilding = ACTIVE_STATUSES.includes(data.status);
            updateBuildButtons();
        });

        socket.on('build_complete', (data) => {
            if (currentSessionId && data.session_id !== currentSessionId) return;
            currentSessionId = data.session_id;
            isBuilding = false;
            updateBuildButtons();
            updateStatusBadge(data.status);
            updateStageBar(data.status);
            updateArtifactButtons(data.session_id, data.result_file, data.artifacts || []);
            loadHistory();
            loadSavedOptions();
        });

        socket.on('repo_sync_progress', (data) => {
            const mainUrl = document.getElementById('mainRepoUrl').value.trim();
            const cpUrl = document.getElementById('cpRepoUrl').value.trim();
            if (data.repo_url === mainUrl) {
                document.getElementById('mainRepoStatus').innerHTML =
                    `<span class="text-primary"><i class="fas fa-spinner fa-spin me-1"></i>${escapeHtml(data.line)}</span>`;
            }
            if (cpUrl && data.repo_url === cpUrl) {
                document.getElementById('cpRepoStatus').innerHTML =
                    `<span class="text-primary"><i class="fas fa-spinner fa-spin me-1"></i>${escapeHtml(data.line)}</span>`;
            }
        });

        socket.on('repo_sync_complete', (data) => {
            const mainUrl = document.getElementById('mainRepoUrl').value.trim();
            const cpUrl = document.getElementById('cpRepoUrl').value.trim();
            if (data.repo_url === mainUrl) applySyncResult('main', data);
            if (cpUrl && data.repo_url === cpUrl) applySyncResult('cherrypick', data);
            loadSavedOptions();
        });

        async function syncActiveBuild() {
            try {
                const res = await fetch('/api/active_build');
                const data = await res.json();
                if (data.active) {
                    const sessionChanged = currentSessionId !== data.session_id;
                    currentSessionId = data.session_id;
                    isBuilding = true;
                    updateBuildButtons();
                    updateStatusBadge(data.status);
                    updateStageBar(data.status);
                    if (data.start_time) {
                        document.getElementById('buildTime').textContent = 'Started at ' + new Date(data.start_time).toLocaleString();
                    }
                    const term = document.getElementById('terminal');
                    if (sessionChanged || term.childElementCount === 0) {
                        clearTerminal();
                        (data.output || []).forEach(line => appendOutput(line));
                    }
                } else if (isBuilding && currentSessionId) {
                    const statusRes = await fetch(`/api/build_status/${currentSessionId}`);
                    if (statusRes.ok) {
                        const sData = await statusRes.json();
                        isBuilding = ACTIVE_STATUSES.includes(sData.status);
                        updateBuildButtons();
                        updateStatusBadge(sData.status);
                        updateStageBar(sData.status);
                        updateArtifactButtons(currentSessionId, sData.result_file, []);
                        loadHistory();
                    }
                }
            } catch (err) {
                console.error('Failed to sync active build:', err);
            }
        }

        function updateArtifactButtons(sessionId, resultFile, artifacts) {
            const link = document.getElementById('downloadLink');
            const menuBtn = document.getElementById('artifactsMenuBtn');
            const menu = document.getElementById('artifactsMenu');

            if (resultFile || (artifacts && artifacts.length > 0)) {
                link.href = `/api/download/${sessionId}`;
                link.classList.remove('disabled');
                link.innerHTML = '<i class="fas fa-download me-1"></i>Download Artifact';
                if (artifacts && artifacts.length > 1) {
                    menuBtn.classList.remove('disabled');
                    menu.innerHTML = artifacts.map(a => {
                        const mb = (a.size_bytes / (1024 * 1024)).toFixed(2);
                        return `<li><a class="dropdown-item small" href="${escapeAttr(a.url)}" download>${escapeHtml(a.name)} <span class="text-muted">(${mb} MB)</span></a></li>`;
                    }).join('');
                } else {
                    menuBtn.classList.add('disabled');
                    menu.innerHTML = '';
                }
            } else {
                link.classList.add('disabled');
                link.href = '#';
                menuBtn.classList.add('disabled');
                menu.innerHTML = '';
            }
        }

        function updateStageBar(status) {
            const pills = document.querySelectorAll('#stageBar .stage-pill');
            const idx = STAGE_ORDER.indexOf(status);
            pills.forEach(p => {
                p.classList.remove('active', 'done', 'failed');
                const stageIdx = STAGE_ORDER.indexOf(p.dataset.stage);
                if (status === 'failed' || status === 'stopped') {
                    if (stageIdx < idx) p.classList.add('done');
                    else if (stageIdx === idx) p.classList.add('failed');
                } else if (status === 'completed') {
                    p.classList.add('done');
                } else if (idx >= 0) {
                    if (stageIdx < idx) p.classList.add('done');
                    else if (stageIdx === idx) p.classList.add('active');
                }
            });
        }

        function isErrorLine(line) {
            const low = line.toLowerCase();
            return low.includes('error:') || low.includes('error ') || low.includes('failed') || low.includes('fatal:') || line.includes('ERROR');
        }

        function appendOutput(line) {
            const terminal = document.getElementById('terminal');
            const div = document.createElement('div');
            div.className = 'output-line';

            if (line.includes('=== ') && line.includes(' ===')) {
                div.classList.add('output-phase');
            } else if (line.includes('] $ ') || line.startsWith('$ ')) {
                div.classList.add('output-cmd');
            } else if (isErrorLine(line)) {
                div.classList.add('output-error');
            } else if (line.includes('completed successfully') || line.includes('Artifacts Ready')) {
                div.classList.add('output-success');
            }
            div.textContent = line;

            if (document.getElementById('errorsOnly').checked && !div.classList.contains('output-error') && !div.classList.contains('output-phase')) {
                div.classList.add('d-none');
            }

            terminal.appendChild(div);
            terminalLineCount += 1;
            document.getElementById('lineCountBadge').textContent = `${terminalLineCount} line${terminalLineCount === 1 ? '' : 's'}`;

            if (document.getElementById('autoScroll').checked) {
                terminal.scrollTop = terminal.scrollHeight;
            }
        }

        function applyOutputFilter() {
            const onlyErr = document.getElementById('errorsOnly').checked;
            document.querySelectorAll('#terminal .output-line').forEach(el => {
                if (!onlyErr) {
                    el.classList.remove('d-none');
                } else {
                    const keep = el.classList.contains('output-error') || el.classList.contains('output-phase');
                    el.classList.toggle('d-none', !keep);
                }
            });
        }

        function clearTerminal() {
            document.getElementById('terminal').innerHTML = '';
            terminalLineCount = 0;
            document.getElementById('lineCountBadge').textContent = '0 lines';
        }

        function downloadTerminalLog() {
            const lines = Array.from(document.querySelectorAll('#terminal .output-line')).map(el => el.textContent);
            const blob = new Blob([lines.join('\n')], { type: 'text/plain;charset=utf-8' });
            const url = URL.createObjectURL(blob);
            const a = document.createElement('a');
            a.href = url;
            a.download = `openwrt-build-${currentSessionId ? currentSessionId.substring(0, 8) : 'log'}.txt`;
            a.click();
            URL.revokeObjectURL(url);
        }

        function updateStatusBadge(status) {
            const badge = document.getElementById('statusBadge');
            const color = getStatusColor(status);
            badge.className = `status-badge rounded bg-${color}`;
            badge.innerHTML = `<i class="fas fa-circle text-white me-1"></i>${status.toUpperCase()}`;
            if (typeof noteBuildStatus === 'function') noteBuildStatus(status);
        }

        function getStatusColor(status) {
            const colors = {
                'pending': 'secondary',
                'queued': 'info',
                'starting': 'info',
                'cloning': 'info',
                'cherry_picking': 'warning',
                'preparing_repos_final': 'warning',
                'updating_feeds': 'warning',
                'configuring': 'primary',
                'building': 'primary',
                'completed': 'success',
                'failed': 'danger',
                'stopped': 'secondary'
            };
            return colors[status] || 'secondary';
        }

        function updateBuildButtons() {
            const startBtn = document.getElementById('startBtn');
            const stopBtn = document.getElementById('stopBtn');
            if (isBuilding) {
                startBtn.disabled = true;
                stopBtn.style.display = 'inline-block';
            } else {
                startBtn.disabled = false;
                stopBtn.style.display = 'none';
            }
            if (typeof updateStartAvailability === 'function') updateStartAvailability();
        }
