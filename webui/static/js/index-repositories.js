// --- DB-Backed Combo Boxes & Repo Sync ---

        async function loadSavedOptions() {
            try {
                const res = await fetch('/api/options');
                const data = await res.json();
                if (!res.ok || !data.options) return;
                Object.keys(dbOptionsStore).forEach(cat => {
                    dbOptionsStore[cat] = data.options[cat] || [];
                    updateComboCount(cat);
                });
            } catch (err) {
                console.error('Failed to load saved options:', err);
            }
        }

        async function saveFieldToDb(category) {
            const meta = COMBO_META[category];
            if (!meta) return;
            const val = document.getElementById(meta.inputId).value.trim();
            if (!val) return;
            const targetHint = document.getElementById('input_target')?.value.trim() || '';
            try {
                const res = await fetch('/api/options', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({ category, value: val, target_hint: targetHint })
                });
                if (res.ok) {
                    await loadSavedOptions();
                    const menu = document.getElementById(meta.menuId);
                    if (menu) renderCombo(category, '');
                }
            } catch (err) {
                console.error('Failed to save option:', err);
            }
        }

        function getCombinedComboItems(category) {
            const meta = COMBO_META[category];
            const items = [];
            const seen = new Set();

            // 1. Live branches from repos/ first (for branch fields)
            if (meta.repoKey && repoBranchStore[meta.repoKey]) {
                repoBranchStore[meta.repoKey].forEach(b => {
                    if (!seen.has(b)) {
                        seen.add(b);
                        items.push({ value: b, source: 'repo' });
                    }
                });
            }

            // 2. Saved DB options
            (dbOptionsStore[category] || []).forEach(v => {
                if (!seen.has(v)) {
                    seen.add(v);
                    items.push({ value: v, source: 'DB' });
                } else if (meta.repoKey) {
                    const existing = items.find(i => i.value === v);
                    if (existing) existing.source = 'repo + DB';
                }
            });

            return items;
        }

        function updateComboCount(category) {
            const meta = COMBO_META[category];
            if (!meta || !meta.countId) return;
            const items = getCombinedComboItems(category);
            const el = document.getElementById(meta.countId);
            if (el) el.textContent = String(items.length);
        }

        function renderCombo(category, filterText = '') {
            const meta = COMBO_META[category];
            const menu = document.getElementById(meta.menuId);
            const items = getCombinedComboItems(category);
            const q = filterText.trim().toLowerCase();
            const filtered = q ? items.filter(i => i.value.toLowerCase().includes(q)) : items;

            if (items.length === 0) {
                const hint = meta.repoKey
                    ? 'No branches yet. Click <strong>Sync</strong> or save a branch to DB.'
                    : 'No saved values in DB yet. Type a value and click <i class="fas fa-bookmark"></i> or run a build.';
                menu.innerHTML = `<li><span class="dropdown-item-text text-muted small">${hint}</span></li>`;
                return 0;
            }
            if (filtered.length === 0) {
                menu.innerHTML = `<li><span class="dropdown-item-text text-muted small">No matches for "${escapeHtml(filterText)}"</span></li>`;
                return 0;
            }

            menu.innerHTML = filtered.slice(0, 150).map(item => `
                <li>
                    <button type="button" class="dropdown-item small d-flex justify-content-between align-items-center gap-2"
                            onclick="selectCombo('${category}', '${escapeAttr(item.value)}')">
                        <span class="text-truncate">${escapeHtml(item.value)}</span>
                        <span class="badge bg-light text-secondary border">${escapeHtml(item.source)}</span>
                    </button>
                </li>
            `).join('');
            return filtered.length;
        }

        function showCombo(category, forceEmpty = false) {
            const meta = COMBO_META[category];
            if (!meta) return;
            Object.keys(COMBO_META).forEach(k => {
                if (k !== category) document.getElementById(COMBO_META[k].menuId)?.classList.remove('show');
            });
            const count = renderCombo(category, '');
            const menu = document.getElementById(meta.menuId);
            if (!menu) return;
            if (count > 0 || forceEmpty) menu.classList.add('show');
            else menu.classList.remove('show');
        }

        function toggleCombo(category) {
            const meta = COMBO_META[category];
            if (!meta) return;
            const menu = document.getElementById(meta.menuId);
            if (!menu) return;
            if (menu.classList.contains('show')) menu.classList.remove('show');
            else showCombo(category, true);
        }

        function filterCombo(category) {
            const meta = COMBO_META[category];
            if (!meta) return;
            const val = document.getElementById(meta.inputId).value;
            const count = renderCombo(category, val);
            const menu = document.getElementById(meta.menuId);
            if (menu) {
                if (count > 0) menu.classList.add('show');
                else menu.classList.remove('show');
            }
        }

        function selectCombo(category, val) {
            const meta = COMBO_META[category];
            document.getElementById(meta.inputId).value = val;
            document.getElementById(meta.menuId)?.classList.remove('show');
            saveBuildDraft();
            if (meta.onSelect) meta.onSelect(val);
        }

        document.addEventListener('keydown', (e) => {
            if (e.key === 'Escape') {
                Object.keys(COMBO_META).forEach(category => {
                    document.getElementById(COMBO_META[category].menuId)?.classList.remove('show');
                });
            }
        });

        document.addEventListener('click', (e) => {
            Object.keys(COMBO_META).forEach(category => {
                const menu = document.getElementById(COMBO_META[category].menuId);
                if (menu && !menu.parentElement.contains(e.target)) {
                    menu.classList.remove('show');
                }
            });
        });

        function applySyncResult(which, data) {
            const isMain = which === 'main';
            const statusEl = document.getElementById(isMain ? 'mainRepoStatus' : 'cpRepoStatus');
            const btn = document.getElementById(isMain ? 'syncMainBtn' : 'syncCpBtn');
            const branchInput = document.getElementById(isMain ? 'mainBranchInput' : 'cpBranchInput');
            const cat = isMain ? 'branch' : 'cherry_pick_branch';

            btn.disabled = false;
            btn.innerHTML = '<i class="fas fa-sync-alt me-1"></i>Sync';
            syncPendingMap[which] = false;
            if (typeof workflowBusy === 'object' && workflowBusy) workflowBusy[which] = false;
            if (typeof updateWorkflowUi === 'function') updateWorkflowUi();
            if (typeof scheduleWorkflowRefresh === 'function') scheduleWorkflowRefresh(150);

            if (data.error) {
                statusEl.innerHTML = `<span class="text-danger">${escapeHtml(data.error)}</span>`;
                return;
            }

            repoBranchStore[which] = data.branches || [];
            updateComboCount(cat);

            if (data.cached) {
                statusEl.innerHTML = `<span class="text-success"><i class="fas fa-check-circle me-1"></i>Cached in <code>repos/${escapeHtml(data.folder)}</code> (${repoBranchStore[which].length} branches)</span>`;
                if (repoBranchStore[which].length > 0 && !branchInput.value.trim()) {
                    branchInput.value = repoBranchStore[which][0];
                }
                if (!isMain && branchInput.value.trim()) {
                    loadCherryPickCommitsFromBranch(true);
                }
            } else {
                statusEl.innerHTML = `<span class="text-muted">Not cached in <code>repos/</code> yet — click <strong>Sync</strong> to clone &amp; auto-fill branches.</span>`;
            }
        }

        async function syncRepo(which, forceNetworkSync = false) {
            const isMain = which === 'main';
            const urlInput = document.getElementById(isMain ? 'mainRepoUrl' : 'cpRepoUrl');
            const statusEl = document.getElementById(isMain ? 'mainRepoStatus' : 'cpRepoStatus');
            const btn = document.getElementById(isMain ? 'syncMainBtn' : 'syncCpBtn');
            const cat = isMain ? 'branch' : 'cherry_pick_branch';

            const repoUrl = urlInput.value.trim();
            if (!repoUrl) {
                repoBranchStore[which] = [];
                updateComboCount(cat);
                if (typeof workflowBusy === 'object') workflowBusy[which] = false;
                statusEl.textContent = isMain ? 'Enter a repository URL' : 'Optional: fork containing device profile commits';
                if (typeof updateWorkflowUi === 'function') updateWorkflowUi();
                return;
            }

            if (forceNetworkSync) {
                btn.disabled = true;
                btn.innerHTML = '<i class="fas fa-spinner fa-spin me-1"></i>Syncing...';
                statusEl.innerHTML = '<span class="text-primary"><i class="fas fa-spinner fa-spin me-1"></i>Starting clone/fetch into <code>repos/</code>...</span>';
                syncPendingMap[which] = true;
                if (typeof workflowBusy === 'object') workflowBusy[which] = true;
                if (typeof updateWorkflowUi === 'function') updateWorkflowUi();
            }

            try {
                const res = await fetch('/api/repos/branches', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({
                        repo_url: repoUrl,
                        sync: forceNetworkSync,
                        auto_clone: forceNetworkSync,
                        async: forceNetworkSync
                    })
                });
                const data = await res.json();
                if (!res.ok) {
                    applySyncResult(which, { error: data.error || 'Sync failed' });
                    return;
                }
                if (res.status === 202 && data.syncing) {
                    if (data.branches && data.branches.length > 0) {
                        repoBranchStore[which] = data.branches;
                        updateComboCount(cat);
                    }
                    // Completion will arrive via Socket.IO repo_sync_complete; also poll fallback if socket disconnected
                    if (!socket.connected) {
                        setTimeout(() => syncRepo(which, false), 3000);
                    }
                    return;
                }
                applySyncResult(which, data);
            } catch (err) {
                applySyncResult(which, { error: err.message });
            }
        }

        document.getElementById('mainRepoUrl').addEventListener('change', () => syncRepo('main', false));
        document.getElementById('cpRepoUrl').addEventListener('change', () => syncRepo('cherrypick', false));

        async function loadCachedReposMenu() {
            const menu = document.getElementById('cachedReposMenu');
            try {
                const res = await fetch('/api/repos');
                const data = await res.json();
                const repos = data.repos || [];
                if (repos.length === 0) {
                    menu.innerHTML = '<li><span class="dropdown-item-text text-muted small">No cached repos in <code>repos/</code> yet.</span></li>';
                    return;
                }
                menu.innerHTML = repos.map(r => `
                    <li class="px-3 py-2 border-bottom">
                        <div class="fw-bold small">${escapeHtml(r.folder)} <span class="badge bg-secondary">${r.branch_count}</span></div>
                        <div class="text-muted text-truncate small" style="max-width: 300px;" title="${escapeAttr(r.repo_url)}">${escapeHtml(r.repo_url)}</div>
                        <div class="mt-1 d-flex gap-1">
                            <button type="button" class="btn btn-xs btn-outline-primary py-0 px-2 small" onclick="useCachedRepo('main', '${escapeAttr(r.repo_url)}')">Use as Main</button>
                            <button type="button" class="btn btn-xs btn-outline-secondary py-0 px-2 small" onclick="useCachedRepo('cherrypick', '${escapeAttr(r.repo_url)}')">Use as Cherry-Pick</button>
                        </div>
                    </li>
                `).join('');
            } catch (err) {
                menu.innerHTML = `<li><span class="dropdown-item-text text-danger small">${escapeHtml(err.message)}</span></li>`;
            }
        }

        function useCachedRepo(which, url) {
            const input = document.getElementById(which === 'main' ? 'mainRepoUrl' : 'cpRepoUrl');
            input.value = url;
            saveBuildDraft();
            syncRepo(which, false);
        }
