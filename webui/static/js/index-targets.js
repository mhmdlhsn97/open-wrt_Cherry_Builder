// --- Dynamic Target / Subtarget / Profile discovery ---

        async function refreshTargets() {
            const btn = event ? event.currentTarget : null;
            try {
                const params = new URLSearchParams({
                    repo_url: getInputValue('repo_url'),
                    branch: getInputValue('branch'),
                });
                const res = await fetch(`/api/repos_final/targets?${params}`);
                const data = await res.json();
                if (!res.ok) throw new Error(data.error || 'Failed to load repos_final targets');
                const targets = data.targets || {};
                const sel = document.getElementById('input_target');
                const subtargetSel = document.getElementById('input_subtarget');
                const profileSel = document.getElementById('input_profile');
                const countEl = document.getElementById('count_target');

                sel.innerHTML = '<option value="">Select target...</option>';
                Object.keys(targets).forEach(t => {
                    sel.innerHTML += `<option value="${escapeAttr(t)}">${escapeHtml(t)}</option>`;
                });
                origTargetHtml = sel.innerHTML;
                if (countEl) countEl.textContent = String(Object.keys(targets).length);

                // Reset subtarget/profile
                subtargetSel.innerHTML = '<option value="">Select subtarget...</option>';
                subtargetSel.disabled = true;
                profileSel.innerHTML = '<option value="">Select profile...</option>';
                profileSel.disabled = true;
                document.getElementById('count_subtarget').textContent = '0';
                document.getElementById('count_profile').textContent = '0';

                // Restore last selected target if present
                const lastTarget = document.getElementById('input_target').getAttribute('data-last-target') || '';
                if (lastTarget && targets[lastTarget]) {
                    sel.value = lastTarget;
                    loadSubtargets();
                }
            } catch (err) {
                console.error('Failed to refresh targets:', err);
                document.getElementById('input_target').innerHTML = '<option value="">Select target...</option>';
                document.getElementById('input_subtarget').innerHTML = '<option value="">Select subtarget...</option>';
                document.getElementById('input_profile').innerHTML = '<option value="">Select profile...</option>';
                appendOutput(`ERROR loading targets: ${err.message}`);
            }
        }

        async function loadSubtargets() {
            const sel = document.getElementById('input_target');
            const target = sel.value;
            const subtargetSel = document.getElementById('input_subtarget');
            const profileSel = document.getElementById('input_profile');
            const countEl = document.getElementById('count_subtarget');

            subtargetSel.disabled = !target;
            profileSel.disabled = true;
            subtargetSel.innerHTML = '<option value="">Select subtarget...</option>';
            profileSel.innerHTML = '<option value="">Select profile...</option>';
            document.getElementById('count_profile').textContent = '0';
            sel.setAttribute('data-last-target', target || '');

            if (!target) {
                if (countEl) countEl.textContent = '0';
                return;
            }

            try {
                const params = new URLSearchParams({
                    repo_url: getInputValue('repo_url'),
                    branch: getInputValue('branch'),
                });
                const tRes = await fetch(`/api/repos_final/targets?${params}`);
                const tData = await tRes.json();
                if (!tRes.ok) throw new Error(tData.error || 'Failed to load repos_final targets');
                const subtargets = (tData.targets[target] || []);
                let html = '<option value="">Select subtarget...</option>';
                subtargets.forEach(st => {
                    html += `<option value="${escapeAttr(st)}">${escapeHtml(st)}</option>`;
                });
                subtargetSel.innerHTML = html;
                origSubtargetHtml = html;
                if (countEl) countEl.textContent = String(subtargets.length);
                subtargetSel.disabled = subtargets.length === 0;
                document.getElementById('search_subtarget').disabled = subtargets.length === 0;
                if (subtargets.length === 0) {
                    document.getElementById('search_subtarget').value = '';
                }
            } catch (err) {
                console.error('Failed to load subtargets:', err);
            }
        }

        async function loadProfiles() {
            const targetSel = document.getElementById('input_target');
            const subtargetSel = document.getElementById('input_subtarget');
            const profileSel = document.getElementById('input_profile');
            const countEl = document.getElementById('count_profile');

            const target = targetSel.value;
            const subtarget = subtargetSel.value || undefined;

            profileSel.disabled = !target;
            profileSel.innerHTML = '<option value="">Select profile...</option>';

            if (!target) {
                if (countEl) countEl.textContent = '0';
                return;
            }

            try {
                const params = new URLSearchParams({
                    repo_url: getInputValue('repo_url'),
                    branch: getInputValue('branch'),
                    target,
                    subtarget: subtarget || '',
                });
                const res = await fetch(`/api/repos_final/profiles?${params}`);
                const data = await res.json();
                if (!res.ok) throw new Error(data.error || 'Failed to load repos_final profiles');
                const profiles = data.profiles || [];
                let html = '<option value="">Select profile...</option>';
                profiles.forEach(p => {
                    html += `<option value="${escapeAttr(p)}">${escapeHtml(p)}</option>`;
                });
                profileSel.innerHTML = html;
                origProfileHtml = html;
                if (countEl) countEl.textContent = String(profiles.length);
                profileSel.disabled = profiles.length === 0;
                document.getElementById('search_profile').disabled = profiles.length === 0;
                if (profiles.length === 0) {
                    document.getElementById('search_profile').value = '';
                }
            } catch (err) {
                console.error('Failed to load profiles:', err);
            }
        }
